# claude-session-mirror

**Every Claude account on one Mac gets the same Code sidebar.**

Switch accounts and your sessions are still there: same list, same titles, same archive. Pick one up and keep going.

![Two Claude accounts, one sidebar](assets/social.png)

macOS · one Python file · no dependencies · unofficial, not affiliated with Anthropic

## Why

The Claude desktop app keeps a separate Code sidebar for each account. When one account runs out and you sign in to another, the sidebar is empty. Your conversations are still on disk. The app just doesn't list them.

## What you get

- **One sidebar everywhere.** Sessions from every account show up in every other account.
- **Changes follow you.** New sessions, renames and archives reach your other accounts within seconds.
- **Nothing to do at switch time.** It runs in the background. Switch accounts the way you always do.
- **Any number of accounts.** Add a third one and it joins.
- **Undo built in.** Every version it replaces is kept, so a wrong pick can be restored.

## Install

Quit the Claude app, then:

```sh
# 1. Back up your sidebar
cp -Rp ~/Library/Application\ Support/Claude/claude-code-sessions ~/claude-code-sessions-backup-$(date +%Y%m%d-%H%M%S)

# 2. Get it
git clone https://github.com/lumpinif/claude-session-mirror.git ~/claude-session-mirror
cd ~/claude-session-mirror

# 3. Bring all accounts together once
/usr/bin/python3 claude_session_mirror.py --merge

# 4. Keep them together from now on (runs at login, never opens Claude)
./install.sh
```

Open the app. That's it.

## Commands

| Command | What it does |
|---|---|
| `--status` | Shows each account, the signed-in one, and what a sync would change now |
| `--merge` | Brings every account up to date at once (quit the app first) |
| `--restore FILE` | Puts back an earlier version of one session (quit the app first) |
| `--dry-run` | Add to any command to see what it would do without doing it |

Log: `~/Library/Application Support/claude-session-mirror/mirror.log`

**New account?** Sign in, open the Code tab once, quit the app, run `--merge`.
**Updated the clone?** Run `./install.sh` again.
**Uninstall:** `./uninstall.sh`. Your session files stay as they are.

## What it won't touch

- **Your sign-in.** It never opens the Keychain, tokens or cookies, and never switches accounts.
- **The Claude app.** It never starts, quits or opens it.
- **Deletions.** A session you delete in one account stays in the others and comes back. To clear a session everywhere, archive it.
- **Per-account settings.** Plugins, connectors, scheduled tasks and sidebar layout stay separate.

## Good to know

- **It relies on the app's internal files.** They can change with any app update. Check `--status` after updates.
- **Models and connectors are per account.** A session may open with a different model, or without a connector you haven't connected in that account.
- **Thinking stays with its organization.** Continuing in another account, the app may say it can't use earlier thinking. The conversation itself is all there.
- **Your conversation goes where you continue it.** Continuing in another account sends it to that account's organization. Mind this with work and personal accounts.

<details>
<summary><b>How it works</b></summary>

<br>

The app keeps one small JSON file per sidebar session, per account:

```
~/Library/Application Support/Claude/claude-code-sessions/<account>/<organization>/local_<id>.json
```

The conversation itself lives in `~/.claude/projects/`, which all accounts already share. The background job copies the session files between account folders every 5 seconds:

- **It writes only to signed-out accounts.** The folder of the account you're using is never written while the app runs, so it never fights the app. The signed-in account is read from two fields of the app's `config.json`. Nothing else in that file is used.
- **The latest change wins.** A ledger remembers which version each folder had. An edit on the latest version wins. If two accounts edited the same session, the later edit wins.
- **Nothing is replaced without a copy.** The old version is gzipped into `replaced/` first. The last 10 per session are kept. `--restore` puts one back, and it changes only that session.
- **It copies only finished files.** A file must be valid session JSON and unchanged for 2 seconds. Writes are atomic, so a half-written file can't appear. After an account switch it waits 15 seconds.
- **When in doubt, it does nothing.** If a folder can't be listed or the ledger can't be read, it skips the round. A bad file holds back only that one session.

**Known limits.** Two things are lost if they happen. One is a save by the app in the instant between the last check and the write. The other is a program that writes to a session file it opened before the file was replaced. We have not seen either happen. A session whose file time is in the future waits before it's copied. The account you switch to receives edits made in the last few seconds before the switch only after your next switch. To get them sooner, quit the app and run `--merge`.

</details>

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests
```

The tests run in a temporary fake home folder and never touch your real data.

## License

MIT
