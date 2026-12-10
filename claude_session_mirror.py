#!/usr/bin/env python3
"""claude-session-mirror: keep the Claude desktop app's Code sidebar the same across accounts on one Mac.

Unofficial. Not affiliated with Anthropic. macOS only. Python 3.9+ (the system /usr/bin/python3 works).

The Claude desktop app keeps one Code sidebar folder per account and organization:

    ~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json

Each local_*.json is one sidebar session (title, folder, archived flag, ...). The conversation itself
lives in ~/.claude/projects/, which all accounts on the Mac share.

Rules of a mirror round:

- For every session, the newest valid copy in any folder wins (newest = latest modification time).
- Only folders the app is NOT using are written: every folder except the signed-in one (taken from two
  fields of the app's config.json). The signed-in folder is never written while the mirror runs, so the
  mirror and the app do not write the same folder. The signed-in account gets the other accounts' changes
  while it is signed out, and shows them the next time you switch to it.
- A file is copied only if it is valid session JSON and has not changed for 2 seconds. The bytes
  written are the bytes that were checked; writes are atomic and keep the source's modification time.
- Equal times with different content are a conflict: logged once, both left alone.
- After the signed-in account changes, nothing is written for SETTLE seconds. Before each write the
  signed-in account is checked again.
- archived-sessions.idx in each written folder is kept in line with its session files.
- Deletions are not mirrored. Archive a session to remove it everywhere.
- Only local_*.json and archived-sessions.idx are written. Nothing else from config.json is used,
  printed or stored. No credential store is accessed.

--merge (with the app quit) writes every folder, the signed-in one included, once.
"""
import argparse, datetime, hashlib, json, os, re, stat, subprocess, sys, tempfile, time

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude")
SESS = os.path.join(APP, "claude-code-sessions")
DATA = os.path.join(HOME, "Library", "Application Support", "claude-session-mirror")
LOG = os.path.join(DATA, "mirror.log")

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME = re.compile(r"^local_[A-Za-z0-9_-]+\.json$")
QUIET_NS = 2 * 10**9
MAX_SIZE = 4 * 1024 * 1024  # a session file is a few KB
SETTLE = 15


class Ctx:
    def __init__(self, dry=False, to_file=True):
        self.dry, self.to_file = dry, to_file
        self.reported = set()

    def log(self, msg, once_key=None):
        if once_key is not None:
            if once_key in self.reported:
                return
            self.reported.add(once_key)
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}" + (" (dry run)" if self.dry else "")
        print(line, flush=True)
        if self.to_file and not self.dry:
            os.makedirs(DATA, mode=0o700, exist_ok=True)
            fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(line + "\n")


# ---------------------------------------------------------------- folders and accounts

def scopes():
    """Real <account uuid>/<organization uuid> folders, no links."""
    out = []
    if not os.path.isdir(SESS) or os.path.islink(SESS):
        return out
    for acct in sorted(os.listdir(SESS)):
        ap = os.path.join(SESS, acct)
        if not UUID.match(acct) or os.path.islink(ap) or not os.path.isdir(ap):
            continue
        for org in sorted(os.listdir(ap)):
            p = os.path.join(ap, org)
            if UUID.match(org) and not os.path.islink(p) and os.path.isdir(p):
                out.append(p)
    return out


def active_scope():
    """The folder of the signed-in account, or None if it cannot be told."""
    try:
        with open(os.path.join(APP, "config.json")) as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    acct, org = cfg.get("lastKnownAccountUuid"), cfg.get("lastActiveOrgUuid")
    del cfg
    if not (isinstance(acct, str) and isinstance(org, str) and UUID.match(acct) and UUID.match(org)):
        return None
    return os.path.join(SESS, acct, org)


def app_running():
    try:
        out = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, check=True).stdout
    except Exception:
        return True  # cannot tell: assume it is running
    return any(l.strip().endswith(".app/Contents/MacOS/Claude") for l in out.splitlines())


def short(p):
    return "/".join(x[:8] for x in os.path.relpath(p, SESS).split(os.sep))


class ScanError(Exception):
    pass


def session_names(d):
    """Names of local_*.json entries in d. Raises ScanError if d cannot be listed."""
    try:
        return sorted(n for n in os.listdir(d) if NAME.match(n))
    except OSError as e:
        raise ScanError(f"cannot list {short(d)}: {e.strerror}")


# ---------------------------------------------------------------- reading session files

_cache = {}  # path -> (stat key, result)


def _key(st):
    # ctime changes on every write and cannot be set back, so an in-place change is always seen
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def read_session(path, quiet=True):
    """Read one session file.

    ("ok", bytes, sha256, archived, mtime_ns)  a settled, valid session file
    ("changing",)  modified less than 2 s ago (only with quiet=True), or changed while read
    ("invalid",)   not a regular file, or not a session file this tool understands
    ("gone",)      missing
    ("error",)     exists but cannot be read (permissions, I/O)"""
    try:
        st1 = os.lstat(path)
    except FileNotFoundError:
        return ("gone",)
    except OSError:
        return ("error",)
    if not stat.S_ISREG(st1.st_mode):
        return ("invalid",)
    age = time.time_ns() - st1.st_mtime_ns
    if quiet and 0 <= age < QUIET_NS:
        return ("changing",)
    hit = _cache.get(path)
    if hit and hit[0] == _key(st1):
        return hit[1]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st2 = os.fstat(f.fileno())
            if not stat.S_ISREG(st2.st_mode) or st2.st_size > MAX_SIZE:
                return ("invalid",)
            b = f.read(MAX_SIZE + 1)
            st3 = os.fstat(f.fileno())
        st4 = os.lstat(path)
    except FileNotFoundError:
        return ("gone",)
    except OSError:
        return ("error",)
    if not (_key(st1) == _key(st2) == _key(st3) == _key(st4)) or len(b) != st3.st_size:
        return ("changing",)
    r = ("invalid",)
    try:
        data = json.loads(b)
    except (ValueError, RecursionError):
        data = None
    sid = os.path.basename(path)[:-5]
    if (isinstance(data, dict) and data.get("sessionId") == sid
            and isinstance(data.get("cliSessionId"), str) and data["cliSessionId"]):
        r = ("ok", b, hashlib.sha256(b).hexdigest(), data.get("isArchived") is True, st3.st_mtime_ns)
    _cache[path] = (_key(st3), r)
    return r


def mtime_ns(path):
    try:
        return os.lstat(path).st_mtime_ns
    except OSError:
        return None


# ---------------------------------------------------------------- writing

def write_atomic(dst, b, mt_ns, allowed, expect=None):
    """Write bytes to dst unless, at the last moment, dst is newer than mt_ns, dst is no longer the
    file that was checked (expect = its stat key, or None for "no file"), or writing is no longer
    allowed. Returns True if written.

    A save by another program in the instant between that last check and the rename is not detected;
    the rename is atomic, but there is no lock the app would honour."""
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=os.path.dirname(dst))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.utime(tmp, ns=(mt_ns, mt_ns))
        try:
            st = os.lstat(dst)
            now = _key(st)
        except FileNotFoundError:
            st, now = None, None
        if st is not None and st.st_mtime_ns >= mt_ns:
            return False
        if now != expect or not allowed():
            return False
        os.replace(tmp, dst)
        return True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sync_idx(d, ctx, allowed, quiet=True):
    """Bring d/archived-sessions.idx in line with the session files in d. Returns True if it changed
    (in a dry run: would change).

    Only sessions whose file was read cleanly are added or removed; every other entry stays as it is.
    A missing idx is left missing (the app creates it). An idx of unknown shape is left alone.
    The idx is replaced only if it did not change since it was read."""
    idx_path = os.path.join(d, "archived-sessions.idx")
    try:
        st0 = os.lstat(idx_path)
        with open(idx_path, "rb") as f:
            raw = f.read()
        idx = json.loads(raw)
    except FileNotFoundError:
        return False
    except (ValueError, OSError, RecursionError):
        ctx.log(f"{short(d)}: archived-sessions.idx unreadable; left alone", once_key=("idx", d))
        return False
    if (not isinstance(idx, dict) or not isinstance(idx.get("archived"), list)
            or not all(isinstance(x, str) for x in idx["archived"])):
        ctx.log(f"{short(d)}: archived-sessions.idx has an unknown shape; left alone", once_key=("idx", d))
        return False
    have = set(idx["archived"])
    want = set(have)
    for n in session_names(d):
        sid = n[:-5]
        r = read_session(os.path.join(d, n), quiet=quiet)
        if r[0] == "changing":
            return False  # try again next round
        if r[0] == "ok":
            (want.add if r[3] else want.discard)(sid)
    if have == want:
        return False
    ctx.log(f"{short(d)}: archive index {len(have)} -> {len(want)}")
    if ctx.dry:
        return True
    idx["archived"] = sorted(want)
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.chmod(tmp, 0o600)
        try:
            unchanged = _key(os.lstat(idx_path)) == _key(st0)
        except OSError:
            unchanged = False
        if unchanged and allowed():
            os.replace(tmp, idx_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


# ---------------------------------------------------------------- one round

def mirror_round(ctx, writable, readable, allowed=lambda d: True, quiet=True):
    """Bring every folder in `writable` up to the newest valid copy of each session found in `readable`.

    Returns the number of session files written (in a dry run: that would be written)."""
    listed = {}
    for d in readable:
        try:
            listed[d] = set(session_names(d))
        except ScanError as e:
            ctx.log(f"skip folder: {e}", once_key=("scan", d))
    readable = [d for d in readable if d in listed]
    writable = [d for d in writable if d in listed]
    names = sorted(set().union(*listed.values())) if listed else []
    written = 0
    seen = set()
    for n in names:
        try:
            copies, waiting = {}, False
            for d in readable:
                if n not in listed[d]:
                    continue
                p = os.path.join(d, n)
                seen.add(p)
                copies[d] = read_session(p, quiet=quiet)
                if copies[d][0] == "error":
                    ctx.log(f"cannot read {n} in {short(d)}; that session waits", once_key=("rerr", d, n))
                if copies[d][0] in ("changing", "error"):
                    waiting = True
            if waiting:
                continue  # wait until every copy has settled and can be read
            ok = {d: r for d, r in copies.items() if r[0] == "ok"}
            if not ok:
                if any(r[0] == "invalid" for r in copies.values()):
                    ctx.log(f"skip {n}: no copy is a session file this tool understands", once_key=("bad", n))
                continue
            src = max(ok, key=lambda d: ok[d][4])
            _, b, digest, _, mt = ok[src]
            rivals = [d for d, r in ok.items() if r[4] == mt and r[2] != digest]
            if rivals:
                ctx.log(f"conflict {n}: {short(src)} and {short(rivals[0])} differ with the same time; left alone",
                        once_key=("conflict", n, mt))
                continue
            if mt > time.time_ns() + QUIET_NS:
                ctx.log(f"note {n}: newest copy is dated in the future", once_key=("future", n, mt))
            for t in writable:
                if t == src:
                    continue
                r = copies.get(t)
                if r is not None and r[0] != "ok":
                    ctx.log(f"skip {n} in {short(t)}: existing file is not a session file this tool understands",
                            once_key=("badtarget", t, n))
                    continue
                if r is not None and r[4] >= mt:
                    continue
                if not allowed(t):
                    continue
                tp = os.path.join(t, n)
                try:
                    expect = _key(os.lstat(tp)) if r is not None else None
                except FileNotFoundError:
                    expect = None
                try:
                    done = ctx.dry or write_atomic(tp, b, mt, lambda: allowed(t), expect)
                except OSError as e:
                    ctx.log(f"cannot write {n} to {short(t)}: {e.strerror}", once_key=("werr", t, n))
                    continue
                if done:
                    ctx.log(f"{'update' if r is not None else 'add'} {n} {short(src)} -> {short(t)}")
                    written += 1
        except Exception as e:  # one bad session must not stop the others
            ctx.log(f"error on {n}: {e!r}", once_key=("nerr", n, repr(e)))
    for p in [p for p in _cache if p not in seen]:
        del _cache[p]
    for t in writable:
        if allowed(t):
            try:
                sync_idx(t, ctx, lambda: allowed(t), quiet=quiet)
            except ScanError as e:
                ctx.log(f"skip index: {e}", once_key=("scan", t))
            except Exception as e:
                ctx.log(f"error on index in {short(t)}: {e!r}", once_key=("ierr", t, repr(e)))
    return written


def others_allowed(act):
    """Writing is allowed only into folders that are not the signed-in one, while that stays so."""
    return lambda d: d != act and active_scope() == act


# ---------------------------------------------------------------- modes

def loop(interval):
    ctx = Ctx()
    ctx.log(f"loop start, every {interval:g}s")
    last, since = object(), time.monotonic()
    while True:
        started = time.monotonic()
        try:
            act = active_scope()
            if act != last:
                ctx.log(f"signed-in account: {short(act) if act else 'unknown'}")
                last, since = act, time.monotonic()
            all_ = scopes()
            if act in all_ and time.monotonic() - since >= SETTLE:
                mirror_round(ctx, [d for d in all_ if d != act], all_, others_allowed(act))
        except Exception as e:
            ctx.log(f"error: {e!r}", once_key=("err", repr(e)))
        time.sleep(max(0.5, interval - (time.monotonic() - started)))


def status():
    act = active_scope()
    all_ = scopes()
    known = act in all_
    print(f"signed-in account: {short(act) if known else 'unknown'}")
    print(f"Claude app running: {'yes' if app_running() else 'no'}")
    for d in all_:
        names = session_names(d)
        arch = 0
        for n in names:
            r = read_session(os.path.join(d, n), quiet=False)
            if r[0] == "ok" and r[3]:
                arch += 1
        print(f"  {short(d):20} {len(names):5} sessions, {arch} archived{'  <- signed in' if d == act else ''}")
    if len(all_) < 2:
        print("only one account folder found: sign in to your other account once so the app creates its folder")
    if known:
        print("a mirror round now would write:")
        if not mirror_round(Ctx(dry=True, to_file=False), [d for d in all_ if d != act], all_):
            print("  nothing")
    return 0 if known else 1


def main():
    ap = argparse.ArgumentParser(description="Mirror Claude desktop Code sidebar sessions across accounts.")
    ap.add_argument("--status", action="store_true", help="show accounts and what a round would write (writes nothing)")
    ap.add_argument("--merge", action="store_true",
                    help="one-off, with the Claude app quit: bring every folder, the signed-in one included, "
                         "up to the newest copy of every session")
    ap.add_argument("--force", action="store_true", help="with --merge: run even if the Claude app seems to be running")
    ap.add_argument("--dry-run", action="store_true", help="say what would be written, write nothing")
    ap.add_argument("--loop", type=float, default=None, help="mirror every N seconds, N >= 1 (what the login item runs)")
    a = ap.parse_args()
    if a.loop is not None and (a.dry_run or a.merge or a.status or a.loop < 1):
        sys.exit("--loop needs N >= 1 and cannot be combined with --dry-run, --merge or --status")
    if not os.path.isdir(SESS):
        sys.exit(f"not found: {SESS} (is the Claude desktop app installed and signed in?)")
    if a.status:
        sys.exit(status())
    if a.loop is not None:
        return loop(a.loop)
    ctx = Ctx(dry=a.dry_run)
    all_ = scopes()
    if a.merge:
        if app_running() and not a.force:
            sys.exit("quit the Claude app first (⌘Q), then run --merge again")
        state = {"t": 0.0, "quit": True}

        def app_still_quit(d):  # look again at most twice a second
            if not a.force and time.monotonic() - state["t"] > 0.5:
                state.update(t=time.monotonic(), quit=state["quit"] and not app_running())
            return a.force or state["quit"]

        n = mirror_round(ctx, all_, all_, app_still_quit, quiet=False)
        if not app_still_quit(None) or not (a.force or not app_running()):
            sys.exit(f"the Claude app was opened during the merge; {n} file(s) written. Quit it and run --merge again.")
        print(f"{n} file(s) {'would be ' if a.dry_run else ''}written." + ("" if a.dry_run else " Open the Claude app."))
        return
    act = active_scope()
    if act not in all_:
        sys.exit("cannot tell which account is signed in (open the Claude app and sign in once)")
    n = mirror_round(ctx, [d for d in all_ if d != act], all_, others_allowed(act))
    print(f"{n} file(s) {'would be ' if a.dry_run else ''}written.")


if __name__ == "__main__":
    main()
