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
import argparse, datetime, hashlib, json, os, re, subprocess, sys, tempfile, time

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude")
SESS = os.path.join(APP, "claude-code-sessions")
DATA = os.path.join(HOME, "Library", "Application Support", "claude-session-mirror")
LOG = os.path.join(DATA, "mirror.log")

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME = re.compile(r"^local_[A-Za-z0-9_-]+\.json$")
QUIET_NS = 2 * 10**9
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
    return any(re.search(r"/Claude[^/]*\.app/Contents/MacOS/", l) for l in out.splitlines())


def short(p):
    return "/".join(x[:8] for x in os.path.relpath(p, SESS).split(os.sep))


def session_names(d):
    try:
        return sorted(n for n in os.listdir(d) if NAME.match(n))
    except OSError:
        return []


# ---------------------------------------------------------------- reading session files

_cache = {}  # path -> ((mtime_ns, size, inode), result)


def read_session(path, quiet=True):
    """("ok", bytes, sha256, archived, mtime_ns) for a settled valid session file,
    otherwise ("changing",), ("invalid",) or ("gone",)."""
    try:
        st1 = os.stat(path)
    except OSError:
        return ("gone",)
    key = (st1.st_mtime_ns, st1.st_size, st1.st_ino)
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    if quiet and time.time_ns() - st1.st_mtime_ns < QUIET_NS:
        return ("changing",)
    try:
        with open(path, "rb") as f:
            b = f.read()
            st2 = os.fstat(f.fileno())
    except IsADirectoryError:
        _cache[path] = (key, ("invalid",))
        return ("invalid",)
    except OSError:
        return ("gone",)
    if (st2.st_mtime_ns, st2.st_size, st2.st_ino) != key or len(b) != st2.st_size:
        return ("changing",)
    r = ("invalid",)
    try:
        data = json.loads(b)
    except ValueError:
        data = None
    sid = os.path.basename(path)[:-5]
    if (isinstance(data, dict) and data.get("sessionId") == sid
            and isinstance(data.get("cliSessionId"), str) and data["cliSessionId"]):
        r = ("ok", b, hashlib.sha256(b).hexdigest(), data.get("isArchived") is True, st2.st_mtime_ns)
    _cache[path] = (key, r)
    return r


def mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


# ---------------------------------------------------------------- writing

def write_atomic(dst, b, mt_ns, allowed):
    """Write bytes to dst unless dst became newer meanwhile or writing is no longer allowed."""
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=os.path.dirname(dst))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.utime(tmp, ns=(mt_ns, mt_ns))
        cur = mtime_ns(dst)
        if (cur is not None and cur >= mt_ns) or not allowed():
            return False
        os.replace(tmp, dst)
        return True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sync_idx(d, ctx, allowed, quiet=True):
    """Keep d/archived-sessions.idx in line with the session files in d.

    A missing idx is left missing (the app creates it). An idx of unknown shape is left alone.
    Entries for files that exist but are not readable sessions are kept."""
    idx_path = os.path.join(d, "archived-sessions.idx")
    try:
        with open(idx_path) as f:
            idx = json.load(f)
    except FileNotFoundError:
        return False
    except (ValueError, OSError):
        ctx.log(f"{short(d)}: archived-sessions.idx unreadable; left alone", once_key=("idx", d))
        return False
    if (not isinstance(idx, dict) or not isinstance(idx.get("archived"), list)
            or not all(isinstance(x, str) for x in idx["archived"])):
        ctx.log(f"{short(d)}: archived-sessions.idx has an unknown shape; left alone", once_key=("idx", d))
        return False
    have = set(idx["archived"])
    want = set()
    for n in session_names(d):
        sid = n[:-5]
        r = read_session(os.path.join(d, n), quiet=quiet)
        if r[0] == "ok":
            if r[3]:
                want.add(sid)
        elif r[0] == "changing":
            return False  # try again next round
        elif r[0] == "invalid" and sid in have:
            want.add(sid)
    if have == want:
        return False
    ctx.log(f"{short(d)}: archive index {len(have)} -> {len(want)}")
    if ctx.dry or not allowed():
        return True
    idx["archived"] = sorted(want)
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.chmod(tmp, 0o600)
        if allowed():
            os.replace(tmp, idx_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


# ---------------------------------------------------------------- one round

def mirror_round(ctx, writable, readable, allowed=lambda d: True, quiet=True):
    """Bring every folder in `writable` up to the newest valid copy of each session found in `readable`.

    Returns the number of session files written (in a dry run: that would be written)."""
    names = sorted({n for d in readable for n in session_names(d)})
    written = 0
    for n in names:
        copies, waiting = {}, False
        for d in readable:
            p = os.path.join(d, n)
            if os.path.lexists(p):
                copies[d] = read_session(p, quiet=quiet)
                if copies[d][0] == "changing":
                    waiting = True
        if waiting:
            continue  # wait until every copy has settled
        ok = {d: r for d, r in copies.items() if r[0] == "ok"}
        if not ok:
            if copies:
                ctx.log(f"skip {n}: no copy is a session file this tool understands", once_key=("bad", n))
            continue
        src = max(ok, key=lambda d: ok[d][4])
        _, b, digest, _, mt = ok[src]
        rivals = [d for d, r in ok.items() if r[4] == mt and r[2] != digest]
        if rivals:
            ctx.log(f"conflict {n}: {short(src)} and {short(rivals[0])} differ with the same time; left alone",
                    once_key=("conflict", n, mt))
            continue
        for t in writable:
            if t == src:
                continue
            r = copies.get(t)
            if r is not None and r[0] != "ok":
                ctx.log(f"skip {n} in {short(t)}: existing file is not a session file this tool understands",
                        once_key=("badtarget", t, n))
                continue
            cur = r[4] if r else mtime_ns(os.path.join(t, n))
            if cur is not None and cur >= mt:
                continue
            if not allowed(t):
                continue
            if ctx.dry or write_atomic(os.path.join(t, n), b, mt, lambda: allowed(t)):
                ctx.log(f"{'update' if cur is not None else 'add'} {n} {short(src)} -> {short(t)}")
                written += 1
    if not ctx.dry:
        for t in writable:
            if allowed(t):
                sync_idx(t, ctx, lambda: allowed(t), quiet=quiet)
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
        last = [0.0, True]

        def app_still_quit(d):  # look again at most once a second
            if not a.force and time.monotonic() - last[0] > 1:
                last[:] = [time.monotonic(), not app_running()]
            return a.force or last[1]

        n = mirror_round(ctx, all_, all_, app_still_quit, quiet=False)
        print(f"{n} file(s) {'would be ' if a.dry_run else ''}written." + ("" if a.dry_run else " Open the Claude app."))
        return
    act = active_scope()
    if act not in all_:
        sys.exit("cannot tell which account is signed in (open the Claude app and sign in once)")
    n = mirror_round(ctx, [d for d in all_ if d != act], all_, others_allowed(act))
    print(f"{n} file(s) {'would be ' if a.dry_run else ''}written.")


if __name__ == "__main__":
    main()
