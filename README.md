<div align="center">

# claude-session-mirror

**Switch Claude accounts. Keep your sessions.**

When one account runs out, sign in to the next and pick up right where you left off.

[![macOS](https://img.shields.io/badge/macOS-000000?style=flat-square&logo=apple&logoColor=white)](#install)
[![Python 3 · no dependencies](https://img.shields.io/badge/python_3-no_dependencies-3776AB?style=flat-square&logo=python&logoColor=white)](claude_session_mirror.py)
[![Tests](https://img.shields.io/badge/tests-74_passing-2ea44f?style=flat-square)](tests/test_mirror.py)
[![MIT](https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square)](LICENSE)

[Install](#install) · [How it works](#how-it-works) · [FAQ](#faq)

<br>

<img src="assets/social.png" alt="Two Claude accounts showing the same Code sidebar" width="100%">

</div>

<br>

The Claude desktop app keeps a separate Code sidebar for each account. Switch accounts and the list is empty, even though every conversation is still on your disk. **claude-session-mirror** puts the same list in every account and keeps it that way.

<table>
<tr>
<td width="33%" valign="top">

**🗂 Same list everywhere**<br>
Every session from every account, with its title, folder and archive state.

</td>
<td width="33%" valign="top">

**⚡ Seconds, not steps**<br>
New sessions, renames and archives reach your other accounts on their own, in seconds.

</td>
<td width="33%" valign="top">

**↩️ Undo built in**<br>
Before anything is replaced, the old version is kept. Put it back with one command.

</td>
</tr>
<tr>
<td valign="top">

**🔒 Hands off your sign-in**<br>
No Keychain, tokens or cookies. It never switches accounts or opens the app.

</td>
<td valign="top">

**🧩 Any number of accounts**<br>
Personal, work, a third one: sign in once and it joins.

</td>
<td valign="top">

**🪶 One small file**<br>
A single Python script on Apple's built-in Python. Nothing to install.

</td>
</tr>
</table>

## Install

Quit the Claude app, then run:

```sh
# back up first
cp -Rp ~/Library/Application\ Support/Claude/claude-code-sessions ~/claude-sessions-backup

git clone https://github.com/lumpinif/claude-session-mirror.git ~/claude-session-mirror
cd ~/claude-session-mirror

/usr/bin/python3 claude_session_mirror.py --merge   # bring all accounts together once
./install.sh                                        # keep them together from now on
```

Open the app. Your sessions from the other accounts are in the sidebar.

The background job starts at login and never opens Claude. After that you don't think about it. Switch accounts the way you always do.

## Check on it

```console
$ /usr/bin/python3 claude_session_mirror.py --status
signed-in account: 7c1e9a02/4b8d3f10
Claude app running: yes
  2f6b0d55/91ae7c3e      519 sessions, 367 archived
  7c1e9a02/4b8d3f10      519 sessions, 367 archived  <- signed in
a mirror round now would do:
  nothing
```

| Command | What it does |
|---|---|
| `--status` | Accounts, which one is signed in, and what a sync would change now |
| `--merge` | Bring every account up to date at once (app quit) |
| `--restore FILE` | Put back an earlier version of one session (app quit) |
| `--dry-run` | Show what any of the above would do, without doing it |

The log is at `~/Library/Application Support/claude-session-mirror/mirror.log`.

## How it works

The app stores one small JSON file per sidebar session, in a folder per account. The conversations live in `~/.claude/projects/`, which every account already shares. The background job keeps those small files the same in every account folder:

1. **It writes only to signed-out accounts.** It never writes the folder of the account you're using, so it never competes with the app.
2. **The latest change wins.** A ledger tracks which version each folder has, so an older copy doesn't overwrite a newer edit.
3. **Nothing is replaced without a copy.** The old version is gzipped into `replaced/` first. The last 10 per session are kept.
4. **When in doubt, it waits.** It copies only finished, valid files and skips a round it can't read completely.

<details>
<summary><b>The details</b></summary>

<br>

- Session files are at `~/Library/Application Support/Claude/claude-code-sessions/<account>/<organization>/local_<id>.json`. It writes only those and `archived-sessions.idx`.
- The signed-in account is read from two fields of the app's `config.json`. Nothing else in that file is used.
- If two accounts edited the same session, the later edit wins. The other version stays in `replaced/`.
- A file is copied only when it is valid session JSON and has been unchanged for 2 seconds. Writes are atomic. After an account switch the job waits 15 seconds.
- If a folder can't be listed or the ledger can't be read, it does nothing until it can. A bad file holds back only that session.
- **Known limits.** A save that lands in the instant between the last check and the write is lost. So is a write by a program that opened a session file before it was replaced. We have not seen either happen. Edits made in the last few seconds before you switch reach the account you switch to after your next switch, or at once if you quit the app and run `--merge`.

</details>

## FAQ

<details>
<summary><b>Does deleting a session delete it everywhere?</b></summary>

<br>No. A deleted session stays in the other accounts and comes back. An account that was signed out can't tell "deleted" from "not seen yet", and a wrong guess loses data. To clear a session everywhere, archive it.

</details>

<details>
<summary><b>How do I get an earlier version back?</b></summary>

<br>Earlier versions are in `~/Library/Application Support/claude-session-mirror/replaced/<session id>/`, newest with the highest number. Quit the app and run `--restore` on one of them (try `--dry-run` first). It changes only that session.

</details>

<details>
<summary><b>I added another account.</b></summary>

<br>Sign in to it, open the Code tab once, quit the app, run `--merge`, then open the app.

</details>

<details>
<summary><b>Will a Claude app update break it?</b></summary>

<br>It relies on the app's internal files, which can change with any update. Files it doesn't recognise are left alone. Run `--status` after an update to check.

</details>

<details>
<summary><b>Is anything different when I continue a session in another account?</b></summary>

<br>Models and connectors are per account, so a session may open with a different model or without a connector. The app may say it can't use thinking written in the other organization, but the conversation is all there. Continuing sends the conversation to that account's organization, so mind this with work and personal accounts.

</details>

<details>
<summary><b>How do I update or uninstall it?</b></summary>

<br>To update, run `git pull` and then `./install.sh`. To uninstall, run `./uninstall.sh`. Your session files stay as they are.

</details>

<br>

<div align="center">
<sub>Unofficial and not affiliated with Anthropic · MIT · Tests: <code>/usr/bin/python3 -m unittest discover -s tests</code> (fake home folder, never your real data)</sub>
</div>
