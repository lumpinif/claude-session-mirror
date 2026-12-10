#!/usr/bin/env python3
"""claude-session-mirror: keep the Claude desktop app's Code sidebar the same across accounts on one Mac.

Unofficial. Not affiliated with Anthropic. macOS only.

The Claude desktop app keeps one Code sidebar directory per signed-in account:

    ~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json

Each local_*.json describes one sidebar session (title, folder, archived flag, ...). The conversation
itself lives in ~/.claude/projects/, which every account on the Mac already shares. So a session file
copied into another account's directory shows up in that account's sidebar (after the app reloads)
and continues the same conversation.

This script mirrors those files:

- The account that is signed in now is the source. Its session files are copied to the directories
  of every other account, which the app does not use while they are signed out.
- A file is copied only when the target is missing or older. A newer target is never overwritten.
- Copies are atomic (temp file + rename) and keep the source's modification time.
- Archiving is carried over: the archived flag is inside the file, and each target's
  archived-sessions.idx is updated for the sessions copied.
- A session deleted in the source is moved out of the other directories into a trash folder,
  never deleted. If more than MAX_GONE sessions vanish in one round, nothing is moved.
- Only local_*.json and archived-sessions.idx are touched. Per-account files
  (scheduled-tasks.json, account-plugins-sent.json, backlog/, waiting-input/) are left alone.
- No login data is read or written. From the app's config.json only two id fields are read:
  lastKnownAccountUuid and lastActiveOrgUuid.

Usage:
  claude_session_mirror.py --status                 show accounts, counts and what a round would do
  claude_session_mirror.py --merge [--dry-run]      one-off: copy sessions from all other accounts into the
                                                    signed-in one (first setup), then restart the app
  claude_session_mirror.py [--dry-run]              one mirror round
  claude_session_mirror.py --loop 5                 mirror every 5 seconds (what the launch agent runs)
"""
import argparse, datetime, json, os, shutil, sys, tempfile, time

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude")
SESS = os.path.join(APP, "claude-code-sessions")
DATA = os.path.join(HOME, "Library", "Application Support", "claude-session-mirror")
STATE = os.path.join(DATA, "state.json")
LOG = os.path.join(DATA, "mirror.log")
TRASH = os.path.join(DATA, "trash")
MAX_GONE = 3  # more sessions than this vanishing in one round is treated as an accident, not deletions


def log(msg, quiet=False):
    os.makedirs(DATA, exist_ok=True)
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    if not quiet:
        print(line)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def active_scope():
    cfg = read_json(os.path.join(APP, "config.json")) or {}
    acct, org = cfg.get("lastKnownAccountUuid"), cfg.get("lastActiveOrgUuid")
    del cfg
    if not acct or not org:
        return None
    path = os.path.join(SESS, acct, org)
    return path if os.path.isdir(path) and not os.path.islink(path) else None


def all_scopes():
    out = []
    if not os.path.isdir(SESS):
        return out
    for acct in sorted(os.listdir(SESS)):
        ap = os.path.join(SESS, acct)
        if not os.path.isdir(ap) or os.path.islink(ap):
            continue
        for org in sorted(os.listdir(ap)):
            p = os.path.join(ap, org)
            if os.path.isdir(p) and not os.path.islink(p):
                out.append(p)
    return out


def short(p):
    rel = os.path.relpath(p, SESS).split(os.sep)
    return "/".join(x[:8] for x in rel)


def session_ids(d):
    return {n[:-5] for n in os.listdir(d) if n.startswith("local_") and n.endswith(".json")}


def atomic_copy(src, dst):
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=os.path.dirname(dst))
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def update_idx(dst_dir, sid, archived, dry):
    idx_path = os.path.join(dst_dir, "archived-sessions.idx")
    idx = read_json(idx_path)
    if not isinstance(idx, dict) or not isinstance(idx.get("archived"), list):
        return
    if (sid in idx["archived"]) == archived:
        return
    if archived:
        idx["archived"] = sorted(idx["archived"] + [sid])
    else:
        idx["archived"].remove(sid)
    if dry:
        return
    fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=dst_dir)
    with os.fdopen(fd, "w") as f:
        json.dump(idx, f, separators=(",", ":"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, idx_path)


def copy_newer(src_dir, dst_dirs, dry, quiet=False):
    """Copy every session of src_dir to dst_dirs where the target is missing or older."""
    n = 0
    for sid in sorted(session_ids(src_dir)):
        sp = os.path.join(src_dir, sid + ".json")
        data = read_json(sp)
        if data is None:  # being written; next round
            continue
        smt = os.path.getmtime(sp)
        for d in dst_dirs:
            dp = os.path.join(d, sid + ".json")
            if os.path.exists(dp) and os.path.getmtime(dp) >= smt:
                continue
            action = "update" if os.path.exists(dp) else "add"
            log(f"{action} {sid} {short(src_dir)} -> {short(d)}" + (" (dry run)" if dry else ""), quiet)
            if not dry:
                atomic_copy(sp, dp)
            update_idx(d, sid, bool(data.get("isArchived")), dry)
            n += 1
    return n


def mirror_round(dry=False, quiet=False):
    src = active_scope()
    if not src:
        return 0
    others = [d for d in all_scopes() if d != src]
    n = copy_newer(src, others, dry, quiet)
    state = read_json(STATE) or {}
    ids = session_ids(src)
    known = set(state.get(src, []))
    gone = sorted(sid for sid in known - ids if not os.path.exists(os.path.join(src, sid + ".json")))
    if len(gone) > MAX_GONE:
        log(f"WARNING: {len(gone)} sessions vanished from {short(src)} at once; moving nothing (limit {MAX_GONE})", quiet)
        return n
    for sid in gone:
        for d in others:
            dp = os.path.join(d, sid + ".json")
            if os.path.exists(dp):
                tdir = os.path.join(TRASH, str(datetime.date.today()), short(d).replace("/", "_"))
                log(f"deleted in {short(src)}: move {sid} from {short(d)} to trash" + (" (dry run)" if dry else ""), quiet)
                if not dry:
                    os.makedirs(tdir, exist_ok=True)
                    shutil.move(dp, os.path.join(tdir, sid + ".json"))
                update_idx(d, sid, False, dry)
                n += 1
    if not dry:
        state[src] = sorted(ids)
        os.makedirs(DATA, exist_ok=True)
        with open(STATE, "w") as f:
            json.dump(state, f, indent=1)
    return n


def status():
    src = active_scope()
    print(f"signed-in account: {short(src) if src else 'unknown'}")
    for d in all_scopes():
        ids = session_ids(d)
        arch = sum(1 for s in ids if (read_json(os.path.join(d, s + '.json')) or {}).get("isArchived"))
        print(f"  {short(d):20} {len(ids):5} sessions, {arch} archived{'  <- source' if d == src else ''}")
    print("a mirror round now would do:")
    if not mirror_round(dry=True):
        print("  nothing")


def main():
    ap = argparse.ArgumentParser(description="Mirror Claude desktop Code sidebar sessions across accounts.")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--merge", action="store_true", help="copy from all other accounts into the signed-in one")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--loop", type=float, default=0, help="repeat every N seconds")
    a = ap.parse_args()
    if not os.path.isdir(SESS):
        sys.exit(f"not found: {SESS} (is the Claude desktop app installed and signed in?)")
    if a.status:
        return status()
    if a.merge:
        src = active_scope()
        if not src:
            sys.exit("cannot tell which account is signed in")
        n = sum(copy_newer(d, [src], a.dry_run) for d in all_scopes() if d != src)
        print(f"{n} file(s) {'would be ' if a.dry_run else ''}copied into {short(src)}."
              + ("" if a.dry_run or not n else " Quit and reopen the Claude app to see them."))
        return
    if not a.loop:
        n = mirror_round(a.dry_run)
        print(f"{n} change(s){' (dry run)' if a.dry_run else ''}")
        return
    log(f"loop start, every {a.loop}s", quiet=True)
    last = None
    while True:
        src = active_scope()
        if src != last:
            log(f"signed-in account: {short(src) if src else None}", quiet=True)
            last = src
        try:
            mirror_round(quiet=True)
        except Exception as e:
            log(f"error: {e!r}", quiet=True)
        time.sleep(a.loop)


if __name__ == "__main__":
    main()
