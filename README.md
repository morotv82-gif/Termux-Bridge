# Termux Bridge — GitHub queue

This repository is PUBLIC. Task bodies and result comments are visible to everyone. Do not send passwords, tokens, private logs, personal files, or sensitive information.

## How it works
- ChatGPT creates an issue titled [TERMUX] followed by a short task name.
- The Termux worker polls open issues every 12 seconds.
- It accepts issues authored by morotv82-gif only.
- It posts the output as a comment, then closes the issue.

## Current safety scope
The legacy termux_bridge.py worker supports only bounded read-only project commands: pwd, ls, grep, cat, head, tail, wc, stat, sha256sum, du, file. It does not invoke a shell or subprocess.
The separate termux_bridge_v3.py worker adds the purpose-built apk-inspect operation described below. It still does not execute arbitrary shell commands.
Public issue bodies and result comments remain visible to everyone. Never place credentials, private logs, APK bytes, or other private data in issues. This is a prototype, not an OS-level sandbox.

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


## v3 — bounded local APK inspection

The v3 worker is a separate file and does not replace the legacy worker:

- Download termux_bridge_v3.py to ~/storage/downloads/termux_bridge_v3.py.
- Stop the old worker before starting v3; do not run both workers concurrently.
- Keep the existing ~/.termux-bridge-github.json and token unchanged.
- Start with: python ~/storage/downloads/termux_bridge_v3.py
- On first startup, v3 bootstraps its own state file and skips already-open issues, so old queued tasks are not replayed.
- Run bridge-info to verify the active worker version.
- Run apk-inspect shared:/Download/GameHub_7.0.2_f582582720884a86f867fbf3a7ba5f77.apk to copy and inspect the APK.

### APK inspection behavior

- Only accepts regular .apk files under shared:/Download/; child symlinks and path traversal are rejected.
- Copies the APK into the private Termux home directory at ~/GameHub_Analysis/GameHub_7.0.2.apk.
- Refuses to overwrite an existing different copy. If an identical copy exists, it verifies and reuses it.
- Verifies SHA-256 after copying. The source APK is never modified, moved, or deleted.
- Uses Python's standard library to inspect ZIP integrity, manifest package/version/SDK fields (plain XML or Android binary XML), DEX entries, assets, signature entry names, and native .so files.
- Native libraries are hashed in streaming chunks. ELF class, CPU machine, SONAME, NEEDED dependencies, and GNU Build ID are reported when available. ELF parsing is skipped for an individual library larger than 64 MiB.
- The complete report is saved locally as ~/GameHub_Analysis/analysis_report.txt. Only bounded metadata and hashes are posted to the public issue comment; APK bytes are never uploaded.
- Limits: APK <= 200 MiB, <= 5,000 ZIP entries, <= 600 MiB total uncompressed data, <= 250 MiB per ZIP entry, and <= 80 native libraries included in the comment.

### Important limitations

- Android storage permission must already be granted to Termux. If ~/storage/shared is unavailable, run termux-setup-storage locally and accept Android's permission prompt.
- v3 does not install the APK, execute its code, bypass DRM/anti-tamper, decrypt protected content, or extract credentials.
- APK signature entry names are inventoried; this is not a cryptographic signer verification.
- The issue queue is public. The operation posts the APK filename, file size, SHA-256, package metadata, and native library metadata. Use it only for an APK whose metadata you are comfortable making public.
- v3 uses a separate state file: ~/.termux-bridge-github-v3-state.json.


## v3.1 — read-only Wi-Fi and Internet diagnostics

Run:

```text
netdiag
```

The command performs a bounded diagnostic without shell execution or changing device/router settings:

- Reads only fixed kernel network tables for the active default route, Wi-Fi signal (when Android exposes it), and interface RX/TX error/drop counters.
- Times three DNS queries each to the router's default gateway DNS forwarder, Cloudflare DNS, and Google DNS.
- Runs three TCP connection probes each to fixed Cloudflare and Google HTTPS endpoints.
- Downloads at most 512 KiB from Cloudflare's public speed-test endpoint and reports measured throughput.
- Reports status, timings and counters only. It does **not** report local/public IP addresses, gateway address, SSID, BSSID, or MAC address.
- No arbitrary path argument, shell, subprocess, configuration changes, or router changes are supported.

Important interpretation:
- A failed router DNS probe alone does not prove router failure; some routers do not provide DNS forwarding.
- DNS/TCP timing is not ICMP ping and does not establish packet-loss percentage.
- One run is a snapshot. Repeat `netdiag` while the connection is healthy and again during a dropout to compare.
- The report is posted to a public GitHub issue. It contains network performance measurements and interface counters, so review output before using this on any device other than your own.
