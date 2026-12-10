# claude-session-mirror

Use more than one Claude account on the same Mac and keep **one Code sidebar**: the same sessions, the same archive state, in every account.

Unofficial. Not affiliated with Anthropic. macOS only. One Python file, no dependencies.

## The problem

The Claude desktop app keeps a separate Code sidebar for each account. Sign in with another account and your sessions are gone from the sidebar, even though the conversations are still on your disk.

## What it does

- Every session you have in one account shows up in the others, and you can continue it there.
- New sessions, renames and other changes follow within seconds.
- Archive a session in one account, and it is archived in all of them.
- Delete a session in one account, and the other accounts' copies move to a trash folder you can restore from. Nothing is deleted.
- A third account works the same way: sign in once, and it is included.

What it does **not** do:

- It does not sign you in or switch accounts. It never reads or writes credentials, tokens or cookies.
- It does not start, quit or open the Claude app.
- It does not share per-account settings: plugins, connectors, scheduled tasks and the sidebar's own layout stay separate.

## How it works

The desktop app stores one small JSON file per sidebar session:

```
~/Library/Application Support/Claude/claude-code-sessions/<account id>/<organization id>/local_<id>.json
```

The conversation itself is in `~/.claude/projects/`, which all accounts on the Mac already share. A session file is only the sidebar's pointer to it: title, folder, archived flag.

So the script copies those files between the account folders:

1. The account that is signed in now is the source. The script reads which one it is from two id fields in the app's `config.json` (`lastKnownAccountUuid`, `lastActiveOrgUuid`). It reads nothing else there.
2. Every 5 seconds, it copies the source's new or changed session files to the other accounts' folders. The app does not use those folders while their accounts are signed out, so nothing is written under the app's feet.
3. It copies a file only when the target is missing or older. It never overwrites a newer file. Copies are atomic (temp file, then rename).
4. The archived flag lives in the file, so archiving follows automatically. The script also updates each target's `archived-sessions.idx`.
5. When a session disappears from the source, it moves the other copies to `~/Library/Application Support/claude-session-mirror/trash/`. If more than 3 disappear at once, it treats that as an accident and moves nothing.

The app reads these files when it starts or switches accounts. After you switch, you see the other account's sessions. If one is missing, quit and reopen the app once.

## Install

```sh
git clone <this repo> ~/claude-session-mirror
cd ~/claude-session-mirror
```

First, bring the sessions of your other accounts into the one you are signed in to, and check what would happen:

```sh
/usr/bin/python3 claude_session_mirror.py --merge --dry-run
/usr/bin/python3 claude_session_mirror.py --merge
```

Quit the Claude app (⌘Q) and open it again. Your other accounts' sessions are now in the sidebar.

Then install the background job. It starts at login and keeps running:

```sh
./install.sh
```

Check on it at any time:

```sh
/usr/bin/python3 claude_session_mirror.py --status
tail ~/Library/Application\ Support/claude-session-mirror/mirror.log
```

Uninstall:

```sh
./uninstall.sh
```

Back up `~/Library/Application Support/Claude/claude-code-sessions` before the first `--merge` if you want a way back: `cp -Rp ~/Library/Application\ Support/Claude/claude-code-sessions ~/claude-code-sessions-backup`.

## Good to know

- **Internal format.** This relies on how the app stores its sidebar today. It is not a public API and can change with any update. If it does, the script copies files the app no longer reads. It does not break the app, but check `--status` after big updates.
- **Model per session.** A session may come back with a different model in another account, because accounts can have different models available. Check the model picker before you continue.
- **Connectors.** The app relinks a session's connectors to the account that opens it. Connectors you have not authorized in that account are not available there.
- **Prompt cache.** The first reply after you continue a session in another account may be slower, because the cache does not carry over between accounts.
- **Your data goes where you continue.** Continuing a session in another account sends its conversation to that account's organization. Keep that in mind with work and personal accounts.
- **Your terms still apply.** This only moves your own local files. How you use your accounts is between you and Anthropic's terms.

## Files

| File | Purpose |
|---|---|
| `claude_session_mirror.py` | The mirror. `--status`, `--merge`, `--dry-run`, `--loop N` |
| `install.sh` / `uninstall.sh` | Add or remove the login item (`~/Library/LaunchAgents/local.claude-session-mirror.plist`) |
| `~/Library/Application Support/claude-session-mirror/` | Log, state and trash. Created on first run |

## License

MIT
