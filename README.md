# Termux Bridge — GitHub queue

This repository is PUBLIC. Task bodies and result comments are visible to everyone. Do not send passwords, tokens, private logs, personal files, or sensitive information.

## How it works
- ChatGPT creates an issue titled [TERMUX] followed by a short task name.
- The Termux worker polls open issues every 12 seconds.
- It accepts issues authored by morotv82-gif only.
- It posts the output as a comment, then closes the issue.

## Current safety scope
Read-only inspection commands: pwd, ls, grep, cat, head, tail, wc, stat, sha256sum, du, file.
The worker handles these commands in Python; it does not invoke a shell or subprocess. `find` is intentionally disabled.
Options are restricted, file reads have size limits, and resolved paths must remain inside the configured project root (including symlink checks). Public issue bodies and result comments remain visible to everyone. This is a prototype, not an OS-level sandbox.

## Termux setup
1. Install Python: pkg install python
2. Download termux_bridge.py from this repository to ~/storage/downloads/termux_bridge.py
3. Create a fine-grained GitHub token scoped to this repository with Issues: Read and write. Keep it only on the phone. Never paste it into ChatGPT or commit it.
4. Create ~/.termux-bridge-github.json locally with:
   {"token":"YOUR_TOKEN","root":"~/storage/shared/Download/CastlevaniaLoS"}
5. Run:
```bash
chmod 600 ~/.termux-bridge-github.json
   python ~/storage/downloads/termux_bridge.py
```


Keep Termux running. Android battery optimization may stop background work.

## Task format
Create an issue titled [TERMUX] list project files. Its body must contain a fenced code block whose language is command, with this command inside:
ls -lah .

The worker posts the result publicly and closes the issue.
