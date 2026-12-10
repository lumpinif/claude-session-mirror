# claude-session-mirror

Use more than one Claude account on the same Mac and keep **one Code sidebar**: the same sessions and the same archive state in every account.

Unofficial. Not affiliated with Anthropic. macOS only. One Python file, no dependencies.

## The problem

The Claude desktop app keeps a separate Code sidebar for each account. Sign in with another account and your sessions are gone from the sidebar, even though the conversations are still on your disk.

## What it does

- Every session from any of your accounts is copied to the others' sidebars. On our Mac we could continue them there (see "Good to know" for what differs).
- New sessions, renames and other changes reach your other accounts within seconds. The account you are signed in to picks up the others' changes the next time you switch to it.
- Archive a session in one account, and it is archived in the others.
- A third account works the same way: sign in to it once, then run `--merge` (below).

What it does **not** do:

- **It does not mirror deletions.** A session you delete in one account stays in the others, and the next time that account is signed out it is copied back. To remove a session everywhere, archive it. (Mirroring deletions safely is hard: an account that was signed out cannot tell "deleted" from "not seen yet", and a wrong guess loses data.)
- It does not sign you in or switch accounts. It does not open the Keychain or any token or cookie store. From the app's `config.json` it takes two account ids. Session files are copied whole, with every field they contain.
- It does not start, quit or open the Claude app.
- It does not share per-account settings: plugins, connectors, scheduled tasks and the sidebar's own layout stay separate.

## How it works

The desktop app stores one small JSON file per sidebar session:

```
~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json
```

The conversation itself is in `~/.claude/projects/`, which all accounts on the Mac already share. The session file holds what the sidebar shows (title, folder, archived flag) and points to the conversation.

The script copies those files between the account folders:

1. **The latest change wins.** Every 5 seconds the script looks at each session in every account folder. A small ledger remembers which version each folder last had and which version was last mirrored. A change made on top of the last mirrored version is copied to the other accounts. A change made on top of an older copy (say you switched accounts before your last edit had been copied, and kept working) is a conflict: the one with the later modification time wins. On the very first run there is no history yet, so the copy with the latest modification time wins.
2. **Never write where the app is working.** It writes only to the folders of accounts that are signed out. The folder of the signed-in account is never written while the mirror runs, so the script and the app do not write the same folder. Right before each write it checks again that the account is still signed out and the file is still the one it looked at. What it cannot rule out: a save that lands in the instant between that check and the write, and a program that keeps a session file open and writes to it after the mirror replaced it. There is no lock the app would honour. We have not seen the app do either. Which account is signed in comes from two fields of the app's `config.json` (`lastKnownAccountUuid`, `lastActiveOrgUuid`); nothing else from that file is used.
3. **Nothing replaced without a copy.** Before the script replaces any version of a session, it keeps that version, compressed, in `replaced/` in the data folder (the last 10 per session). So a wrong pick (a conflict, a clock jump, an old copy written back) can be undone with `--restore`. The one gap is the one in step 2: a save landing in the instant between the last check and the write. If two competing versions have exactly the same time, it logs that and leaves both alone. A file it does not recognise as a session is never overwritten. If any account folder cannot be listed, or the ledger cannot be read, the script does nothing until it can. A single session file that cannot be read only holds back that session.
4. **Only finished, valid files.** A file is copied only when it is a regular file of strict JSON with the session's own id, was last modified more than 2 seconds ago (by its timestamp), and did not change while it was read. `--merge` does not wait the 2 seconds, because the app is quit. The bytes written are the bytes that were checked. Writes are atomic (temp file, then rename).
5. **Account switches.** After the background job sees the signed-in account change, it waits 15 seconds, and it checks the signed-in account again right before every write.
6. **Archive.** The archived flag is in the session file, so archiving follows. The script also updates each written folder's `archived-sessions.idx` for the sessions it can read, and only if the index did not change while it worked. Entries it cannot check are left as they are.
7. **One bad file does not stop the rest.** Files that are not regular files, links, unreadable files and files that are not sessions are skipped and logged once.
8. **One at a time.** The background job, `--merge` and one-off runs take turns through a lock file.

It writes only `local_*.json` and `archived-sessions.idx`. Other files in those folders (scheduled tasks, plugin state, backlog) are not touched.

**When the app shows the copies.** On our Mac, the app read these files when it started, and a copied session appeared after quitting and reopening the app. We have not tested every app version or every way of switching accounts. If a session or a recent change is missing after a switch: the signed-in account receives other accounts' changes only while it is signed out, so changes made in the last seconds before you switched reach it after you switch away and back, or right away if you quit the app and run `--merge`.

## Install

**1. Back up first.** Quit the Claude app, then:

```sh
cp -Rp ~/Library/Application\ Support/Claude/claude-code-sessions ~/claude-code-sessions-backup-$(date +%Y%m%d-%H%M%S)
```

**2. Get the script.**

```sh
git clone https://github.com/lumpinif/claude-session-mirror.git ~/claude-session-mirror
cd ~/claude-session-mirror
/usr/bin/python3 claude_session_mirror.py --status
```

**3. Bring every account up to date once.** With the app still quit (this is the only time the signed-in account's folder is written):

```sh
/usr/bin/python3 claude_session_mirror.py --merge --dry-run
/usr/bin/python3 claude_session_mirror.py --merge
```

Open the app. Your other accounts' sessions should now be in the sidebar.

**4. Install the background job.** It starts at login and keeps running. It never starts the Claude app. It runs its own copy of the script from the data folder, so the cloned folder can live anywhere.

```sh
./install.sh
```

After you update the clone (`git pull`), run `./install.sh` again.

**Check on it:**

```sh
/usr/bin/python3 claude_session_mirror.py --status
tail ~/Library/Application\ Support/claude-session-mirror/mirror.log
```

**Uninstall:**

```sh
./uninstall.sh
```

Session files stay as they are. To go back fully, quit the app and restore the backup from step 1.

**When you add another account:** sign in to it, open the Code tab once, quit the app, run `--merge`, open the app.

## Good to know

- **Internal format.** This relies on how the app stores its sidebar today. It is not a public API and can change with any update. The script skips files that do not look like session files, but it cannot know what a future app version expects. Check `--status` and the sidebar after app updates.
- **Model per session.** On our Mac, a session sometimes came back with a different model in another account, because accounts can have different models available. Check the model picker before you continue.
- **Connectors.** On our Mac, the app relinked a session's connectors to the account that opened it. Connectors you have not authorized in that account are not available there.
- **Every account folder gets every session.** That includes other organizations of the same account. The whole session file is copied, title and folder path included.
- **Edits in the last seconds before a switch.** The account you switch to shows the other account's latest edits only after the next switch. If you change the same session in it meanwhile, that is a conflict: the later change wins and the other version is kept in `replaced/` once it is replaced.
- **Getting an earlier version back.** Kept versions are in `replaced/<session id>/`, the highest number being the most recent. Quit the app, run `/usr/bin/python3 claude_session_mirror.py --restore <that .json.gz file>` (add `--dry-run` first to see what it would do), and open the app. It changes only that one session, in every account folder, and the version it replaces is kept too.
- **Clock.** The ledger decides by what changed, not by time. Time decides only on the first run and between two conflicting versions, so a clock jump can pick the wrong one of those two (the other is kept in `replaced/`).
- **Earlier thinking stays with its organization.** On our Mac, continuing a session in another account showed a notice from the app: Claude can't use the thinking written while signed in to the other organization, it is not deleted, and the next replies may be slower and use more tokens. The visible conversation was all there.
- **Your data goes where you continue.** Continuing a session in another account sends its conversation to that account's organization. Keep that in mind with work and personal accounts.
- **Python.** `/usr/bin/python3` is Apple's. On a Mac without the Command Line Tools, macOS offers to install them the first time it runs.
- **Your terms still apply.** This only copies your own local files. How you use your accounts is governed by Anthropic's terms.

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests
```

Every test runs in a temporary fake home folder. Nothing touches your real data.

## Files

| File | Purpose |
|---|---|
| `claude_session_mirror.py` | The mirror. `--status`, `--merge`, `--restore FILE`, `--dry-run`, `--loop N`. A one-off run without options mirrors once (no 15-second wait) |
| `install.sh` / `uninstall.sh` | Add or remove the login item (`~/Library/LaunchAgents/local.claude-session-mirror.plist`) |
| `tests/` | Tests, run against fake folders |
| `~/Library/Application Support/claude-session-mirror/` | The job's copy of the script, `mirror.log`, the ledger `state.json`, earlier versions in `replaced/`. Readable only by you |

## License

MIT
