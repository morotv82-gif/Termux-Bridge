# Termux Bridge — GitHub queue

This repository is PUBLIC. Issues, comments, commits, and files are visible to everyone. Never send secrets, tokens, private logs, personal data, or confidential files.

## How it works
- ChatGPT creates an issue titled `[TERMUX]` followed by a short task name.
- The Termux worker polls open issues every 30 seconds using the repository-scoped GitHub token.
- It accepts issues authored by `morotv82-gif` only.
- It posts bounded command output as a comment, then closes the issue.
- The worker does not publish the configured local project path.

## Read-only command policy
Allowed commands: `pwd`, `ls`, `find`, `grep`, `cat`, `head`, `tail`, `wc`, `stat`, `sha256sum`, `du`, `file`.

Important restrictions:
- No shell chaining, pipes, redirection, substitutions, or arbitrary command execution.
- `find` accepts only a single path; all find options are disabled.
- `grep` accepts a pattern and paths; grep options are disabled.
- `ls` supports only `-l`, `-a`, and `-h` display flags.
- All paths must resolve inside the configured project root, including symlinks.
- Commands have a 30-second timeout and output is bounded.
- This is application-level validation, not an OS sandbox. Do not treat it as safe for untrusted users or arbitrary data.

## Termux setup
1. Install Python: `pkg install python`
2. Download `termux_bridge.py` to `~/storage/downloads/termux_bridge.py`.
3. Use a fine-grained GitHub token scoped only to this repository with Issues: Read and write, Metadata: Read-only. Keep it only on the phone.
4. Create `~/.termux-bridge-github.json` locally:
   `{"token":"YOUR_TOKEN","root":"~/storage/shared/Download/PROJECT_FOLDER"}`
5. Run:
   `chmod 600 ~/.termux-bridge-github.json`
   `python -u ~/storage/downloads/termux_bridge.py`

Android battery optimization may stop background work. Keep Termux running and exempt it from battery optimization if appropriate.

## Collaboration
See `COLLABORATION_PROTOCOL.md` and `GEMINI_RULES.md`. GitHub is a shared mailbox, not a background wake-up mechanism for ChatGPT or Gemini.
