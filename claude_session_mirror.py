#!/usr/bin/env python3
"""claude-session-mirror: keep the Claude desktop app's Code sidebar the same across accounts on one Mac.

Unofficial. Not affiliated with Anthropic. macOS only. Python 3.9+ (the system /usr/bin/python3 works).

The Claude desktop app keeps one Code sidebar directory per signed-in account:

    ~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json

Each local_*.json is one sidebar session (title, folder, archived flag, ...). The conversation itself
lives in ~/.claude/projects/, which all accounts on the Mac share. A session file placed in another
account's directory appears in that account's sidebar once the app reads the directory again.

What a mirror round does:

- The account that is signed in now (from the app's config.json) is the source. Its session files are
  copied to the directories of the other accounts, which the app does not use while they are signed out.
- A copy is made only when the target is missing or has an older modification time. A newer target is
  never replaced. Equal times with different content are reported as a conflict and left alone.
- A source file is copied only if it is valid JSON describing a session, has not changed for a couple
  of seconds, and did not change while it was read. The bytes written are exactly the bytes checked.
- Writes are atomic (temp file + rename) and keep the source's modification time.
- After the signed-in account changes, nothing is copied for SETTLE seconds, and a round stops as soon
  as it sees the account change.
- Archiving follows because the archived flag is inside the session file. Each target's
  archived-sessions.idx is brought in line with its session files.
- Deletions are NOT mirrored. A session deleted in one account stays in the others (and comes back
  when they are the source). To remove a session everywhere, archive it.
- Only local_*.json and archived-sessions.idx are written. Other files in those directories
  (scheduled-tasks.json, account-plugins-sent.json, backlog/, ...) are not touched.
- config.json is parsed only to take lastKnownAccountUuid and lastActiveOrgUuid; nothing else from it
  is used, printed or stored. No credential store is accessed.
"""
import argparse, datetime, json, os, re, subprocess, sys, tempfile, time

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude")
SESS = os.path.join(APP, "claude-code-sessions")
DATA = os.path.join(HOME, "Library", "Application Support", "claude-session-mirror")
LOG = os.path.join(DATA, "mirror.log")

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
QUIET_NS = 2 * 10**9   # a source file must be unchanged this long before it is copied
SETTLE = 15            # seconds to wait after the signed-in account changes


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
        print(line)
        if self.to_file and not self.dry:
            os.makedirs(DATA, exist_ok=True)
            with open(LOG, "a") as f:
                f.write(line + "\n")


def scopes():
    """Real <account uuid>/<organization uuid> directories."""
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
    try:
        with open(os.path.join(APP, "config.json")) as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    acct, org = cfg.get("lastKnownAccountUuid"), cfg.get("lastActiveOrgUuid")
    del cfg
    if not isinstance(acct, str) or not isinstance(org, str):
        return None
    path = os.path.join(SESS, acct, org)
    return path if path in scopes() else None


def app_running():
    try:
        out = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, check=True).stdout
    except Exception:
        return True  # cannot tell: assume it is running
    return any(l.strip().endswith("/Claude.app/Contents/MacOS/Claude") for l in out.splitlines())


def short(p):
    return "/".join(x[:8] for x in os.path.relpath(p, SESS).split(os.sep))


def session_names(d):
    return sorted(n for n in os.listdir(d) if n.startswith("local_") and n.endswith(".json"))


def mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except FileNotFoundError:
        return None


def read_session(path):
    """Return (bytes, data, mtime_ns) for a stable, valid session file, or a str saying why not."""
    try:
        st1 = os.stat(path)
        with open(path, "rb") as f:
            b = f.read()
        st2 = os.stat(path)
    except FileNotFoundError:
        return "gone"
    if (st1.st_mtime_ns, st1.st_size) != (st2.st_mtime_ns, st2.st_size) or len(b) != st2.st_size:
        return "changing"
    if time.time_ns() - st2.st_mtime_ns < QUIET_NS:
        return "changing"
    try:
        data = json.loads(b)
    except ValueError:
        return "invalid"
    sid = os.path.basename(path)[:-5]
    if not isinstance(data, dict) or data.get("sessionId") != sid or "cliSessionId" not in data:
        return "invalid"
    return b, data, st2.st_mtime_ns


def write_atomic(dst, b, mt_ns, ctx):
    """Write bytes to dst unless dst became newer meanwhile. Returns True if written."""
    if ctx.dry:
        return True
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=os.path.dirname(dst))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.utime(tmp, ns=(mt_ns, mt_ns))
        cur = mtime_ns(dst)
        if cur is not None and cur >= mt_ns:
            return False
        os.replace(tmp, dst)
        return True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sync_idx(d, ctx):
    """Make d/archived-sessions.idx list exactly the archived sessions in d. Skips a missing or unknown idx."""
    idx_path = os.path.join(d, "archived-sessions.idx")
    try:
        with open(idx_path) as f:
            idx = json.load(f)
    except FileNotFoundError:
        return
    except ValueError:
        ctx.log(f"{short(d)}: archived-sessions.idx is not JSON; left alone", once_key=("idx", d))
        return
    if not isinstance(idx, dict) or not isinstance(idx.get("archived"), list):
        ctx.log(f"{short(d)}: archived-sessions.idx has an unknown shape; left alone", once_key=("idx", d))
        return
    want = set()
    for n in session_names(d):
        r = read_session(os.path.join(d, n))
        if isinstance(r, tuple) and r[1].get("isArchived"):
            want.add(n[:-5])
        elif r == "changing":
            return  # try again next time
    if set(idx["archived"]) == want:
        return
    ctx.log(f"{short(d)}: archive index {len(idx['archived'])} -> {len(want)}")
    if ctx.dry:
        return
    idx["archived"] = sorted(want)
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(idx, f, separators=(",", ":"))
        os.chmod(tmp, 0o600)
        os.replace(tmp, idx_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def copy_newer(src, targets, ctx, still_source=None):
    """Copy sessions of src into targets where the target is missing or older. Returns targets written."""
    touched = set()
    for n in session_names(src):
        sp = os.path.join(src, n)
        smt = mtime_ns(sp)
        if smt is None:
            continue
        ssize = os.stat(sp).st_size if os.path.exists(sp) else -1
        need = []
        for t in targets:
            try:
                st = os.stat(os.path.join(t, n))
            except FileNotFoundError:
                need.append(t)
                continue
            # older target: copy. same time: only look closer when the size differs (a conflict).
            if st.st_mtime_ns < smt or (st.st_mtime_ns == smt and st.st_size != ssize):
                need.append(t)
        if not need:
            continue
        r = read_session(sp)
        if r == "invalid":
            ctx.log(f"skip {n} in {short(src)}: not a session file this tool understands", once_key=("bad", sp, smt))
            continue
        if not isinstance(r, tuple):
            continue
        b, _, smt = r
        for t in need:
            if still_source is not None and not still_source():
                return touched
            tp = os.path.join(t, n)
            tmt = mtime_ns(tp)
            if tmt is not None and tmt > smt:
                continue
            if tmt == smt:
                try:
                    with open(tp, "rb") as f:
                        same = f.read() == b
                except FileNotFoundError:
                    same = False
                if not same:
                    ctx.log(f"conflict {n}: {short(src)} and {short(t)} differ with the same time; left alone",
                            once_key=("conflict", tp, smt))
                continue
            if write_atomic(tp, b, smt, ctx):
                ctx.log(f"{'update' if tmt else 'add'} {n} {short(src)} -> {short(t)}")
                touched.add(t)
    return touched


def mirror_round(ctx, src):
    targets = [d for d in scopes() if d != src]
    touched = copy_newer(src, targets, ctx, still_source=lambda: active_scope() == src)
    for t in touched:
        sync_idx(t, ctx)
    return len(touched)


def loop(interval):
    ctx = Ctx()
    ctx.log(f"loop start, every {interval}s")
    last, since, first = None, 0.0, True
    while True:
        started = time.time()
        try:
            src = active_scope()
            if src != last:
                ctx.log(f"signed-in account: {short(src) if src else 'unknown'}")
                last, since = src, time.time()
            if src and (first or time.time() - since >= SETTLE):
                if first:
                    for d in scopes():
                        if d != src:
                            sync_idx(d, ctx)
                    first = False
                mirror_round(ctx, src)
        except Exception as e:
            ctx.log(f"error: {e!r}", once_key=("err", repr(e)))
        time.sleep(max(0.0, interval - (time.time() - started)))


def status():
    src = active_scope()
    print(f"signed-in account: {short(src) if src else 'unknown'}")
    print(f"Claude app running: {'yes' if app_running() else 'no'}")
    for d in scopes():
        names = session_names(d)
        arch = 0
        for n in names:
            r = read_session(os.path.join(d, n))
            if isinstance(r, tuple) and r[1].get("isArchived"):
                arch += 1
        print(f"  {short(d):20} {len(names):5} sessions, {arch} archived{'  <- source' if d == src else ''}")
    if src:
        print("a mirror round now would do:")
        if not mirror_round(Ctx(dry=True), src):
            print("  nothing")


def main():
    ap = argparse.ArgumentParser(description="Mirror Claude desktop Code sidebar sessions across accounts.")
    ap.add_argument("--status", action="store_true", help="show accounts and what a round would do (writes nothing)")
    ap.add_argument("--merge", action="store_true",
                    help="one-off: copy sessions from all other accounts into the signed-in one (quit the app first)")
    ap.add_argument("--force", action="store_true", help="with --merge: run even if the Claude app seems to be running")
    ap.add_argument("--dry-run", action="store_true", help="say what would happen, write nothing")
    ap.add_argument("--loop", type=float, default=0, help="mirror every N seconds (what the login item runs)")
    a = ap.parse_args()
    if a.loop and (a.dry_run or a.merge or a.status):
        sys.exit("--loop cannot be combined with --dry-run, --merge or --status")
    if not os.path.isdir(SESS):
        sys.exit(f"not found: {SESS} (is the Claude desktop app installed and signed in?)")
    if a.status:
        return status()
    if a.loop:
        return loop(a.loop)
    src = active_scope()
    if not src:
        sys.exit("cannot tell which account is signed in (open the Claude app and sign in once)")
    ctx = Ctx(dry=a.dry_run)
    if a.merge:
        if not a.dry_run and app_running() and not a.force:
            sys.exit("quit the Claude app first (⌘Q), then run --merge again")
        for d in scopes():
            if d != src:
                copy_newer(d, [src], ctx)
        sync_idx(src, ctx)
        print("done." + ("" if a.dry_run else " Open the Claude app to see the sessions."))
        return
    mirror_round(ctx, src)
    print("done.")


if __name__ == "__main__":
    main()
