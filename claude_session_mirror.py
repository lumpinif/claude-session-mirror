#!/usr/bin/env python3
"""claude-session-mirror: keep the Claude desktop app's Code sidebar the same across accounts on one Mac.

Unofficial. Not affiliated with Anthropic. macOS only. Python 3.9+ (the system /usr/bin/python3 works).

The Claude desktop app keeps one Code sidebar folder per account and organization:

    ~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json

Each local_*.json is one sidebar session (title, folder, archived flag, ...). The conversation itself
lives in ~/.claude/projects/, which all accounts on the Mac share.

Rules of a mirror round:

- Only folders the app is NOT using are written: every folder except the signed-in one (taken from two
  fields of the app's config.json). The signed-in account gets the others' changes while it is signed
  out, and shows them the next time you switch to it.
- A ledger remembers, for each folder, which version of each session it last had, and which version
  was last mirrored. A change made on top of the last mirrored version wins. A change made on top of
  an older copy (for example in an account that had not received the latest version yet) is a
  conflict: the newest one by modification time wins. Without history (first run), the newest copy
  by modification time wins.
- Every version the mirror replaces is kept first, compressed, in replaced/ in the data folder
  (the last few per session).
- If any account folder or the ledger cannot be read, the round does nothing.
- A file is used only if it is a regular file with valid session JSON that has not changed for 2 s.
  The bytes written are the bytes that were checked; writes are atomic and keep the source's
  modification time. Right before each write the target file and the signed-in account are checked
  again.
- After the signed-in account changes, nothing is written for SETTLE seconds.
- archived-sessions.idx in each written folder is updated for the sessions that could be read.
- Deletions are not mirrored: a deleted session comes back from the other accounts. Archive instead.
- Only local_*.json and archived-sessions.idx are written in the app's folders. Nothing else from
  config.json is used, printed or stored. No credential store is accessed.

--merge (with the app quit) writes every folder, the signed-in one included, once.
"""
import argparse, contextlib, copy, datetime, fcntl, gzip, hashlib, json, os, re, signal, stat, subprocess, sys, tempfile, time, zlib

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude")
SESS = os.path.join(APP, "claude-code-sessions")
DATA = os.path.join(HOME, "Library", "Application Support", "claude-session-mirror")
LOG = os.path.join(DATA, "mirror.log")
STATE = os.path.join(DATA, "state.json")
LOCK = os.path.join(DATA, "lock")
KEPT = os.path.join(DATA, "replaced")

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME = re.compile(r"^local_[A-Za-z0-9_-]+\.json$")
QUIET_NS = 2 * 10**9
MAX_SIZE = 4 * 1024 * 1024  # a session file is a few KB
SETTLE = 15
LOG_MAX = 1024 * 1024
TMP_PREFIX = ".claude-session-mirror-"  # every temp file this tool makes starts with this
KEEP_PER_SESSION = 10  # earlier versions kept per session, compressed


class Ctx:
    def __init__(self, dry=False, to_file=True):
        self.dry, self.to_file = dry, to_file
        self.reported = set()
        self.problems = 0  # things a one-off run must report as not done

    def log(self, msg, once_key=None):
        if once_key is not None:
            if once_key in self.reported:
                return
            self.reported.add(once_key)
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}" + (" (dry run)" if self.dry else "")
        print(line, flush=True)
        if self.to_file and not self.dry:
            try:
                private_dir(DATA)
                if os.path.exists(LOG) and os.path.getsize(LOG) > LOG_MAX:
                    os.replace(LOG, LOG + ".1")
                fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "a") as f:
                    f.write(line + "\n")
            except OSError:
                pass  # logging must never stop the mirror


def private_dir(d):
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)


def short(p):
    return "/".join(x[:8] for x in os.path.relpath(p, SESS).split(os.sep))


def rel(p):
    return os.path.relpath(p, SESS)


# ---------------------------------------------------------------- folders and accounts

class ScanError(Exception):
    pass


class LedgerError(Exception):
    pass


def scopes():
    """Real <account uuid>/<organization uuid> folders, no links."""
    out = []
    if not os.path.isdir(SESS) or os.path.islink(SESS):
        return out
    for acct in sorted(os.listdir(SESS)):
        ap = os.path.join(SESS, acct)
        if not UUID.match(acct):
            continue
        try:
            st = os.lstat(ap)
        except OSError as e:
            raise ScanError(f"cannot look at account folder {acct[:8]}: {e.strerror}")
        if not stat.S_ISDIR(st.st_mode):
            continue
        try:
            orgs = sorted(os.listdir(ap))
        except OSError as e:
            raise ScanError(f"cannot list account folder {acct[:8]}: {e.strerror}")
        for org in orgs:
            p = os.path.join(ap, org)
            if not UUID.match(org):
                continue
            try:
                st = os.lstat(p)
            except OSError as e:
                raise ScanError(f"cannot look at {acct[:8]}/{org[:8]}: {e.strerror}")
            if stat.S_ISDIR(st.st_mode):
                out.append(p)
    return out


def active_scope():
    """The folder of the signed-in account (it may not exist yet), or None if it cannot be told."""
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
    """True if a Claude desktop app of this user is running (or if that cannot be told)."""
    try:
        out = subprocess.run(["ps", "-xww", "-o", "comm="], capture_output=True, text=True, check=True,
                             stdin=subprocess.DEVNULL).stdout
    except Exception:
        return True
    return any(l.strip().endswith(".app/Contents/MacOS/Claude") for l in out.splitlines())


def session_names(d):
    """Names of local_*.json entries in d. Raises ScanError if d cannot be listed."""
    try:
        return sorted(n for n in os.listdir(d) if NAME.match(n))
    except OSError as e:
        raise ScanError(f"cannot list {short(d)}: {e.strerror}")


# ---------------------------------------------------------------- reading session files

_cache = {}  # path -> (stat key, result)
_protect = set()  # kept files that must not be pruned now (the one --restore is using)
_future = {}  # path -> (stat key, first seen) for files dated in the future


def _key(st):
    # ctime changes on every write and cannot be set back, so an in-place change is always seen
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def _no_constant(name):
    raise ValueError(f"not JSON: {name}")


def read_session(path, quiet=True):
    """Read one session file.

    ("ok", bytes, sha256, archived, mtime_ns, stat key)  a settled, valid session file;
                   archived is True, False or None (a value this tool does not know)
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
    if quiet and age < 0:
        # dated in the future: wait until it has looked the same for QUIET_NS
        first = _future.setdefault(path, (_key(st1), time.time_ns()))
        if first[0] != _key(st1):
            _future[path] = (_key(st1), time.time_ns())
            return ("changing",)
        if time.time_ns() - first[1] < QUIET_NS:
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
        data = json.loads(b, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        data = None
    sid = os.path.basename(path)[:-5]
    if (isinstance(data, dict) and data.get("sessionId") == sid
            and isinstance(data.get("cliSessionId"), str) and data["cliSessionId"]):
        a = data.get("isArchived")
        r = ("ok", b, hashlib.sha256(b).hexdigest(), a if isinstance(a, bool) else None, st3.st_mtime_ns, _key(st3))
    _cache[path] = (_key(st3), r)
    return r


# ---------------------------------------------------------------- the ledger

def new_ledger():
    return {"v": 1, "seen": {}, "latest": {}}


def load_ledger(ctx):
    try:
        with open(STATE) as f:
            led = json.load(f)
        if (isinstance(led, dict) and led.get("v") == 1 and isinstance(led.get("seen"), dict)
                and isinstance(led.get("latest"), dict)):
            led.pop("winners", None)  # from an earlier version of this tool
            hexd = re.compile(r"[0-9a-f]{64}")
            if all(isinstance(k, str) and isinstance(v, str) and hexd.fullmatch(v)
                   for t in (led["seen"], led["latest"]) for k, v in t.items()):
                return led
        raise LedgerError("state.json has an unknown shape")
    except FileNotFoundError:
        return new_ledger()
    except (ValueError, OSError) as e:
        raise LedgerError(f"state.json cannot be read ({e})")


def save_ledger(led):
    private_dir(DATA)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=DATA)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(led, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def keep_version(ctx, n, b, digest):
    """Save a version of session n before it is replaced, compressed, in replaced/<session>/.
    Keeps the last KEEP_PER_SESSION versions per session. Returns the path."""
    folder = os.path.join(KEPT, n[:-5])
    try:
        have = sorted((x for x in os.listdir(folder) if re.match(r"^\d+-[0-9a-f]{12}\.json\.gz$", x)),
                      key=lambda x: int(x.split("-")[0]))
    except FileNotFoundError:
        have = []
    seq = int(have[-1].split("-")[0]) + 1 if have else 1
    path = os.path.join(folder, f"{seq:06d}-{digest[:12]}.json.gz")
    if ctx.dry:
        return path
    for x in have:
        if x.split("-")[1][:12] == digest[:12]:
            try:
                with gzip.open(os.path.join(folder, x)) as f:
                    if hashlib.sha256(f.read()).hexdigest() == digest:
                        if x != have[-1] and os.path.realpath(os.path.join(folder, x)) not in _protect:
                            os.replace(os.path.join(folder, x), path)  # kept already: make it the newest
                            return path
                        return os.path.join(folder, x)
            except (OSError, EOFError, zlib.error):
                pass
    private_dir(KEPT)
    private_dir(folder)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=folder)
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
                f.write(b)
            raw.flush()
            os.fsync(raw.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    names = sorted(set(have + [os.path.basename(path)]), key=lambda x: int(x.split("-")[0]))
    for x in [x for x in names if os.path.realpath(os.path.join(folder, x)) not in _protect][:-KEEP_PER_SESSION]:
        try:
            os.unlink(os.path.join(folder, x))
        except OSError:
            pass
    return path


# ---------------------------------------------------------------- writing

def write_atomic(dst, b, mt_ns, allowed, expect=None, newer_only=True):
    """Write bytes to dst, keeping modification time mt_ns. Refused (returns False) if, at the last
    moment, dst is no longer the file that was checked (expect = its stat key, None for "no file"),
    writing is no longer allowed, or (with newer_only) dst is as new as mt_ns or newer.

    A save by another program in the instant between that last check and the rename is not detected:
    the rename is atomic, but there is no lock the app would honour."""
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=os.path.dirname(dst))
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
        if newer_only and st is not None and st.st_mtime_ns >= mt_ns:
            return False
        if now != expect or not allowed():
            return False
        os.replace(tmp, dst)
        return True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sync_idx(d, ctx, allowed, quiet=True, only=None):
    """Bring d/archived-sessions.idx in line with the session files in d. Returns True if it changed
    (in a dry run: would change).

    Only sessions whose file was read cleanly are added or removed; every other entry stays as it is.
    A missing idx is left missing (the app creates it). An idx of unknown shape is left alone.
    The idx is replaced only if it did not change since it was read."""
    idx_path = os.path.join(d, "archived-sessions.idx")
    try:
        st0 = os.lstat(idx_path)
        if not stat.S_ISREG(st0.st_mode) or st0.st_size > MAX_SIZE:
            raise ValueError("not a regular file")
        fd = os.open(idx_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_SIZE + 1)
        idx = json.loads(raw, parse_constant=_no_constant)
    except FileNotFoundError:
        return False
    except (ValueError, OSError, RecursionError):
        ctx.log(f"{short(d)}: archived-sessions.idx unreadable; left alone", once_key=("idx", d))
        return False
    if (not isinstance(idx, dict) or idx.get("v") != 1 or not isinstance(idx.get("archived"), list)
            or not all(isinstance(x, str) for x in idx["archived"])):
        ctx.log(f"{short(d)}: archived-sessions.idx has an unknown shape; left alone", once_key=("idx", d))
        return False
    have = set(idx["archived"])
    want = set(have)
    for n in session_names(d):
        if only is not None and n != only:
            continue
        sid = n[:-5]
        r = read_session(os.path.join(d, n), quiet=quiet)
        if r[0] == "changing":
            return False  # try again next round
        if r[0] == "ok" and r[3] is not None:
            (want.add if r[3] else want.discard)(sid)
    if have == want:
        return False
    ctx.log(f"{short(d)}: archive index {len(have)} -> {len(want)}")
    if ctx.dry:
        return True
    idx["archived"] = sorted(want)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(idx, f, separators=(",", ":"), allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        try:
            unchanged = _key(os.lstat(idx_path)) == _key(st0)
        except OSError:
            unchanged = False
        if unchanged and allowed():
            os.replace(tmp, idx_path)
            return True
        return False
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------- deciding one session

def decide(ctx, n, ok, led):
    """Pick the version of session n to mirror. ok: folder -> ("ok", bytes, digest, archived, mtime).

    Returns (source folder, ledger_mode) or (None, _) to leave the session alone this round.
    Picks only: whatever it replaces is kept by mirror_round."""
    latest = led["latest"].get(n)
    seen = lambda d: led["seen"].get(rel(d) + "/" + n)
    holders = [d for d in ok if ok[d][2] == latest]
    fresh = [d for d in ok if ok[d][2] != seen(d) and ok[d][2] != latest]  # changed, and not just caught up
    if latest is None or (not holders and not fresh):
        # no history: the newest copy wins
        src = max(ok, key=lambda d: ok[d][4])
        if any(r[4] == ok[src][4] and r[2] != ok[src][2] for r in ok.values()):
            ctx.log(f"conflict {n}: copies differ with the same time; left alone", once_key=("tie", n, ok[src][4]))
            ctx.problems += 1
            return None, False
        return src, False
    if not fresh:
        return max(holders, key=lambda d: ok[d][4]), True
    contenders = {}  # digest -> folder with the newest copy of it
    for d in fresh:
        if ok[d][2] not in contenders or ok[d][4] > ok[contenders[ok[d][2]]][4]:
            contenders[ok[d][2]] = d
    if holders and any(seen(d) != latest for d in fresh) and not any(seen(d) == latest for d in fresh):
        # some change was made on top of an older copy: the last mirrored version competes too
        contenders[latest] = max(holders, key=lambda d: ok[d][4])
    src = max(contenders.values(), key=lambda d: ok[d][4])
    if len(contenders) > 1:
        if any(ok[d][4] == ok[src][4] for d in contenders.values() if d != src):
            ctx.log(f"conflict {n}: versions differ with the same time; left alone", once_key=("tie", n, ok[src][4]))
            ctx.problems += 1
            return None, True
        ctx.log(f"conflict {n}: the newer version from {short(src)} wins; "
                f"the others are kept in replaced/ when they are replaced", once_key=("conflict", n, ok[src][2]))
    return src, True


# ---------------------------------------------------------------- one round

def mirror_round(ctx, writable, readable, allowed=lambda d: True, quiet=True, led=None, only=None, force=None):
    """Bring every folder in `writable` to the chosen version of each session found in `readable`.

    If any folder cannot be listed, nothing is done this round. Every version that is replaced is
    kept first (see keep_version).
    only: handle just this session name. force: folder whose copy wins, without asking the ledger.
    Returns the number of changes made (in a dry run: that would be made), index updates included."""
    led = copy.deepcopy(led) if (led is not None and ctx.dry) else (led if led is not None else new_ledger())
    listed = {}
    for d in dict.fromkeys(readable + writable):
        if not os.path.lexists(d) and d in writable:
            listed[d] = set()  # a folder --merge is about to create
            continue
        try:
            listed[d] = set(session_names(d))
        except ScanError as e:
            ctx.log(f"skip round: {e}", once_key=("scan", d))
            ctx.problems += 1
            return 0
    names = sorted(set().union(*listed.values())) if listed else []
    if only is not None:
        names = [x for x in names if x == only]
    changes = 0
    seen_paths = set()
    for n in names:
        try:
            copies, waiting = {}, False
            for d in readable:
                if n not in listed[d]:
                    continue
                p = os.path.join(d, n)
                seen_paths.add(p)
                copies[d] = read_session(p, quiet=quiet)
                if copies[d][0] == "error":
                    ctx.log(f"cannot read {n} in {short(d)}; that session waits", once_key=("rerr", d, n))
                    ctx.problems += 1
                if copies[d][0] in ("changing", "error"):
                    waiting = True
            if waiting:
                continue  # wait until every copy has settled and can be read
            ok = {d: r for d, r in copies.items() if r[0] == "ok"}
            for d, r in copies.items():
                if r[0] == "invalid" and d not in writable:
                    ctx.log(f"{n} in {short(d)} is not a session file this tool understands; it is left alone",
                            once_key=("badsrc", d, n))
            if not ok:
                if any(r[0] == "invalid" for r in copies.values()):
                    ctx.log(f"skip {n}: no copy is a session file this tool understands", once_key=("bad", n))
                    ctx.problems += 1
                continue
            src, ledger_mode = (force, True) if force in ok else decide(ctx, n, ok, led)
            if src is None:
                continue
            _, b, digest, _, mt, _ = ok[src]
            now_in = {d: ok[d][2] for d in ok}
            for t in writable:
                r = copies.get(t)
                if r is not None and r[0] != "ok":
                    ctx.log(f"skip {n} in {short(t)}: existing file is not a session file this tool understands",
                            once_key=("badtarget", t, n))
                    ctx.problems += 1
                    continue
                if r is not None and r[2] == digest:
                    continue
                if not ledger_mode and r is not None and r[4] >= mt:
                    continue
                if not allowed(t):
                    continue
                if not ctx.dry and not os.access(t, os.W_OK | os.X_OK):
                    ctx.log(f"cannot write to {short(t)}; {n} waits", once_key=("wperm", t))
                    ctx.problems += 1
                    continue
                if r is not None:
                    try:
                        keep_version(ctx, n, r[1], r[2])
                    except OSError as e:
                        ctx.log(f"cannot keep a copy of {n} from {short(t)} ({e.strerror}); not replacing it",
                                once_key=("kerr", t, n))
                        ctx.problems += 1
                        continue
                try:
                    done = ctx.dry or write_atomic(os.path.join(t, n), b, mt, lambda: allowed(t),
                                                   r[5] if r is not None else None, newer_only=not ledger_mode)
                except OSError as e:
                    ctx.log(f"cannot write {n} to {short(t)}: {e.strerror}", once_key=("werr", t, n))
                    ctx.problems += 1
                    continue
                if done:
                    ctx.log(f"{'update' if r is not None else 'add'} {n} {short(src)} -> {short(t)}")
                    changes += 1
                    now_in[t] = digest
            led["latest"][n] = digest
            for d, h in now_in.items():
                led["seen"][rel(d) + "/" + n] = h
        except Exception as e:  # one bad session must not stop the others
            ctx.log(f"error on {n}: {e!r}", once_key=("nerr", n, repr(e)))
            ctx.problems += 1
    for p in [p for p in _cache if p not in seen_paths]:
        del _cache[p]
    if names and only is None:
        present = set(names)
        for n in [n for n in led["latest"] if n not in present]:
            del led["latest"][n]
        for k in [k for k in led["seen"] if k.rsplit("/", 1)[-1] not in present]:
            del led["seen"][k]
    for t in writable:
        if os.path.isdir(t) and allowed(t):
            try:
                if sync_idx(t, ctx, lambda: allowed(t), quiet=quiet, only=only):
                    changes += 1
            except ScanError as e:
                ctx.log(f"skip index: {e}", once_key=("scan", t))
            except Exception as e:
                ctx.log(f"error on index in {short(t)}: {e!r}", once_key=("ierr", t, repr(e)))
                ctx.problems += 1
    return changes


def others_allowed(act):
    """Writing is allowed only into folders that are not the signed-in one, while that stays so."""
    return lambda d: d != act and active_scope() == act


class Locked:
    """One mirror at a time: the login item's rounds, --merge and one-off runs take turns."""

    def __enter__(self):
        private_dir(DATA)
        self.fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def clean_temp(folders):
    """Remove temp files this tool left behind when it was stopped mid-write (older than a minute),
    in the given session folders (not the one signed in now), the data folder and replaced/."""
    act = active_scope()
    places = [d for d in folders if d != act] + [DATA]
    try:
        places += [os.path.join(KEPT, x) for x in os.listdir(KEPT)]
    except OSError:
        pass
    pat = re.compile("^" + re.escape(TMP_PREFIX) + r"[a-z0-9_]{8}$")
    for d in places:
        try:
            for n in os.listdir(d):
                p = os.path.join(d, n)
                if pat.match(n) and time.time() - os.lstat(p).st_mtime > 60:
                    os.unlink(p)
        except OSError:
            pass


# ---------------------------------------------------------------- modes

def loop(interval):
    ctx = Ctx()
    ctx.log(f"loop start, every {interval:g}s")
    last, since, cleaned_on = object(), time.monotonic(), None
    while True:
        started = time.monotonic()
        try:
            act = active_scope()
            if act != last:
                ctx.log(f"signed-in account: {short(act) if act else 'unknown'}")
                last, since = act, time.monotonic()
            try:
                all_ = scopes() if act else []
            except ScanError as e:
                ctx.log(f"skip round: {e}", once_key=("scan", str(e)))
                all_, act = [], None
            if act and act not in all_:
                # no such folder (yet): a new account, or config.json caught halfway through a switch.
                # Writing now could hit the folder the app is opening, so wait.
                ctx.log(f"signed-in account {short(act)} has no sidebar folder; waiting", once_key=("nofolder", act))
            elif act and time.monotonic() - since >= SETTLE:
                writable = [d for d in all_ if d != act]
                with Locked():
                    if cleaned_on != datetime.date.today():
                        clean_temp(writable)
                        cleaned_on = datetime.date.today()
                    try:
                        led = load_ledger(ctx)  # read every round: --merge may have run, or it was moved away
                    except LedgerError as e:
                        ctx.log(f"not mirroring: {e}. Move it away to start without history.", once_key=("led", str(e)))
                        led = None
                    if led is not None:
                        before = json.dumps(led, sort_keys=True)
                        mirror_round(ctx, writable, all_, others_allowed(act), led=led)
                        if json.dumps(led, sort_keys=True) != before:
                            save_ledger(led)
        except Exception as e:
            ctx.log(f"error: {e!r}", once_key=("err", repr(e)))
        time.sleep(max(0.5, interval - (time.monotonic() - started)))


def status():
    act = active_scope()
    bad = 0
    try:
        all_ = scopes()
    except ScanError as e:
        print(f"cannot read the sessions folder: {e}")
        all_, bad = [], 1
    if act is None:
        print("signed-in account: unknown (open the Claude app and sign in once)")
    else:
        print(f"signed-in account: {short(act)}" + ("" if act in all_ else " (no Code sidebar folder yet)"))
    print(f"Claude app running: {'yes' if app_running() else 'no'}")
    for d in all_:
        try:
            names = session_names(d)
        except ScanError as e:
            print(f"  {short(d):20} {e}")
            bad += 1
            continue
        arch = 0
        for n in names:
            r = read_session(os.path.join(d, n), quiet=False)
            if r[0] == "ok" and r[3]:
                arch += 1
            elif r[0] == "error":
                bad += 1
                print(f"  cannot read {n} in {short(d)}")
        print(f"  {short(d):20} {len(names):5} sessions, {arch} archived{'  <- signed in' if d == act else ''}")
    if len(all_) < 2:
        print("only one account folder found: sign in to your other account and open the Code tab once")
    if act is not None and act not in all_ and not bad:
        print("the background job waits until the signed-in account has a sidebar folder (open the Code tab once)")
        return 1
    if act is not None and not bad:
        print("a mirror round now would do:")
        _cache.clear()  # do not reuse reads made above without the settling check
        try:
            led = load_ledger(Ctx(to_file=False))
        except LedgerError as e:
            print(f"  nothing: {e}. Move it away to start without history.")
            return 1
        pctx = Ctx(dry=True, to_file=False)
        if not mirror_round(pctx, [d for d in all_ if d != act], all_, led=led):
            print("  nothing")
        for d in all_:
            if d != act and not os.access(d, os.W_OK | os.X_OK):
                print(f"  cannot write to {short(d)}")
                pctx.problems += 1
        if pctx.problems:
            print("some of it cannot be done now; see the lines above")
            return 1
    return 0 if act is not None and not bad else 1


def main():
    ap = argparse.ArgumentParser(description="Mirror Claude desktop Code sidebar sessions across accounts.")
    ap.add_argument("--status", action="store_true", help="show accounts and what a round would do (writes nothing)")
    ap.add_argument("--merge", action="store_true",
                    help="one-off, with the Claude app quit: bring every folder, the signed-in one included, "
                         "up to date")
    ap.add_argument("--force", action="store_true", help="with --merge or --restore: run even if the Claude app seems to be running "
                         "(only when you are sure it is quit; the check looks for its process)")
    ap.add_argument("--restore", metavar="FILE",
                    help="with the Claude app quit: put a kept version (a .json.gz in replaced/) back in every folder")
    ap.add_argument("--dry-run", action="store_true", help="say what would be done, write nothing")
    ap.add_argument("--loop", type=float, default=None, help="mirror every N seconds, N >= 1 (what the login item runs)")
    a = ap.parse_args()
    if a.restore and (a.merge or a.status or a.loop is not None):
        sys.exit("--restore cannot be combined with --merge, --status or --loop")
    if a.loop is not None and (a.dry_run or a.merge or a.status or a.loop < 1):
        sys.exit("--loop needs N >= 1 and cannot be combined with --dry-run, --merge or --status")
    if not os.path.isdir(SESS):
        sys.exit(f"not found: {SESS} (is the Claude desktop app installed and signed in?)")
    # let cleanup run when stopped; launchd stopping the loop is normal, a one-off run stopped is not done
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0 if a.loop is not None else 1))
    if a.status:
        sys.exit(status())
    if a.loop is not None:
        return loop(a.loop)
    try:
        restore(a) if a.restore else one_off(a)
    except ScanError as e:
        sys.exit(f"nothing done: {e}")
    except LedgerError as e:
        sys.exit(f"nothing done: {e}. Move {STATE} away to start without history.")


def differing(folders):
    """Sessions whose copies are not all the same (missing copies count as different)."""
    _cache.clear()
    seen = {}
    for d in folders:
        for n in session_names(d):
            r = read_session(os.path.join(d, n), quiet=False)
            seen.setdefault(n, {})[d] = r[2] if r[0] == "ok" else f"{r[0]} in {d}"
    return sorted(n for n, c in seen.items() if len(c) < len(folders) or len(set(c.values())) > 1)


def restore(a):
    """Put a kept version of one session back in every folder, with the app quit. Uses the ordinary
    round for that one session only, with the chosen version as the winner: what it replaces is kept,
    unreadable folders stop it, the archive index is updated, the app is checked before every write."""
    if app_running() and not a.force:
        sys.exit("quit the Claude app first (⌘Q), then run --restore again")
    try:
        with gzip.open(a.restore) as f:
            b = f.read(MAX_SIZE + 1)
    except (OSError, EOFError, zlib.error) as e:
        sys.exit(f"nothing done: {a.restore} is not a kept version this tool can read ({e})")
    _protect.add(os.path.realpath(a.restore))
    ctx = Ctx(dry=a.dry_run)
    reopened = []

    def app_still_quit(d):
        if a.force or a.dry_run:
            return True
        if reopened or app_running():
            reopened.append(d)
            return False
        return True

    with tempfile.TemporaryDirectory(prefix=TMP_PREFIX) as stage:
        try:
            n = json.loads(b)["sessionId"] + ".json"
        except (ValueError, KeyError, TypeError):
            n = ""
        r = ("invalid",)
        if NAME.match(n) and len(b) <= MAX_SIZE:
            with open(os.path.join(stage, n), "wb") as f:
                f.write(b)
            r = read_session(os.path.join(stage, n), quiet=False)
        if r[0] != "ok":
            sys.exit(f"nothing done: {a.restore} is not a session file this tool understands")
        os.utime(os.path.join(stage, n), ns=(time.time_ns(),) * 2)
        with (contextlib.nullcontext() if a.dry_run else Locked()):
            led = load_ledger(ctx)
            all_ = scopes()
            if not all_:
                sys.exit("nothing done: no account folders found")
            changes = mirror_round(ctx, all_, all_ + [stage], app_still_quit, quiet=False, led=led,
                                   only=n, force=stage)
            led["seen"].pop(rel(stage) + "/" + n, None)
            if not a.dry_run:
                save_ledger(led)
                _cache.clear()
                wrong = [short(d) for d in all_ if read_session(os.path.join(d, n), quiet=False)[2:3] != (r[2],)]
                if wrong:
                    print(f"{n} does not hold the chosen version in: {', '.join(wrong)}")
                    ctx.problems += 1
    if reopened:
        sys.exit("the Claude app was opened during the restore; quit it and run --restore again")
    if ctx.problems:
        sys.exit(f"{changes} change(s); not every folder could be restored, see the messages above")
    print(f"{changes} change(s) {'would be done' if a.dry_run else 'done. Open the Claude app.'}")


def one_off(a):
    ctx = Ctx(dry=a.dry_run)
    what = "would be done" if a.dry_run else "done"
    if a.merge:
        if app_running() and not a.force:
            sys.exit("quit the Claude app first (⌘Q), then run --merge again")
        act = active_scope()
        reopened = []

        def app_still_quit(d):  # looked at before every write
            if a.force or a.dry_run:
                return True
            if reopened or app_running():
                reopened.append(d)
                return False
            return True

        with (contextlib.nullcontext() if a.dry_run else Locked()):
            led = load_ledger(ctx)
            found = scopes()
            if not found:
                sys.exit("nothing done: no account folders found (open the Code tab once in each account)")
            if act is not None and act not in found and not a.dry_run and app_still_quit(act):
                if os.path.islink(SESS) or os.path.islink(os.path.dirname(act)) or os.path.lexists(act):
                    sys.exit(f"nothing done: {short(act)} exists but is not a plain folder")
                private_dir(act)  # the signed-in account has no sidebar folder yet
                found = scopes()
            all_ = found + ([act] if a.dry_run and act is not None and act not in found else [])
            if not all_:
                sys.exit("nothing done: no account folders found")
            n = mirror_round(ctx, all_, all_, app_still_quit, quiet=False, led=led)
            if not a.dry_run:
                save_ledger(led)
                differ = differing(all_)
                if differ:
                    print(f"{len(differ)} session(s) still differ between folders, e.g. {differ[0]}")
                    ctx.problems += 1
        if reopened:
            sys.exit(f"the Claude app was opened during the merge; it stopped after {n} change(s). "
                     "Quit the app and run --merge again.")
        if ctx.problems:
            sys.exit(f"{n} change(s) {what}, but not everything could be done; see the messages above.")
        print(f"{n} change(s) {what}." + ("" if a.dry_run else " Open the Claude app."))
        return
    act = active_scope()
    if act is None:
        sys.exit("cannot tell which account is signed in (open the Claude app and sign in once)")
    with (contextlib.nullcontext() if a.dry_run else Locked()):
        led = load_ledger(ctx)
        all_ = scopes()
        if act not in all_:
            sys.exit("the signed-in account has no Code sidebar folder; open the Code tab once, "
                     "or quit the app and use --merge")
        n = mirror_round(ctx, [d for d in all_ if d != act], all_, others_allowed(act), led=led)
        if not a.dry_run:
            save_ledger(led)
    if ctx.problems:
        sys.exit(f"{n} change(s) {what}, but not everything could be done; see the messages above.")
    print(f"{n} change(s) {what}.")


if __name__ == "__main__":
    main()
