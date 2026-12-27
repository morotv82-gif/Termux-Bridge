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
   chmod 600 ~/.termux-bridge-github.json
   python ~/storage/downloads/termux_bridge.py

Keep Termux running. Android battery optimization may stop background work.

## Task format
Create an issue titled [TERMUX] list project files. Its body must contain a fenced code block whose language is command, with this command inside:
ls -lah .

The worker posts the result publicly and closes the issue.


## v2.8 — scoped Android shared storage

The v2 worker keeps the original configured project root for existing project-specific commands, and adds a separate, explicit storage namespace:

- `shared:/` maps to Termux's `~/storage/shared` link (normally Android shared/internal storage).
- This namespace is available only when Android has granted Termux storage access and the link exists.
- Optional removable/storage locations can be added locally by the user in `~/.termux-bridge-github.json` under `extra_storage_roots`, using named aliases and exact absolute directories. Do not add Termux private directories or locations you do not intend to expose.
- Paths must use an alias, such as `shared:/Download`. Absolute paths, traversal segments, and symlinks are rejected.
- The bridge never gains root access and cannot bypass Android scoped-storage or app-private-data protections. SAF-only document trees are not exposed by this filesystem interface.

### New commands

```text
storage-roots
storage-ls shared:/
storage-ls shared:/Download
storage-stat shared:/Download/example.nsp
storage-read shared:/Download/notes.txt
storage-hash shared:/Download/example.nsp
storage-copy shared:/Download/example.nsp shared:/Witcher3/example.nsp
storage-move shared:/Download/example.nsp shared:/Witcher3/example.nsp
```

Text reads are limited to 512 KiB. Directory listings are limited to 500 entries. Copy/move accepts regular files up to 20 GiB, refuses an existing destination, streams in bounded chunks, and verifies the destination SHA-256 before reporting success. A move removes the source only after successful destination verification. Symlinks are not followed.

### One-time Android permission

Run `termux-setup-storage` in Termux and accept Android's storage permission prompt. This is an interactive Android permission step and cannot safely be granted remotely by a GitHub issue. Restart the bridge after updating its script.

The GitHub issue queue is public: do not use it to read or transfer private/sensitive documents. Use it only for files you are comfortable exposing through public issue comments.

## v2.9 — guarded upload to Mor-hub

The `github-upload` command creates a **new file only** in the fixed destination repository `morotv82-gif/Mor-hub`. It refuses to overwrite an existing path and accepts regular files up to 10 MiB. The source is read from the configured Termux shared-storage namespace; file bytes are sent directly from the phone to GitHub and are never placed in an issue comment.

Example:

```text
github-upload shared:/Download/example.zip uploads/example.zip
```

### Required local credential

Add a separate fine-grained GitHub token to `~/.termux-bridge-github.json` as `morhub_token`. Scope it to **Mor-hub only**, with **Contents: Read and write** and Metadata: Read-only. Keep the token on the phone; never put it in an issue, command, commit, or chat. The existing `token` remains limited to Termux-Bridge Issues and is not reused for file uploads.

The command reports only the destination path, byte count, SHA-256, and GitHub commit SHA. Since Mor-hub is public, every uploaded file becomes publicly accessible. Do not upload private or sensitive files.


## v2.10 — recursive batched upload to Mor-hub

Use `github-upload-tree shared:/local/folder WinlatorMali-bionic-mali-1.2` to upload a directory tree while preserving relative paths. The command uploads at most 15 new files or 100 MiB per run, skips files already present remotely, refuses overwrites, rejects symlinks and special files, and refuses individual files over 10 MiB. It saves progress locally with permissions restricted to the Termux user; rerun the exact command to continue the next batch. File contents go directly from the phone to GitHub and are never posted in public issue comments. The fixed destination remains `morotv82-gif/Mor-hub`.
