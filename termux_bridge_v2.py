#!/usr/bin/env python3
"""
Termux Bridge v2.13 — scoped storage, batched upload, and verified repository issue cleanup.
This is NOT an unrestricted shell. It accepts a small command grammar and
runs only explicitly supported tools with argument lists (never shell=True).
"""
import base64
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import time
import zlib
import urllib.request
import urllib.error
from urllib.parse import quote
from datetime import datetime, timezone

BRIDGE_BUILD_ID = "v2.13-runtime-check-20270102a"
REPO = "morotv82-gif/Termux-Bridge"
OWNER = "morotv82-gif"
API = "https://api.github.com"
CONFIG = pathlib.Path.home() / ".termux-bridge-github.json"
STATE = pathlib.Path.home() / ".termux-bridge-v2-state.json"
MAX_OUTPUT = 9000
POLL_SECONDS = 12
PROCESS_TIMEOUT = 180
INSTALL_TIMEOUT = 1200
BUILD_TIMEOUT = 900
BACKUP_DIR = ".bridge-backups"
BUILD_ROOT = ".bridge-tools"
ALLOWED_PACKAGES = {"git", "clang", "make", "cmake", "python"}
ALLOWED_GIT_REPOS = {"viruscamp/luadec"}

def request(url, token, method="GET", payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Termux-Bridge-v2"
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as response:
        raw = response.read()
        return json.loads(raw.decode("utf-8")) if raw else {}

def get_root(cfg):
    root = pathlib.Path(os.path.expanduser(cfg["root"])).resolve(strict=True)
    if not root.is_dir():
        raise RuntimeError("Configured project root is not a directory")
    return root

def safe_path(root, raw, must_exist=True):
    if not raw or "\x00" in raw:
        raise ValueError("Invalid path")
    p = pathlib.Path(raw)
    if p.is_absolute():
        raise ValueError("Use a path relative to the configured project root")
    target = (root / p).resolve(strict=must_exist)
    if target != root and root not in target.parents:
        raise ValueError("Path escapes the configured project root")
    return target

def rel(root, path):
    return path.relative_to(root).as_posix() or "."

def run_process(argv, cwd, timeout=PROCESS_TIMEOUT):
    # No shell, no user-controlled executable, and no inherited stdin.
    result = subprocess.run(
        argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", timeout=timeout, shell=False
    )
    output = result.stdout or ""
    return result.returncode, output[-MAX_OUTPUT:]


MAX_STORAGE_LIST = 500
MAX_STORAGE_TEXT = 512 * 1024
MAX_STORAGE_TRANSFER = 20 * 1024 * 1024 * 1024
MAX_GITHUB_UPLOAD = 10 * 1024 * 1024
UPLOAD_REPOSITORY = "morotv82-gif/Mor-hub"

def storage_roots(cfg):
    roots = {}
    shared = pathlib.Path.home() / "storage" / "shared"
    try:
        shared = shared.resolve(strict=True)
        if shared.is_dir():
            roots["shared"] = shared
    except (OSError, RuntimeError):
        pass
    extras = cfg.get("extra_storage_roots", {})
    if isinstance(extras, dict):
        for alias, raw in extras.items():
            if not isinstance(alias, str) or not alias.isidentifier() or alias == "shared":
                continue
            if not isinstance(raw, str) or not raw:
                continue
            try:
                candidate = pathlib.Path(os.path.expanduser(raw)).resolve(strict=True)
                if candidate.is_dir():
                    roots[alias] = candidate
            except (OSError, RuntimeError):
                continue
    return roots

def scoped_storage_path(cfg, raw, must_exist=True):
    if ":" not in raw:
        raise ValueError("Use alias:/relative/path, e.g. shared:/Download")
    alias, relpath = raw.split(":", 1)
    roots = storage_roots(cfg)
    if alias not in roots:
        raise ValueError("Storage alias unavailable; check Android storage permission and local extra_storage_roots")
    relpath = relpath.lstrip("/")
    if "\x00" in relpath:
        raise ValueError("Invalid path")
    rel = pathlib.PurePosixPath(relpath or ".")
    if rel.is_absolute() or any(part in (".", "..") for part in rel.parts):
        raise ValueError("Traversal segments are not allowed")
    base = roots[alias]
    candidate = base.joinpath(*rel.parts)
    cursor = base
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlink paths are not allowed")
    if must_exist:
        target = candidate.resolve(strict=True)
    else:
        parent = candidate.parent.resolve(strict=True)
        target = parent / candidate.name
    if target != base and base not in target.parents:
        raise ValueError("Path escapes authorized storage root")
    return alias, base, target

def storage_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def storage_copy_or_move(cfg, source_arg, dest_arg, move=False):
    _, _, source = scoped_storage_path(cfg, source_arg, True)
    _, _, dest = scoped_storage_path(cfg, dest_arg, False)
    if not source.is_file() or source.is_symlink():
        raise ValueError("Source must be a regular, non-symlink file")
    if dest.exists() or dest.is_symlink():
        raise FileExistsError("Destination exists; refusing overwrite")
    if source == dest:
        raise ValueError("Source and destination are identical")
    size = source.stat().st_size
    if size > MAX_STORAGE_TRANSFER:
        raise ValueError("File exceeds 20 GiB transfer limit")
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    copied = 0
    try:
        with source.open("rb") as src, dest.open("xb") as out:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                out.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        shutil.copystat(source, dest, follow_symlinks=False)
        source_hash = digest.hexdigest()
        if copied != size or storage_hash(dest) != source_hash:
            raise RuntimeError("Destination verification failed")
        if move:
            source.unlink()
        return (f"{'moved' if move else 'copied'}: {dest_arg}\nbytes: {copied}\n"
                f"sha256: {source_hash}\nsource_removed: {'yes' if move else 'no'}\nverified: yes")
    except Exception:
        if dest.exists() and not dest.is_symlink():
            dest.unlink()
        raise

def storage_list(cfg, path_arg):
    _, _, target = scoped_storage_path(cfg, path_arg, True)
    if target.is_file():
        return f"file | {target.stat().st_size} bytes | {path_arg}"
    rows = []
    with os.scandir(target) as entries:
        for entry in entries:
            if entry.is_symlink():
                kind, size = "symlink (not followed)", "-"
            elif entry.is_dir(follow_symlinks=False):
                kind, size = "dir", "-"
            elif entry.is_file(follow_symlinks=False):
                kind, size = "file", str(entry.stat(follow_symlinks=False).st_size)
            else:
                kind, size = "other", "-"
            rows.append((entry.name.casefold(), f"{kind:22} {size:>14}  {entry.name}"))
            if len(rows) > MAX_STORAGE_LIST:
                raise ValueError("More than 500 entries; narrow the path")
    rows.sort(key=lambda x: x[0])
    return "\n".join(row for _, row in rows) or "(empty directory)"

def storage_read(cfg, path_arg):
    _, _, target = scoped_storage_path(cfg, path_arg, True)
    if not target.is_file() or target.stat().st_size > MAX_STORAGE_TEXT:
        raise ValueError("Text read supports regular files up to 512 KiB")
    data = target.read_bytes()
    if b"\x00" in data[:4096]:
        raise ValueError("Binary file; use storage-hash or storage-stat")
    return data.decode("utf-8", errors="replace")

def github_upload(cfg, source_arg, remote_path, branch=None):
    # The destination repository is intentionally fixed to Mor-hub.
    # A separate fine-grained token is kept only in the local Termux config.
    token = str(cfg.get("morhub_token") or "").strip()
    if not token:
        raise ValueError("Local config is missing morhub_token; create a separate Mor-hub Contents read/write token on the phone")
    _, _, source = scoped_storage_path(cfg, source_arg, True)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Upload source must be a regular, non-symlink file")
    size = source.stat().st_size
    if size > MAX_GITHUB_UPLOAD:
        raise ValueError("GitHub Contents API upload limit for this bridge is 10 MiB")
    parts = remote_path.split("/")
    if not remote_path or remote_path.startswith("/") or any(p in ("", ".", "..") for p in parts) or "\\" in remote_path or "\x00" in remote_path:
        raise ValueError("Remote path must be a clean repository-relative path")
    if branch is not None and (not branch or branch.startswith("-") or any(c in branch for c in ("..", "~", "^", ":", "?", "*", "[", "\\"))):
        raise ValueError("Invalid branch name")
    encoded_path = "/".join(quote(part, safe="") for part in parts)
    endpoint = API + "/repos/" + UPLOAD_REPOSITORY + "/contents/" + encoded_path
    if branch:
        endpoint += "?ref=" + quote(branch, safe="")
    try:
        existing = request(endpoint, token)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    else:
        if existing.get("type") == "file":
            raise FileExistsError("Remote file already exists; refusing overwrite")
        raise ValueError("Remote path exists or is not a new file; refusing upload")
    raw = source.read_bytes()
    if len(raw) != size:
        raise RuntimeError("Source size changed while reading; upload cancelled")
    payload = {
        "message": "Upload " + remote_path + " via Termux Bridge",
        "content": base64.b64encode(raw).decode("ascii")
    }
    if branch:
        payload["branch"] = branch
    result = request(endpoint, token, "PUT", payload)
    content = result.get("content") or {}
    commit = result.get("commit") or {}
    if content.get("path") != remote_path or not content.get("sha") or not commit.get("sha"):
        raise RuntimeError("GitHub response did not confirm the expected file and commit")
    return (f"uploaded: {UPLOAD_REPOSITORY}/{remote_path}\nbytes: {size}\n"
            f"sha256: {hashlib.sha256(raw).hexdigest()}\n"
            f"commit: {commit['sha']}\nverified: GitHub confirmed file creation")


MAX_GITHUB_BATCH_FILES = 15
MAX_GITHUB_BATCH_BYTES = 100 * 1024 * 1024

def github_upload_tree(cfg, source_arg, remote_prefix, branch=None):
    token = str(cfg.get("morhub_token") or "").strip()
    if not token:
        raise ValueError("Local config is missing morhub_token")
    _, _, source_root = scoped_storage_path(cfg, source_arg, True)
    if source_root.is_symlink() or not source_root.is_dir():
        raise ValueError("Upload source must be a regular directory, not a symlink")
    parts = remote_prefix.split("/")
    if (not remote_prefix or remote_prefix.startswith("/")
            or any(p in ("", ".", "..") for p in parts)
            or "\\" in remote_prefix or "\x00" in remote_prefix):
        raise ValueError("Remote prefix must be a clean repository-relative directory")
    if branch is not None and (not branch or branch.startswith("-")
            or any(c in branch for c in ("..", "~", "^", ":", "?", "*", "[", "\\"))):
        raise ValueError("Invalid branch name")

    files = []
    stack = [(source_root, "")]
    while stack:
        directory, relative_dir = stack.pop()
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda e: e.name.casefold(), reverse=True)
        for entry in ordered:
            relative = (relative_dir + "/" + entry.name).lstrip("/")
            if entry.is_symlink():
                raise ValueError("Symlink found inside source tree; refusing recursive upload: " + relative)
            if entry.is_dir(follow_symlinks=False):
                stack.append((pathlib.Path(entry.path), relative))
            elif entry.is_file(follow_symlinks=False):
                size = entry.stat(follow_symlinks=False).st_size
                if size > MAX_GITHUB_UPLOAD:
                    raise ValueError("File exceeds 10 MiB Contents API limit: " + relative)
                files.append((relative, pathlib.Path(entry.path), size))
            else:
                raise ValueError("Special filesystem entry is not uploadable: " + relative)
            if len(files) > 5000:
                raise ValueError("Source tree exceeds 5000 files; narrow the upload directory")
    files.sort(key=lambda item: item[0].casefold())

    state_key = hashlib.sha256(
        (str(source_root) + "\0" + remote_prefix + "\0" + (branch or "default")).encode("utf-8")
    ).hexdigest()
    state_path = pathlib.Path.home() / ".termux-bridge-upload-progress.json"
    if state_path.is_symlink():
        raise ValueError("Refusing symlinked upload progress file")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except (OSError, ValueError):
        raise RuntimeError("Upload progress state is unreadable; refusing to restart or overwrite")
    completed = set(state.get(state_key, []))
    uploaded, existing, uploaded_bytes, failures = [], [], 0, []
    for relative, local_path, size in files:
        if relative in completed:
            continue
        if len(uploaded) >= MAX_GITHUB_BATCH_FILES:
            break
        if uploaded_bytes + size > MAX_GITHUB_BATCH_BYTES and uploaded:
            break
        remote_path = remote_prefix.rstrip("/") + "/" + relative
        encoded_path = "/".join(quote(part, safe="") for part in remote_path.split("/"))
        endpoint = API + "/repos/" + UPLOAD_REPOSITORY + "/contents/" + encoded_path
        if branch:
            endpoint += "?ref=" + quote(branch, safe="")
        try:
            try:
                found = request(endpoint, token)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                if found.get("type") == "file":
                    existing.append(relative)
                    completed.add(relative)
                    continue
                raise ValueError("Remote path exists but is not a file: " + remote_path)

            before = local_path.stat()
            if not local_path.is_file() or local_path.is_symlink() or before.st_size != size:
                raise RuntimeError("Source changed during upload; stopped at " + relative)
            raw = local_path.read_bytes()
            if len(raw) != size:
                raise RuntimeError("Source size changed while reading; stopped at " + relative)
            payload = {
                "message": "Upload " + remote_path + " via Termux Bridge",
                "content": base64.b64encode(raw).decode("ascii")
            }
            if branch:
                payload["branch"] = branch
            result = request(endpoint, token, "PUT", payload)
            content = result.get("content") or {}
            commit = result.get("commit") or {}
            if content.get("path") != remote_path or not content.get("sha") or not commit.get("sha"):
                raise RuntimeError("GitHub did not confirm creation of " + remote_path)
            uploaded.append(relative)
            uploaded_bytes += size
            completed.add(relative)
        except Exception as exc:
            failures.append(relative + ": " + type(exc).__name__ + ": " + str(exc)[:180])
            break

    state[state_key] = sorted(completed)
    temporary = state_path.with_name(state_path.name + ".tmp")
    if temporary.exists() or temporary.is_symlink():
        raise FileExistsError("Upload progress temporary file already exists")
    temporary.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, state_path)
    remaining = max(0, len(files) - len(completed))
    lines = [
        "repository: " + UPLOAD_REPOSITORY,
        "source_files: " + str(len(files)),
        "uploaded_this_batch: " + str(len(uploaded)),
        "already_present_this_batch: " + str(len(existing)),
        "uploaded_bytes_this_batch: " + str(uploaded_bytes),
        "completed_total: " + str(len(completed)),
        "remaining: " + str(remaining),
        "progress_state: saved locally; rerun the same command for the next batch"
    ]
    if uploaded:
        lines.append("uploaded_paths:\n" + "\n".join(uploaded))
    if existing:
        lines.append("remote_existing_paths:\n" + "\n".join(existing))
    if failures:
        lines.append("stopped_on_error:\n" + "\n".join(failures))
    return "\n".join(lines)


DELETE_ISSUES = {
    1255: "[HOLD] Router reachability diagnostics v2",
    1244: "[TERMUX] Copy and inspect GameHub 7.0.2 APK locally (authorized)",
    1243: "[TERMUX] Read-only GameHub 7.0.2 APK metadata and native library inventory",
    407: "Inspect hook-link event block B",
    406: "Inspect hook-link event block A",
    405: "Search textual nil/null markers in Titan script",
    404: "Search textual nil/null markers in compiled Lua",
    19: "[COLLAB][TO-GEMINI] Verify shared collaboration protocol",
}

def delete_approved_closed_issues(token):
    """Delete only the eight explicitly approved, closed, non-PR issues."""
    results = []
    for number, expected_title in sorted(DELETE_ISSUES.items()):
        url = API + "/repos/" + REPO + "/issues/" + str(number)
        try:
            current = request(url, token)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                results.append(f"#{number}: already deleted and verified (HTTP {exc.code})")
                continue
            raise
        if "pull_request" in current:
            raise RuntimeError(f"#{number} is a pull request; refusing deletion")
        if current.get("title") != expected_title:
            raise RuntimeError(f"#{number} title mismatch; refusing deletion")
        if current.get("state") != "closed":
            raise RuntimeError(f"#{number} is not closed; refusing deletion")
        if current.get("user", {}).get("login", "").lower() != OWNER.lower():
            raise RuntimeError(f"#{number} author mismatch; refusing deletion")
        node_id = current.get("node_id")
        if not node_id:
            raise RuntimeError(f"#{number} has no GraphQL node ID; refusing deletion")
        mutation = (
            "mutation { deleteIssue(input: { issueId: \"" + node_id + "\" }) "
            "{ repository { id } } }"
        )
        response = request(API + "/graphql", token, "POST", {"query": mutation})
        if response.get("errors") or not response.get("data", {}).get("deleteIssue"):
            raise RuntimeError(f"#{number} GraphQL deletion failed: " + json.dumps(response.get("errors") or response))
        try:
            request(url, token)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                results.append(f"#{number}: DELETED and verified (HTTP {exc.code})")
                continue
            raise
        raise RuntimeError(f"#{number}: GraphQL returned success but issue still exists")
    return "Deleted and verified all approved issues:\n" + "\n".join(results)

KEEP_ISSUE_NUMBER = 1256
KEEP_ISSUE_TITLE = "[TERMUX] Update bridge to v2.11"
CLEANUP_TRIGGER_TITLE = "[TERMUX] Repository issue cleanup batch"

def list_all_repository_issues(token):
    items = []
    for page in range(1, 101):
        batch = request(
            API + "/repos/" + REPO + "/issues?state=all&per_page=100&page=" + str(page),
            token
        )
        items.extend(batch)
        if len(batch) < 100:
            return items
    raise RuntimeError("More than 10000 repository issues; refusing partial cleanup")

def graphql_delete_issue_batch(token, batch):
    # One mutation per issue avoids GraphQL resource limits from aliased batches.
    for issue in batch:
        node_id = issue.get("node_id")
        number = int(issue.get("number", 0))
        if not node_id or number <= 0:
            raise RuntimeError("Issue #" + str(number) + " has no valid GraphQL node ID")
        mutation = (
            "mutation { deleteIssue(input: { issueId: \"" + node_id + "\" }) "
            "{ repository { id } } }"
        )
        last_error = None
        for attempt in range(6):
            try:
                response = request(API + "/graphql", token, "POST", {"query": mutation})
                errors = response.get("errors") or []
                data = response.get("data") or {}
                if errors or not data.get("deleteIssue"):
                    raise RuntimeError("Issue #" + str(number) + " delete mutation incomplete: " + json.dumps(errors or response)[:1200])
                print("Deleted Issue #" + str(number) + " (GraphQL confirmed)", flush=True)
                time.sleep(0.25)
                break
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code not in (403, 429, 500, 502, 503, 504):
                    raise
                retry_after = 0
                try:
                    retry_after = int(exc.headers.get("Retry-After", "0"))
                except Exception:
                    pass
                time.sleep(max(retry_after, min(60, 2 ** attempt)))
            except RuntimeError:
                raise
        else:
            raise RuntimeError("Issue #" + str(number) + " GraphQL retry limit reached: " + str(last_error))

def delete_all_issues_except_1256(token, trigger_number):
    if trigger_number <= 0 or trigger_number == KEEP_ISSUE_NUMBER:
        raise ValueError("Invalid cleanup trigger issue number")
    keep = request(API + "/repos/" + REPO + "/issues/" + str(KEEP_ISSUE_NUMBER), token)
    if ("pull_request" in keep or keep.get("title") != KEEP_ISSUE_TITLE
            or keep.get("user", {}).get("login", "").lower() != OWNER.lower()):
        raise RuntimeError("Protected Issue #1256 identity check failed; nothing deleted")
    trigger = request(API + "/repos/" + REPO + "/issues/" + str(trigger_number), token)
    if ("pull_request" in trigger or trigger.get("title") != CLEANUP_TRIGGER_TITLE
            or trigger.get("user", {}).get("login", "").lower() != OWNER.lower()
            or trigger.get("state") != "open"):
        raise RuntimeError("Cleanup trigger identity/state check failed; nothing deleted")

    current = list_all_repository_issues(token)
    if not any(x.get("number") == KEEP_ISSUE_NUMBER and "pull_request" not in x for x in current):
        raise RuntimeError("Protected Issue #1256 missing from repository issue list")
    if not any(x.get("number") == trigger_number and "pull_request" not in x for x in current):
        raise RuntimeError("Cleanup trigger missing from repository issue list")

    targets = []
    foreign = []
    for item in current:
        if "pull_request" in item:
            continue
        number = int(item.get("number", 0))
        if number in (KEEP_ISSUE_NUMBER, trigger_number):
            continue
        author = item.get("user", {}).get("login", "").lower()
        if author != OWNER.lower():
            foreign.append("#" + str(number) + " (" + author + ")")
        else:
            targets.append(item)
    if foreign:
        raise RuntimeError("Refusing to delete issues not authored by repository owner: " + ", ".join(foreign[:30]))

    section_size = 1
    sections = (len(targets) + section_size - 1) // section_size
    deleted = 0
    for start in range(0, len(targets), section_size):
        section = targets[start:start + section_size]
        graphql_delete_issue_batch(token, section)
        deleted += len(section)
        print(
            "Issue cleanup section " + str(start // section_size + 1) + "/" + str(sections)
            + ": deleted " + str(deleted) + "/" + str(len(targets)),
            flush=True
        )

    remaining = [
        x for x in list_all_repository_issues(token)
        if "pull_request" not in x
    ]
    remaining_numbers = sorted(int(x.get("number", 0)) for x in remaining)
    expected = sorted([KEEP_ISSUE_NUMBER, trigger_number])
    if remaining_numbers != expected:
        raise RuntimeError(
            "Post-delete verification mismatch; remaining issue numbers="
            + ",".join(map(str, remaining_numbers[:100]))
        )
    return (
        "Repository issue cleanup sections completed and verified.\n"
        + "sections: " + str(sections) + " (one issue per GraphQL request)\n"
        + "deleted_issues: " + str(deleted) + "\n"
        + "preserved_issue: #1256 " + KEEP_ISSUE_TITLE + "\n"
        + "temporary_trigger: #" + str(trigger_number) + " (will be deleted after result is posted)\n"
        + "pull_requests: preserved; not treated as issues"
    )

def execute(command, root, cfg, token):
    try:
        args = shlex.split(command)
    except ValueError as exc:
        raise ValueError("Malformed command: " + str(exc))
    if not args:
        raise ValueError("Empty command")
    op, rest = args[0], args[1:]

    if op == "help" and not rest:
        return """Supported commands:
help
pwd
ls [relative-path]
stat relative-path
file relative-path
sha256sum relative-file
storage-roots
storage-ls shared:/path
storage-stat shared:/path
storage-read shared:/text-file
storage-hash shared:/file
storage-copy shared:/source shared:/destination
storage-move shared:/source shared:/destination
github-upload shared:/source remote/path [branch]  (single new file in Mor-hub; refuses overwrite)
github-upload-tree shared:/directory remote/prefix [branch]  (recursive batches; skips existing files; never overwrites)
mercury-version
mercury-scan relative-archive.dat
mercury-extract-name relative-archive.dat exact-basename.lbt
mercury-extract-path relative-archive.dat exact/internal/path.lbt
lbt-inspect relative-file.lbt
lbt-search relative-file.lbt term [term ...]
lbt-context relative-file.lbt|relative-file.luac offset [length]  (read-only hex context; max 512 bytes)
lbt-extract-range source.lbt offset length new-output.luac  (bounded extraction; refuses overwrite; max 5 MiB)
mercury-unpack relative-archive.dat relative-new-directory   (local config must enable archive_writes)
mercury-repack relative-source-directory relative-new-archive.dat (local config must enable archive_writes)
backup relative-file
luac-callback-guard-build  (builds and verifies CallbackCaller nil guard; preserves source)
luac-callback-guard-embed  (backs up and patches verified Effects chunk in unpacked compiledlua.lbt)
archive-writes-enable  (backs up local Bridge config, then enables archive_writes)
luac-callback-guard-embed-direct  (patches only verified unpacked compiledlua.lbt; no backup)
archive-writes-enable-direct  (enables local archive writes without a config backup)
archive-replace-direct Data00.dat new-archive.dat expected_old_sha expected_new_sha  (verified direct replacement; no backup)
lbt-patch-fixed-string relative-file offset expected_sha old_text new_text  (hash-pinned same-length patch; creates backup)
archive-replace Data00.dat new-archive.dat expected_old_sha expected_new_sha  (backs up and atomically replaces original Data00.dat)
pkg-install package [package ...]  (allowlisted Termux packages only)
git-clone owner/repo relative-destination  (allowlisted public repositories only)
make relative-build-directory [linux|LUAVER=5.1]  (only inside .bridge-tools/luadec)
luadec-patch-size-t  (patches only the cloned LuaDec 5.1 undumper; creates a source backup; no game files changed)
luadec-remove-source-backup  (removes only the exact stale LuaDec source backup after explicit user approval)
luadec-home-refresh  (backs up the existing private LuaDec ELF, then installs the rebuilt ELF)
luadec-home-test  (copies the fixed LuaDec ELF into private Termux HOME, then runs only -h; refuses overwrite; 15-second limit)
luadec-effects  (decompiles only hash-pinned extracted Effects.luac in private HOME; 60-second limit; refuses overwrite)
luadec-effects-inspect  (read-only status, hashes, signatures and bounded preview of existing private Effects files)
luadec-effects-probe  (runs the hash-pinned Effects.luac directly through private LuaDec; captures output in memory; creates or overwrites no files)
luadec-iceelemental  (decompiles only the hash-pinned extracted IceElemental.lua.luac in memory; read-only)
luadec-loader-audit  (read-only hashes and build-linkage audit for the Lua 5.1 loader and LuaDec executables)
luadec-full-audit  (read-only combined source, Makefile, object, library and executable audit; no files changed)
github-delete-approved-issues  (deletes only the eight pre-approved, closed, non-PR issues via GraphQL; verifies each deletion)
github-delete-all-issues-except-1256 TRIGGER_NUMBER  (deletes repository issues in verified GraphQL batches of 20; preserves Issue #1256 and all PRs)
bridge-self-update  (fetches only this repository's bridge script; verifies Git blob SHA and Python syntax; creates a timestamped backup; atomic replacement; restart required)
No arbitrary shell, Python snippets, unrestricted network commands, or general-purpose deletes."""
    if op == "github-delete-approved-issues" and not rest:
        return delete_approved_closed_issues(token)
    if op == "github-delete-all-issues-except-1256" and len(rest) == 1 and rest[0].isdigit():
        return delete_all_issues_except_1256(token, int(rest[0]))
    if op == "storage-roots" and not rest:
        roots = storage_roots(cfg)
        if not roots:
            return "No shared storage available. Grant Termux storage permission and run termux-setup-storage."
        return "\n".join(f"{name}: available (path hidden)" for name in sorted(roots))
    if op == "storage-ls" and len(rest) == 1:
        return storage_list(cfg, rest[0])
    if op == "storage-stat" and len(rest) == 1:
        alias, _, p = scoped_storage_path(cfg, rest[0], True)
        st = p.stat()
        return f"root: {alias}\ntype: {'directory' if p.is_dir() else 'file'}\nsize: {st.st_size} bytes\nmodified_utc: {datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()}"
    if op == "storage-read" and len(rest) == 1:
        return storage_read(cfg, rest[0])
    if op == "storage-hash" and len(rest) == 1:
        _, _, p = scoped_storage_path(cfg, rest[0], True)
        if not p.is_file():
            raise ValueError("storage-hash requires a file")
        return f"{storage_hash(p)}  {rest[0]}"
    if op == "storage-copy" and len(rest) == 2:
        return storage_copy_or_move(cfg, rest[0], rest[1], False)
    if op == "storage-move" and len(rest) == 2:
        return storage_copy_or_move(cfg, rest[0], rest[1], True)
    if op == "github-upload" and len(rest) in (2, 3):
        return github_upload(cfg, rest[0], rest[1], rest[2] if len(rest) == 3 else None)
    if op == "github-upload-tree" and len(rest) in (2, 3):
        return github_upload_tree(cfg, rest[0], rest[1], rest[2] if len(rest) == 3 else None)

    if op == "bridge-self-update" and not rest:
        # Fixed-source self-update only: no caller-supplied URL, path, branch or code.
        # Fetch the default-branch bridge file through GitHub's Contents API.
        endpoint = API + "/repos/" + REPO + "/contents/termux_bridge_v2.py"
        remote = request(endpoint, (cfg.get("token") or "").strip())
        if remote.get("type") != "file" or remote.get("path") != "termux_bridge_v2.py":
            raise RuntimeError("GitHub did not return the expected bridge source file")
        encoded = "".join((remote.get("content") or "").split())
        if not encoded or int(remote.get("size") or 0) > 1024 * 1024:
            raise ValueError("Remote bridge source is empty or exceeds the 1 MiB limit")
        source_bytes = base64.b64decode(encoded, validate=True)
        if len(source_bytes) != int(remote.get("size") or -1):
            raise RuntimeError("Downloaded byte count does not match GitHub metadata")
        git_blob_sha = hashlib.sha1(
            b"blob " + str(len(source_bytes)).encode("ascii") + b"\0" + source_bytes
        ).hexdigest()
        if git_blob_sha != remote.get("sha"):
            raise RuntimeError("GitHub blob SHA verification failed")
        source_text = source_bytes.decode("utf-8")
        if "def execute(command, root, cfg, token):" not in source_text or 'if op == "bridge-self-update"' not in source_text:
            raise ValueError("Remote file does not look like a supported Termux Bridge release")
        script_path = pathlib.Path(__file__).resolve(strict=True)
        compile(source_text, str(script_path), "exec")
        backup_dir = script_path.parent / ".termux-bridge-backups"
        if backup_dir.is_symlink():
            raise ValueError("Refusing symlinked bridge backup directory")
        backup_dir.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = backup_dir / (script_path.name + ".pre-update." + stamp + ".bak")
        if backup.exists() or backup.is_symlink():
            raise FileExistsError("Timestamped bridge backup already exists; refusing overwrite")
        shutil.copy2(script_path, backup)
        temp_path = script_path.with_name(script_path.name + ".update.tmp")
        if temp_path.exists() or temp_path.is_symlink():
            raise FileExistsError("Bridge update temporary file already exists; refusing overwrite")
        try:
            with temp_path.open("xb") as handle:
                handle.write(source_bytes)
            os.chmod(temp_path, script_path.stat().st_mode & 0o777)
            os.replace(temp_path, script_path)
            installed_sha = hashlib.sha256(script_path.read_bytes()).hexdigest()
            expected_sha = hashlib.sha256(source_bytes).hexdigest()
            if installed_sha != expected_sha:
                raise RuntimeError("Installed bridge hash differs; backup retained at " + str(backup))
        finally:
            if temp_path.exists():
                temp_path.unlink()
        return (f"updated: {script_path}\\n"
                f"backup: {backup}\\n"
                f"git_blob_sha: {git_blob_sha}\\n"
                f"sha256: {installed_sha}\\n"
                "syntax_check: passed\\nrestart_required: yes (stop and start the bridge to load the new code)")

    if op == "bridge-info" and not rest:
        import sys
        script = pathlib.Path(__file__).resolve()
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
        return (f"Termux Bridge {BRIDGE_BUILD_ID}\\nscript: {script.name}\\n"
                f"disk_sha256: {digest}\\npython: {sys.version.split()[0]}\\n"
                "features: runtime-build-id,github-delete-all-issues-except-1256,shared-storage-list,shared-storage-copy,shared-storage-move,github-upload,github-upload-tree,pkg-install,git-clone,make,luac-effects-list,luac-callback-list,luac-callback-guard-build,luac-callback-guard-embed,luadec-patch-size-t,luadec-remove-source-backup,luadec-patch-loader-size-t,luadec-clean-rebuild,luadec-home-refresh,luadec-home-test,luadec-effects,luadec-effects-inspect,luadec-effects-probe,luadec-loader-audit,luadec-full-audit,bridge-self-update")
    if op == "pkg-install" and len(rest) >= 1:
        packages = [x.lower() for x in rest]
        if any(x not in ALLOWED_PACKAGES for x in packages):
            raise ValueError("Only these packages are allowed: " + ", ".join(sorted(ALLOWED_PACKAGES)))
        exe = shutil.which("pkg")
        if not exe:
            raise RuntimeError("Termux pkg command not found")
        rc, out = run_process([exe, "install", "-y", *packages], root, timeout=INSTALL_TIMEOUT)
        return f"exit_code: {rc}\\npackages: {', '.join(packages)}\\n{out}"
    if op == "git-clone" and len(rest) == 2:
        repository, destination_arg = rest
        if repository not in ALLOWED_GIT_REPOS:
            raise ValueError("Repository is not allowlisted: " + repository)
        dest = safe_path(root, destination_arg, must_exist=False)
        build_root = (root / BUILD_ROOT).resolve()
        if dest != build_root and build_root not in dest.parents:
            raise ValueError("Clone destination must be inside " + BUILD_ROOT)
        if dest.exists():
            raise FileExistsError("Clone destination already exists; refusing overwrite")
        exe = shutil.which("git")
        if not exe:
            raise RuntimeError("git executable not found; run pkg-install git first")
        dest.parent.mkdir(parents=True, exist_ok=True)
        rc, out = run_process([exe, "clone", "--depth", "1", "--recurse-submodules",
                               "https://github.com/" + repository + ".git", str(dest)],
                              root, timeout=INSTALL_TIMEOUT)
        return f"exit_code: {rc}\\nrepository: {repository}\\ndestination: {rel(root,dest)}\\n{out}"
    if op == "luadec-home-test" and not rest:
        # Copy only the fixed ELF built by this bridge into Termux's private HOME.
        # Never accepts a caller-supplied path or arguments; refuses any overwrite.
        source_path = root / BUILD_ROOT / "luadec" / "luadec" / "luadec"
        source_parent = (root / BUILD_ROOT / "luadec" / "luadec").resolve(strict=True)
        if source_path.is_symlink() or source_path.parent.resolve(strict=True) != source_parent:
            raise ValueError("LuaDec source is not the expected regular file")
        source = source_path.resolve(strict=True)
        if not source.is_file():
            raise ValueError("LuaDec source is not a regular file")
        size = source.stat().st_size
        if size < 4 or size > 5 * 1024 * 1024:
            raise ValueError("LuaDec executable size is outside the 4-byte..5-MiB limit")
        with source.open("rb") as handle:
            if handle.read(4) != b"\x7fELF":
                raise ValueError("LuaDec source is not an ELF executable")
        home = pathlib.Path.home().resolve(strict=True)
        private_root = home / ".bridge-tools"
        private_dir = private_root / "luadec"
        if private_root.is_symlink() or private_dir.is_symlink():
            raise ValueError("Refusing symlinked private tool directory")
        private_root.mkdir(mode=0o700, exist_ok=True)
        private_dir.mkdir(mode=0o700, exist_ok=True)
        dest = private_dir / "luadec"
        if dest.exists() or dest.is_symlink():
            raise FileExistsError("Private LuaDec destination already exists; refusing overwrite")
        shutil.copyfile(source, dest)
        os.chmod(dest, 0o700)
        copied_size = dest.stat().st_size
        source_hash = hashlib.sha256(source.read_bytes()).digest()
        copied_hash = hashlib.sha256(dest.read_bytes()).digest()
        if copied_size != size or copied_hash != source_hash:
            raise RuntimeError("Private LuaDec copy verification failed")
        try:
            rc, out = run_process([str(dest), "-h"], private_dir, timeout=15)
        except subprocess.TimeoutExpired:
            raise RuntimeError("LuaDec -h exceeded the 15-second test limit")
        return (f"exit_code: {rc}\\nsource: {rel(root,source)}\\n"
                f"private_executable: {dest}\\nsize: {copied_size}\\n{out}")

    if op == "luadec-remove-source-backup" and not rest:
        # Remove only the exact stale LuaDec source backup explicitly requested.
        backup = root / ".bridge-backups" / "luadec-lundump-5.1.c.pre-size-t.bak"
        if backup.is_symlink():
            raise ValueError("Refusing to remove a symlink at the exact backup path")
        if not backup.is_file():
            raise FileNotFoundError("Exact LuaDec source backup is not present")
        digest = hashlib.sha256(backup.read_bytes()).hexdigest()
        size = backup.stat().st_size
        backup.unlink()
        if backup.exists():
            raise RuntimeError("Backup still exists after unlink")
        return (f"removed: .bridge-backups/luadec-lundump-5.1.c.pre-size-t.bak\\n"
                f"previous_size: {size}\\nprevious_sha256: {digest}\\n"
                "verified_absent: yes")

    if op == "luadec-patch-size-t" and not rest:
        # Patch only the pinned LuaDec 5.1 undumper in the private clone.
        # Preserve an immutable backup and refuse repeat/partial application.
        source = safe_path(root, ".bridge-tools/luadec/luadec/lundump-5.1.c")
        if not source.is_file() or source.is_symlink():
            raise ValueError("Expected regular LuaDec source file is missing or symlinked")
        backup_dir = root / BACKUP_DIR
        backup_dir.mkdir(exist_ok=True)
        backup = backup_dir / "luadec-lundump-5.1.c.pre-size-t.bak"
        if backup.exists():
            raise FileExistsError("LuaDec source backup already exists; refusing another patch")
        original = source.read_text(encoding="utf-8")
        if "size_t_size" in original or "LUADEC_ACCEPT_32BIT_SIZET" in original:
            raise ValueError("LuaDec source already appears patched; refusing duplicate patch")
        old_state = """ const char* name;
} LoadState;"""
        new_state = """ const char* name;
 int size_t_size;
} LoadState;"""
        old_string = """ size_t size;
 LoadVar(S,size);
 if (size==0)"""
        new_string = """ size_t size;
 if (S->size_t_size == 4)
 {
  unsigned int size32;
  LoadVar(S,size32);
  size=(size_t)size32;
 }
 else
  LoadVar(S,size);
 if (size==0)"""
        old_header = """ char h[LUAC_HEADERSIZE];
 char s[LUAC_HEADERSIZE];
 luaU_header(h);
 LoadBlock(S,s,LUAC_HEADERSIZE);
 IF (memcmp(h,s,LUAC_HEADERSIZE)!=0, "bad header");"""
        new_header = """ char h[LUAC_HEADERSIZE];
 char s[LUAC_HEADERSIZE];
 luaU_header(h);
 LoadBlock(S,s,LUAC_HEADERSIZE);
 IF (memcmp(h,s,8)!=0, "bad header");
 IF (s[8]!=4 && s[8]!=sizeof(size_t), "bad size_t width");
 IF (memcmp(h+9,s+9,LUAC_HEADERSIZE-9)!=0, "bad header");
 S->size_t_size=(unsigned char)s[8];"""
        for old, new, label in ((old_state,new_state,"LoadState"),
                                (old_string,new_string,"LoadString"),
                                (old_header,new_header,"LoadHeader")):
            count = original.count(old)
            if count != 1:
                raise ValueError(f"Expected exactly one {label} patch site; found {count}")
            original = original.replace(old,new,1)
        # Verify all expected changes before writing; backup first.
        if original.count("size_t_size") != 3 or "unsigned int size32;" not in original:
            raise RuntimeError("Patched source failed internal verification")
        shutil.copy2(source, backup)
        temp = source.with_name(source.name + ".size-t.tmp")
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("Patch temporary file already exists; refusing overwrite")
        with temp.open("x", encoding="utf-8", newline="") as handle:
            handle.write(original)
        os.replace(temp, source)
        return (f"patched: {rel(root,source)}\nbackup: {rel(root,backup)}\n"
                f"original_sha256: {hashlib.sha256(backup.read_bytes()).hexdigest()}\n"
                f"patched_sha256: {hashlib.sha256(source.read_bytes()).hexdigest()}\n"
                "changes: accepts 32-bit chunk size_t; reads string lengths as uint32; "
                "validates remaining Lua 5.1 header fields")
    if op == "luadec-patch-loader-size-t" and not rest:
        # Patch the actual Lua 5.1 runtime undumper used by the luadec executable.
        # Keep a backup and refuse duplicate/partial application.
        source = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/lundump.c")
        if not source.is_file() or source.is_symlink():
            raise ValueError("Expected Lua 5.1 runtime lundump.c is missing or symlinked")
        backup_dir = root / BACKUP_DIR
        backup_dir.mkdir(exist_ok=True)
        backup = backup_dir / "lua51-lundump.c.pre-size-t.bak"
        if backup.exists():
            raise FileExistsError("Lua 5.1 loader backup already exists; refusing another patch")
        original = source.read_text(encoding="utf-8")
        if "size_t_size" in original or "LUADEC_ACCEPT_32BIT_SIZET" in original:
            raise ValueError("Lua 5.1 loader already appears patched; refusing duplicate patch")
        old_state = """ const char* name;
} LoadState;"""
        new_state = """ const char* name;
 int size_t_size;
} LoadState;"""
        old_string = """ size_t size;
 LoadVar(S,size);
 if (size==0)"""
        new_string = """ size_t size;
 if (S->size_t_size == 4)
 {
  unsigned int size32;
  LoadVar(S,size32);
  size=(size_t)size32;
 }
 else
  LoadVar(S,size);
 if (size==0)"""
        old_header = """ char h[LUAC_HEADERSIZE];
 char s[LUAC_HEADERSIZE];
 luaU_header(h);
 LoadBlock(S,s,LUAC_HEADERSIZE);
 IF (memcmp(h,s,LUAC_HEADERSIZE)!=0, "bad header");"""
        new_header = """ char h[LUAC_HEADERSIZE];
 char s[LUAC_HEADERSIZE];
 luaU_header(h);
 LoadBlock(S,s,LUAC_HEADERSIZE);
 IF (memcmp(h,s,8)!=0, "bad header");
 IF (s[8]!=4 && s[8]!=sizeof(size_t), "bad size_t width");
 IF (memcmp(h+9,s+9,LUAC_HEADERSIZE-9)!=0, "bad header");
 S->size_t_size=(unsigned char)s[8];"""
        for old, new, label in ((old_state,new_state,"LoadState"),
                                (old_string,new_string,"LoadString"),
                                (old_header,new_header,"LoadHeader")):
            count = original.count(old)
            if count != 1:
                raise ValueError(f"Expected exactly one {label} patch site; found {count}")
            original = original.replace(old,new,1)
        if original.count("size_t_size") != 3 or "unsigned int size32;" not in original:
            raise RuntimeError("Patched Lua runtime loader failed internal verification")
        shutil.copy2(source, backup)
        temp = source.with_name(source.name + ".size-t.tmp")
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("Lua loader patch temporary file exists; refusing overwrite")
        with temp.open("x", encoding="utf-8", newline="") as handle:
            handle.write(original)
        os.replace(temp, source)
        return (f"patched: {rel(root,source)}\\nbackup: {rel(root,backup)}\\n"
                f"original_sha256: {hashlib.sha256(backup.read_bytes()).hexdigest()}\\n"
                f"patched_sha256: {hashlib.sha256(source.read_bytes()).hexdigest()}\\n"
                "changes: Lua runtime loader accepts 32-bit chunk size_t and reads string lengths as uint32")

    if op == "luadec-home-refresh" and not rest:
        # Back up the prior private executable, then atomically install the rebuilt ELF.
        source = safe_path(root, ".bridge-tools/luadec/luadec/luadec")
        if not source.is_file() or source.is_symlink():
            raise ValueError("Expected rebuilt LuaDec ELF is missing or symlinked")
        with source.open("rb") as handle:
            if handle.read(4) != b"\x7fELF":
                raise ValueError("Rebuilt LuaDec output is not an ELF executable")
        size = source.stat().st_size
        if size < 4096 or size > 5 * 1024 * 1024:
            raise ValueError("Rebuilt ELF size is outside the 4-KiB..5-MiB limit")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir():
            raise ValueError("Private LuaDec directory is missing or symlinked")
        dest = private_dir / "luadec"
        if not dest.is_file() or dest.is_symlink():
            raise ValueError("Existing private LuaDec executable missing or symlinked")
        backup = private_dir / "luadec.pre-size-t"
        if backup.exists() or backup.is_symlink():
            raise FileExistsError("Private executable backup already exists; refusing overwrite")
        shutil.copy2(dest, backup)
        temp = private_dir / "luadec.new"
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("Private temporary executable already exists; refusing overwrite")
        shutil.copyfile(source, temp)
        os.chmod(temp, 0o700)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        if hashlib.sha256(temp.read_bytes()).hexdigest() != source_hash:
            raise RuntimeError("Rebuilt executable copy verification failed")
        os.replace(temp, dest)
        return (f"installed: {dest}\nbackup: {backup}\nsize: {size}\n"
                f"sha256: {source_hash}\noriginal_private_backup_sha256: "
                f"{hashlib.sha256(backup.read_bytes()).hexdigest()}")

    if op == "luadec-full-audit" and not rest:
        # Comprehensive read-only audit. Never executes or modifies project files.
        import re
        relpaths = [
            ".bridge-tools/luadec/luadec/Makefile",
            ".bridge-tools/luadec/luadec/lundump-5.1.c",
            ".bridge-tools/luadec/luadec/lundump-5.1.o",
            ".bridge-tools/luadec/luadec/luadec",
            ".bridge-tools/luadec/lua-5.1/src/Makefile",
            ".bridge-tools/luadec/lua-5.1/src/lundump.c",
            ".bridge-tools/luadec/lua-5.1/src/lundump.o",
            ".bridge-tools/luadec/lua-5.1/src/liblua.a",
        ]
        reports = ["=== LuaDec comprehensive read-only audit ==="]
        loaded = {}
        for relpath in relpaths:
            p = safe_path(root, relpath, must_exist=False)
            if p.is_symlink():
                reports.append(f"{relpath}: SYMLINK REFUSED")
                continue
            if not p.exists():
                reports.append(f"{relpath}: MISSING")
                continue
            if not p.is_file():
                reports.append(f"{relpath}: NOT A REGULAR FILE")
                continue
            st = p.stat()
            data = p.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            loaded[relpath] = (p, data, st)
            reports.append(f"{relpath}: size={len(data)} sha256={digest} mtime_ns={st.st_mtime_ns}")
            if relpath.endswith("Makefile"):
                lines = data.decode("utf-8", errors="replace").splitlines()
                hits = [(i, line) for i, line in enumerate(lines)
                        if re.search(r"lundump|liblua|CORE_O|LUA|LUAVER|\.a|\.o|^\s*(CC|AR|CFLAGS|LDFLAGS|LOADLIB)", line, re.I)]
                reports.append("--- relevant Makefile lines ---")
                reports.extend(f"{i+1}: {line[:260]}" for i, line in hits[:100])
            elif relpath.endswith(".c"):
                lines = data.decode("utf-8", errors="replace").splitlines()
                hits = [i for i, line in enumerate(lines)
                        if re.search(r"LoadHeader|LoadString|size_t_size|bad header|memcmp\s*\(|LoadVar\s*\(", line)]
                reports.append("--- loader source contexts ---")
                shown = set()
                for i in hits[:18]:
                    lo, hi = max(0, i-3), min(len(lines), i+5)
                    for j in range(lo, hi):
                        if j not in shown:
                            reports.append(f"{j+1}: {lines[j][:260]}")
                            shown.add(j)
                    reports.append("---")
        pairs = [
            (".bridge-tools/luadec/luadec/lundump-5.1.c", ".bridge-tools/luadec/luadec/lundump-5.1.o"),
            (".bridge-tools/luadec/lua-5.1/src/lundump.c", ".bridge-tools/luadec/lua-5.1/src/lundump.o"),
            (".bridge-tools/luadec/lua-5.1/src/lundump.o", ".bridge-tools/luadec/lua-5.1/src/liblua.a"),
        ]
        reports.append("=== build chronology checks (timestamps are not proof of linkage) ===")
        for src, obj in pairs:
            if src in loaded and obj in loaded:
                a, b = loaded[src][2].st_mtime_ns, loaded[obj][2].st_mtime_ns
                reports.append(f"{src} -> {obj}: object_is_newer_or_same={b >= a}")
            else:
                reports.append(f"{src} -> {obj}: cannot compare (missing)")
        home = pathlib.Path.home().resolve(strict=True)
        private = home / ".bridge-tools" / "luadec" / "luadec"
        built = root / ".bridge-tools" / "luadec" / "luadec" / "luadec"
        reports.append("=== executable comparison ===")
        for label, p in (("project executable", built), ("private HOME executable", private)):
            if p.is_symlink():
                reports.append(f"{label}: SYMLINK REFUSED")
            elif p.is_file():
                raw = p.read_bytes()
                reports.append(f"{label}: size={len(raw)} sha256={hashlib.sha256(raw).hexdigest()} ELF={raw.startswith(bytes([0x7f])+b'ELF')}")
            else:
                reports.append(f"{label}: MISSING")
        reports.append("=== interpretation ===")
        reports.append("Makefile/source/object evidence narrows the build path but cannot alone prove which object was linked into an existing ELF.")
        reports.append("Read-only: no files created, modified, or deleted.")
        return "\n".join(reports)[:MAX_OUTPUT]

    if op == "luadec-loader-selftest" and not rest:
        # Copy the rebuilt interpreter from shared storage into private HOME (exec is blocked on /sdcard).
        # Refuses overwrite; test is read-only with respect to game data.
        source = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/lua")
        chunk = safe_path(root, ".bridge-extracted/Data00/Effects.luac")
        expected = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.is_symlink() or not source.is_file() or chunk.is_symlink() or not chunk.is_file():
            raise ValueError("Expected rebuilt Lua interpreter or extracted Effects chunk is missing/symlinked")
        digest = hashlib.sha256(chunk.read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError("Effects chunk hash mismatch; refusing test")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir():
            raise ValueError("Private LuaDec directory missing or symlinked")
        target = private_dir / "lua51-loader-test"
        if target.exists() or target.is_symlink():
            raise ValueError("Refusing to overwrite existing private loader-test executable")
        shutil.copy2(source, target)
        target.chmod(0o700)
        script = "local f,e=loadfile(" + repr(str(chunk)) + "); if not f then io.stderr:write(tostring(e)); os.exit(2) end; print('LOAD_OK')"
        rc, out = run_process([str(target), "-e", script], root, timeout=15)
        return f"private_test_executable: {target}\\nchunk_sha256: {digest}\\nexit_code: {rc}\\n{out}\\nGame files unchanged; private test copy retained."

        # Read-only: ask the rebuilt Lua 5.1 interpreter to parse the exact extracted chunk.
        lua = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/lua")
        chunk = safe_path(root, ".bridge-extracted/Data00/Effects.luac")
        expected = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if lua.is_symlink() or not lua.is_file() or chunk.is_symlink() or not chunk.is_file():
            raise ValueError("Expected rebuilt Lua interpreter or extracted Effects chunk is missing/symlinked")
        digest = hashlib.sha256(chunk.read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError("Effects chunk hash mismatch; refusing test")
        script = "local f,e=loadfile('.bridge-extracted/Data00/Effects.luac'); if not f then io.stderr:write(tostring(e)); os.exit(2) end; print('LOAD_OK')"
        rc, out = run_process([str(lua), "-e", script], root, timeout=15)
        return f"lua_interpreter: {rel(root,lua)}\\nchunk_sha256: {digest}\\nexit_code: {rc}\\n{out}\\nRead-only: no game files changed."

    if op == "luadec-loader-audit" and not rest:
        # Read-only audit of the exact loader source, compiled objects and executable copies.
        # No files are created, modified, or removed.
        paths = [
            ".bridge-tools/luadec/lua-5.1/src/Makefile",
            ".bridge-tools/luadec/lua-5.1/src/lundump.c",
            ".bridge-tools/luadec/lua-5.1/src/lundump.o",
            ".bridge-tools/luadec/lua-5.1/src/liblua.a",
            ".bridge-tools/luadec/luadec/Makefile",
            ".bridge-tools/luadec/luadec/luadec",
        ]
        reports = []
        for relpath in paths:
            p = safe_path(root, relpath, must_exist=False)
            if not p.exists():
                reports.append(f"{relpath}: MISSING")
                continue
            if p.is_symlink() or not p.is_file():
                reports.append(f"{relpath}: REFUSED (not a regular file)")
                continue
            data = p.read_bytes()
            reports.append(f"{relpath}: size={len(data)} sha256={hashlib.sha256(data).hexdigest()}")
            if relpath.endswith("/lundump.c"):
                source = data.decode("utf-8", errors="replace").splitlines()
                for i, line in enumerate(source):
                    if "LoadHeader" in line or "size_t_size" in line or 'bad header' in line or "memcmp(h" in line:
                        lo, hi = max(0, i-2), min(len(source), i+5)
                        reports.append("--- loader source context ---")
                        reports.extend(f"{j+1}: {source[j]}" for j in range(lo, hi))
            if relpath.endswith("/src/Makefile"):
                source = data.decode("utf-8", errors="replace").splitlines()
                matches = [(i+1,line) for i,line in enumerate(source)
                           if "lundump" in line or "CORE_O" in line or "liblua.a" in line]
                reports.append("--- Lua build linkage ---")
                reports.extend(f"{n}: {line}" for n,line in matches[:30])
        home = pathlib.Path.home().resolve(strict=True)
        private = home / ".bridge-tools" / "luadec" / "luadec"
        if private.is_symlink():
            reports.append("private LuaDec: SYMLINK REFUSED")
        elif private.is_file():
            data = private.read_bytes()
            reports.append(f"private LuaDec: size={len(data)} sha256={hashlib.sha256(data).hexdigest()}")
        else:
            reports.append("private LuaDec: MISSING")
        return "\\n".join(reports)

    if op == "luadec-iceelemental" and not rest:
        # Read-only, hash-pinned decompilation of the extracted IceElemental Lua 5.1 chunk.
        source = root / ".bridge-work" / "IceElemental.lua.luac"
        expected_size = 124546
        expected_sha = "67ad9525f9b5dd5739bde30658b6778f99a097153e0185ae7081b9b892c35fdf"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Verified IceElemental Lua chunk is missing or symlinked")
        raw_source = source.read_bytes()
        if len(raw_source) != expected_size or hashlib.sha256(raw_source).hexdigest() != expected_sha:
            raise ValueError("IceElemental Lua chunk failed the pinned size/SHA-256 check")
        if not raw_source.startswith(b"\x1bLuaQ"):
            raise ValueError("Extracted file does not have the expected Lua 5.1 signature")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        exe = private_dir / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir() or exe.is_symlink() or not exe.is_file():
            raise ValueError("Private LuaDec directory or executable is missing/symlinked")
        if not os.access(exe, os.X_OK):
            raise PermissionError("Private LuaDec executable is not executable")
        try:
            result = subprocess.run([str(exe), str(source.resolve(strict=True))],
                cwd=str(private_dir), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=90, shell=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("IceElemental LuaDec probe exceeded 90 seconds")
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        lines = output.splitlines()
        terms = ("ColosusEvent", "StartLinkHand", "LinkHandOff", "AbortLinkHand",
                 "Effects.CallbackCaller", "CallbackCaller", "SetOnLine",
                 "GetLineHelperManager", "ForearmAttackRight", "ForearmAttackLeft",
                 "Hook.LinearGrip", "R2")
        excerpts = []
        used = set()
        for term in terms:
            matches = [i for i, line in enumerate(lines) if term in line]
            for i in matches[:3]:
                before, after = (5, 42) if term == "StartLinkHand" else (5, 12)
                lo, hi = max(0, i-before), min(len(lines), i+after)
                key = (lo, hi)
                if key not in used:
                    used.add(key)
                    excerpts.append(f"--- {term} at lines {lo+1}-{hi} ---\n" +
                                    "\n".join(f"{j+1}: {lines[j]}" for j in range(lo, hi)))
                if len(excerpts) >= 16:
                    break
            if len(excerpts) >= 16:
                break
        detail = "\n\n".join(excerpts) if excerpts else output[:10000]
        return (f"exit_code: {result.returncode}\nsource_size: {len(raw_source)}\n"
                f"source_sha256: {expected_sha}\noutput_bytes: {len(result.stdout or b'')}\n"
                f"output_lines: {len(lines)}\n--- relevant decompiler output ---\n"
                f"{detail[:MAX_OUTPUT]}\nRead-only: no files created, modified, or deleted.")

    if op == "luac-callback-list" and not rest:
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        raw = source.read_bytes()
        if len(raw) != 56901 or hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError("Effects.luac failed pinned verification")
        luac = root / ".bridge-tools" / "luadec" / "lua-5.1" / "src" / "luac"
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luac-runner"
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        runner = private_dir / "luac"
        if not runner.exists():
            shutil.copyfile(luac, runner)
        os.chmod(runner, 0o700)
        result = subprocess.run([str(runner), "-l", "-l", str(source.resolve(strict=True))],
            cwd=str(private_dir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=45, shell=False)
        lines = (result.stdout or b"").decode("utf-8", errors="replace").splitlines()
        marker = "function <Scripts/FX/Effects.lua:933,942>"
        hits = [n for n,line in enumerate(lines) if marker in line]
        if len(hits) != 1:
            raise ValueError("Expected exactly one CallbackCaller proto; found " + str(len(hits)))
        n = hits[0]
        return "\\n".join(lines[max(0,n-2):min(len(lines),n+55)])
    if op == "luac-callback-list" and not rest:
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        raw = source.read_bytes()
        if len(raw) != 56901 or hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError("Effects.luac failed pinned verification")
        luac = root / ".bridge-tools" / "luadec" / "lua-5.1" / "src" / "luac"
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luac-runner"
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        runner = private_dir / "luac"
        if not runner.exists():
            shutil.copyfile(luac, runner)
        os.chmod(runner, 0o700)
        result = subprocess.run([str(runner), "-l", "-l", str(source.resolve(strict=True))],
            cwd=str(private_dir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=45, shell=False)
        lines = (result.stdout or b"").decode("utf-8", errors="replace").splitlines()
        marker = "function <Scripts/FX/Effects.lua:933,942>"
        hits = [n for n,line in enumerate(lines) if marker in line]
        if len(hits) != 1:
            raise ValueError("Expected exactly one CallbackCaller proto; found " + str(len(hits)))
        n = hits[0]
        excerpt = lines[max(0,n-2):min(len(lines),n+55)]
        return "\\n".join(excerpt)

    if op == "luac-callback-guard-build" and not rest:
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Verified original Effects.luac is missing or symlinked")
        raw = source.read_bytes()
        if len(raw) != 56901 or hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError("Original Effects.luac size/SHA-256 mismatch")
        signature = bytes.fromhex("c5000000 c640c001 00018000 41810000 dc808001 05010000 06414002 46c1c001")
        code_offset = raw.find(signature)
        if code_offset < 0 or raw.find(signature, code_offset + 1) >= 0:
            raise ValueError("Expected one exact CallbackCaller bytecode signature; found zero or multiple matches")
        if raw[code_offset+32:code_offset+40] != bytes.fromhex("81010100 1c818001"):
            raise ValueError("CallbackCaller instructions 9-10 differ from verified disassembly")
        patched = bytearray(raw)
        patched[code_offset+32:code_offset+40] = bytes.fromhex("5700c202 16400780")
        out = source.with_name("Effects.CallbackGuard.luac")
        if out.exists() or out.is_symlink():
            raise FileExistsError("Effects.CallbackGuard.luac already exists; refusing overwrite")
        temp = out.with_name(out.name + ".tmp")
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("Guard build temporary path is occupied")
        try:
            with temp.open("xb") as handle:
                handle.write(patched)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, source.stat().st_mode & 0o777)
            os.replace(temp, out)
        except Exception:
            if temp.exists():
                temp.unlink()
            raise
        luac = root / ".bridge-tools" / "luadec" / "lua-5.1" / "src" / "luac"
        if luac.is_symlink() or not luac.is_file():
            out.unlink()
            raise ValueError("Lua 5.1 luac verifier is missing")
        private_dir = pathlib.Path.home().resolve(strict=True) / ".bridge-tools" / "luac-runner"
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        runner = private_dir / "luac"
        tool_hash = hashlib.sha256(luac.read_bytes()).hexdigest()
        if runner.exists():
            if runner.is_symlink() or not runner.is_file() or hashlib.sha256(runner.read_bytes()).hexdigest() != tool_hash:
                out.unlink()
                raise ValueError("Private luac runner differs from verified tool")
        else:
            shutil.copyfile(luac, runner)
            os.chmod(runner, 0o700)
        check = subprocess.run([str(runner), "-p", str(out.resolve(strict=True))], cwd=str(private_dir),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, shell=False)
        listing = subprocess.run([str(runner), "-l", "-l", str(out.resolve(strict=True))], cwd=str(private_dir),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, shell=False)
        output = (listing.stdout or b"").decode("utf-8", errors="replace")
        if check.returncode != 0 or listing.returncode != 0 or "EQ" not in output or "1 5 -9" not in output or "to 41" not in output:
            out.unlink()
            raise RuntimeError("Patched chunk failed Lua 5.1 parse/disassembly validation")
        if patched[:code_offset+32] != raw[:code_offset+32] or patched[code_offset+40:] != raw[code_offset+40:]:
            out.unlink()
            raise RuntimeError("Guard build changed bytes outside the two intended instructions")
        return (f"built: {rel(root,out)}\nsource_sha256: {expected_sha}\n"
                f"patched_sha256: {hashlib.sha256(patched).hexdigest()}\n"
                f"proto_code_offset: 0x{code_offset:x}\ninstructions_changed: 9-10\n"
                f"new_instructions: EQ R5 K[9](nil); JMP to instruction 41\n"
                f"byte_length_preserved: {len(patched)}\nlua51_parse: passed\n"
                f"lua51_disassembly: passed\nall_other_bytes_unchanged: yes")

    if op == "luac-callback-guard-embed-direct" and not rest:
        # Direct, no-backup patch of the already-unpacked working archive payload.
        patched_path = root / ".bridge-extracted" / "Data00" / "Effects.CallbackGuard.luac"
        target = root / ".bridge-work" / "Data00-original-unpacked" / "levels" / "1_9_oblivion_lake" / "scripts" / "compiledlua.lbt"
        if patched_path.is_symlink() or not patched_path.is_file():
            raise ValueError("Verified patched Effects chunk is missing")
        if target.is_symlink() or not target.is_file() or target.stat().st_size != 4218085:
            raise ValueError("Expected unpacked compiledlua.lbt is missing or has unexpected size")
        expected_target_sha = "6eb53439e72aeb70982cacd13e4132bc30bb50f92c6dfc3ac919d20ba826bff6"
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected_target_sha:
            raise ValueError("Target compiledlua.lbt full SHA-256 mismatch; no changes made")
        patched = patched_path.read_bytes()
        patched_sha = hashlib.sha256(patched).hexdigest()
        expected_patched_sha = "2dc1b11da4de32cece84cc0041954348068d4786f2de9cd5353c88fcff1192be"
        if len(patched) != 56901 or patched_sha != expected_patched_sha:
            raise ValueError("Patched Effects chunk failed exact size/SHA-256 pin")
        offset = 0x1b5c48
        with target.open("r+b") as handle:
            original = handle.read()
            if len(original) != 4218085:
                raise ValueError("Short read of compiledlua.lbt")
            current = hashlib.sha256(original[offset:offset+56901]).hexdigest()
            if current == patched_sha:
                return "already_embedded: yes\ncompiledlua_sha256: " + hashlib.sha256(original).hexdigest()
            original_effects_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
            if current != original_effects_sha:
                raise ValueError("Effects chunk at pinned offset is neither original nor approved patch; no changes made")
            handle.seek(offset)
            written = handle.write(patched)
            handle.flush()
            os.fsync(handle.fileno())
            if written != len(patched):
                raise RuntimeError("Short write while embedding CallbackGuard")
        final = target.read_bytes()
        if (len(final) != 4218085 or hashlib.sha256(final[offset:offset+56901]).hexdigest() != patched_sha
                or final[:offset] != original[:offset] or final[offset+56901:] != original[offset+56901:]):
            raise RuntimeError("Direct embed verification failed; no automatic backup/restore was created")
        return (f"embedded_direct: {rel(root,target)}\n"
                f"original_effects_sha256: {original_effects_sha}\npatched_effects_sha256: {patched_sha}\n"
                f"offset: 0x{offset:x}\nchunk_bytes: 56901\ncompiledlua_bytes: {len(final)}\n"
                "prefix_and_suffix_unchanged: yes\nbackup_created: no")
    if op == "luac-callback-guard-embed" and not rest:
        patched_path = root / ".bridge-extracted" / "Data00" / "Effects.CallbackGuard.luac"
        if patched_path.is_symlink() or not patched_path.is_file():
            raise ValueError("Verified patched Effects chunk is missing")
        patched = patched_path.read_bytes()
        if len(patched) != 56901:
            raise ValueError("Patched Effects chunk has unexpected length")
        patched_sha = hashlib.sha256(patched).hexdigest()
        if patched_sha == "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c":
            raise ValueError("Patched Effects chunk is unexpectedly identical to original")
        target = root / ".bridge-work" / "Data00-original-unpacked" / "levels" / "1_9_oblivion_lake" / "scripts" / "compiledlua.lbt"
        if target.is_symlink() or not target.is_file() or target.stat().st_size != 4218085:
            raise ValueError("Expected unpacked compiledlua.lbt is missing or has unexpected size")
        offset = 0x1b5c48
        original = target.read_bytes()
        if len(original) != 4218085:
            raise ValueError("Short read of compiledlua.lbt")
        original_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if hashlib.sha256(original[offset:offset+56901]).hexdigest() != original_sha:
            raise ValueError("Original Effects chunk at pinned offset does not match; no changes made")
        backup_root = root / BACKUP_DIR
        if backup_root.is_symlink():
            raise ValueError("Refusing symlinked backup directory")
        backup_root.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = backup_root / ("compiledlua.lbt.pre-callback-guard." + stamp + ".bak")
        if backup.exists() or backup.is_symlink():
            raise FileExistsError("compiledlua backup already exists")
        shutil.copy2(target, backup)
        updated = bytearray(original)
        updated[offset:offset+56901] = patched
        temp = target.with_name(target.name + ".callback-guard.tmp")
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("compiledlua temporary path is occupied")
        try:
            with temp.open("xb") as handle:
                handle.write(updated)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, target.stat().st_mode & 0o777)
            os.replace(temp, target)
        except Exception:
            if temp.exists():
                temp.unlink()
            raise
        final = target.read_bytes()
        if (len(final) != len(original) or hashlib.sha256(final[offset:offset+56901]).hexdigest() != patched_sha
                or final[:offset] != original[:offset] or final[offset+56901:] != original[offset+56901:]):
            restore = target.with_name(target.name + ".callback-guard.restore")
            if restore.exists() or restore.is_symlink():
                raise RuntimeError("Embed verification failed; backup retained and restore path occupied")
            shutil.copy2(backup, restore)
            os.replace(restore, target)
            raise RuntimeError("Embed verification failed; unpacked compiledlua.lbt restored from backup")
        return (f"embedded: {rel(root,target)}\nbackup: {rel(root,backup)}\n"
                f"original_effects_sha256: {original_sha}\npatched_effects_sha256: {patched_sha}\n"
                f"offset: 0x{offset:x}\nchunk_bytes: 56901\n"
                f"compiledlua_bytes_preserved: {len(final)}\nprefix_and_suffix_unchanged: yes\nbackup_retained: yes")
    if op == "luac-effects-list" and not rest:
        # Read-only Lua 5.1 bytecode listing for the hash-pinned Effects chunk.
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_size = 56901
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Verified Effects.luac source is missing or symlinked")
        raw = source.read_bytes()
        if len(raw) != expected_size or hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError("Effects.luac failed pinned size/SHA-256 verification")
        luac = root / ".bridge-tools" / "luadec" / "lua-5.1" / "src" / "luac"
        if luac.is_symlink() or not luac.is_file():
            raise ValueError("Lua 5.1 luac executable is missing or symlinked")
        # Shared Android storage may be mounted noexec; stage the verified tool in Termux HOME.
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luac-runner"
        if private_dir.is_symlink():
            raise ValueError("Private luac runner directory is symlinked")
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        runner = private_dir / "luac"
        if runner.is_symlink():
            raise ValueError("Private luac runner is symlinked")
        source_tool_hash = hashlib.sha256(luac.read_bytes()).hexdigest()
        if runner.exists():
            if not runner.is_file() or hashlib.sha256(runner.read_bytes()).hexdigest() != source_tool_hash:
                raise FileExistsError("Existing private luac runner differs; refusing overwrite")
        else:
            shutil.copyfile(luac, runner)
        os.chmod(runner, 0o700)
        if not os.access(runner, os.X_OK):
            raise ValueError("Could not enable execution for private Termux luac runner")
        result = subprocess.run([str(runner), "-l", "-l", str(source.resolve(strict=True))],
            cwd=str(private_dir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=45, shell=False)
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        lines = output.splitlines()
        marker = "function <Scripts/FX/Effects.lua:1026,1043>"
        hits = [n for n,line in enumerate(lines) if marker in line]
        excerpts = []
        for n in hits[:1]:
            lo, hi = max(0,n-2), min(len(lines),n+45)
            excerpts.append("--- OnSwitchAction exact body ---\\n" +
                            "\\n".join(f"{k+1}: {lines[k]}" for k in range(lo,hi)))
        name_hits = [n for n,line in enumerate(lines) if "FXBeginEffectSceneLinked" in line]
        for n in name_hits[:2]:
            lo, hi = max(0,n-3), min(len(lines),n+5)
            excerpts.append("--- FXBeginEffectSceneLinked reference ---\\n" +
                            "\\n".join(f"{k+1}: {lines[k]}" for k in range(lo,hi)))
        linked_marker = "function <Scripts/FX/Effects.lua:1260,1294>"
        linked_hits = [n for n,line in enumerate(lines) if linked_marker in line]
        for n in linked_hits[:1]:
            lo, hi = max(0,n-2), min(len(lines),n+48)
            excerpts.append("--- FXBeginEffectSceneLinked exact body ---\\n" +
                            "\\n".join(f"{k+1}: {lines[k]}" for k in range(lo,hi)))
        callback_marker = "function <Scripts/FX/Effects.lua:933,942>"
        callback_hits = [n for n,line in enumerate(lines) if callback_marker in line]
        for n in callback_hits[:1]:
            lo, hi = max(0,n-2), min(len(lines),n+45)
            excerpts.append("--- CallbackCaller exact body ---\\n" +
                            "\\n".join(f"{k+1}: {lines[k]}" for k in range(lo,hi)))
        return (f"exit_code: {result.returncode}\\nsource_size: {len(raw)}\\n"
                f"source_sha256: {expected_sha}\\nluac: {luac}\\n"
                f"listing_lines: {len(lines)}\\nOnSwitchAction_matches: {len(hits)}\\n"
                f"FXBeginEffectSceneLinked_refs: {len(name_hits)}\\n"
                + ("\\n\\n".join(excerpts) if excerpts else "No target markers found.")
                + "\\nRead-only: no game files or extracted chunks modified.")

    if op == "luadec-effects-probe" and not rest:
        # Non-destructive runtime probe: read the verified extracted bytecode directly.
        # Capture decompiler output in memory; do not create/copy/overwrite any files.
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_size = 56901
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Verified Effects.luac source is missing or symlinked")
        raw_source = source.read_bytes()
        if len(raw_source) != expected_size or hashlib.sha256(raw_source).hexdigest() != expected_sha:
            raise ValueError("Effects.luac failed the pinned size/SHA-256 check")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        exe = private_dir / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir() or exe.is_symlink() or not exe.is_file():
            raise ValueError("Private LuaDec directory or executable is missing/symlinked")
        if not os.access(exe, os.X_OK):
            raise PermissionError("Private LuaDec executable is not executable")
        try:
            result = subprocess.run([str(exe), str(source.resolve(strict=True))],
                cwd=str(private_dir), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=90, shell=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("LuaDec probe exceeded 90 seconds")
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        lines = output.splitlines()
        hits = []
        for i, line in enumerate(lines):
            if "Split" in line or "split" in line or "bad header" in line:
                lo, hi = max(0, i-3), min(len(lines), i+4)
                hits.append("\\n".join(f"{j+1}: {lines[j]}" for j in range(lo,hi)))
                if len(hits) >= 30:
                    break
        return (f"exit_code: {result.returncode}\\nsource_size: {len(raw_source)}\\n"
                f"source_sha256: {expected_sha}\\noutput_bytes: {len(result.stdout or b'')}\\n"
                f"output_lines: {len(lines)}\\n"
                f"--- output preview ---\\n{output[:5000]}\\n"
                f"--- Split/header contexts ---\\n" + ("\\n\\n".join(hits) if hits else "No Split/header error text found.") +
                "\\nNo files created, modified, or deleted.")

    if op == "luadec-effects-report" and not rest:
        # Hash-pinned, in-memory static report. Does not create or modify files.
        source = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        expected_size = 56901
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.is_symlink() or not source.is_file():
            raise ValueError("Verified Effects.luac source is missing or symlinked")
        raw_source = source.read_bytes()
        if len(raw_source) != expected_size or hashlib.sha256(raw_source).hexdigest() != expected_sha:
            raise ValueError("Effects.luac failed the pinned size/SHA-256 check")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        exe = private_dir / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir() or exe.is_symlink() or not exe.is_file():
            raise ValueError("Private LuaDec directory or executable is missing/symlinked")
        if not os.access(exe, os.X_OK):
            raise PermissionError("Private LuaDec executable is not executable")
        result = subprocess.run([str(exe), str(source.resolve(strict=True))],
            cwd=str(private_dir), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90, shell=False)
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        lines = output.splitlines()
        terms = ("Effects.CallbackCaller", "Track.Info", "Effects.FXBeginEffectSceneLinked",
                 "Effects.FXNoBlockAttack", "Effects.Preload")
        excerpts = []
        used = set()
        for term in terms:
            matches = [i for i,line in enumerate(lines) if term in line]
            for i in matches[:12]:
                lo, hi = max(0, i-4), min(len(lines), i+14)
                key = (lo,hi)
                if key not in used:
                    used.add(key)
                    excerpts.append(f"--- {term} at lines {lo+1}-{hi} ---\\n" +
                                    "\\n".join(f"{j+1}: {lines[j]}" for j in range(lo,hi)))
        return (f"exit_code: {result.returncode}\\nsource_size: {len(raw_source)}\\n"
                f"source_sha256: {expected_sha}\\noutput_bytes: {len(result.stdout or b'')}\\n"
                f"output_lines: {len(lines)}\\ndecompiler_error_count: {sum('DECOMPILER ERROR' in x for x in lines)}\\n"
                f"replacement_character_count: {output.count(chr(0xfffd))}\\n" +
                ("\\n\\n".join(excerpts) if excerpts else "No requested symbols found.") +
                "\\nNo files created, modified, or deleted.")

    if op == "luadec-effects-inspect" and not rest:
        # Read-only inspection of fixed private paths; never writes, deletes, or follows symlinks.
        home = pathlib.Path.home().resolve(strict=True)
        private_root = home / ".bridge-tools"
        private_dir = private_root / "luadec"
        if private_root.is_symlink() or private_dir.is_symlink():
            raise ValueError("Refusing symlinked private tool directory")
        if not private_dir.is_dir():
            raise ValueError("Private LuaDec directory is missing")
        reports = []
        for name in ("Effects.luac", "Effects_decompiled.lua"):
            path = private_dir / name
            if path.is_symlink():
                reports.append(f"{name}: SYMLINK REFUSED")
                continue
            if not path.exists():
                reports.append(f"{name}: MISSING")
                continue
            if not path.is_file():
                reports.append(f"{name}: EXISTS BUT NOT A REGULAR FILE")
                continue
            size = path.stat().st_size
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with path.open("rb") as handle:
                prefix = handle.read(16)
            reports.append(f"{name}: size={size} sha256={digest} first16_hex={prefix.hex()}")
            if name.endswith(".lua"):
                raw = path.read_bytes()[:1600]
                decoded = raw.decode("utf-8", errors="replace")
                reports.append("--- output preview (first 1600 bytes) ---\\n" + decoded)
        return "\\n".join(reports)

    if op == "luadec-effects" and not rest:
        # Decompile only the previously extracted, hash-pinned Effects.luac.
        # Copy input to private HOME; never alter the original or overwrite outputs.
        source_path = root / ".bridge-extracted" / "Data00" / "Effects.luac"
        if source_path.is_symlink() or not source_path.is_file():
            raise ValueError("Expected extracted Effects.luac regular file is missing or symlinked")
        source = source_path.resolve(strict=True)
        expected_size = 56901
        expected_sha = "826f625aee8dc32689bd91689fc6f869fb973cf413b4ac78547fd482c698af5c"
        if source.stat().st_size != expected_size:
            raise ValueError("Effects.luac size does not match the verified extraction")
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected_sha:
            raise ValueError("Effects.luac SHA-256 does not match the verified extraction")
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir():
            raise ValueError("Private LuaDec directory is missing or symlinked")
        exe = private_dir / "luadec"
        if exe.is_symlink() or not exe.is_file():
            raise ValueError("Private LuaDec executable is missing or symlinked")
        if not os.access(exe, os.X_OK):
            raise PermissionError("Private LuaDec executable is not executable")
        private_input = private_dir / "Effects.luac"
        output_path = private_dir / "Effects_decompiled.lua"
        if private_input.exists() or private_input.is_symlink() or output_path.exists() or output_path.is_symlink():
            raise FileExistsError("Private Effects input/output already exists; refusing overwrite")
        shutil.copyfile(source, private_input)
        os.chmod(private_input, 0o600)
        if hashlib.sha256(private_input.read_bytes()).hexdigest() != expected_sha:
            raise RuntimeError("Private Effects.luac copy verification failed")
        try:
            result = subprocess.run(
                [str(exe), str(private_input)], cwd=str(private_dir),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=60, shell=False
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("LuaDec Effects decompilation exceeded 60 seconds")
        raw = result.stdout or b""
        if len(raw) > 2 * 1024 * 1024:
            raise RuntimeError("LuaDec output exceeded the 2-MiB safety limit; output not saved")
        output_path.write_bytes(raw)
        os.chmod(output_path, 0o600)
        decoded = raw.decode("utf-8", errors="replace")
        lines = decoded.splitlines()
        hits = []
        for i, line in enumerate(lines):
            if "Split" in line or "split" in line:
                lo, hi = max(0, i-2), min(len(lines), i+3)
                hits.append((i+1, "\\n".join(f"{j+1}: {lines[j]}" for j in range(lo,hi))))
                if len(hits) >= 25:
                    break
        preview = decoded[:MAX_OUTPUT]
        hit_text = "\\n\\n".join(f"--- Split context near output line {n} ---\\n{ctx}" for n,ctx in hits)
        return (f"exit_code: {result.returncode}\\nsource_sha256: {expected_sha}\\n"
                f"private_input: {private_input}\\noutput_file: {output_path}\\n"
                f"output_bytes: {len(raw)}\\noutput_lines: {len(lines)}\\n"
                f"split_matches_shown: {len(hits)}\\n"
                f"--- output preview (first {MAX_OUTPUT} characters) ---\\n{preview}\\n"
                f"--- Split contexts ---\\n{hit_text}")

    if op == "luadec-clean-rebuild" and not rest:
        tool_root = safe_path(root, ".bridge-tools/luadec")
        luadec_dir = safe_path(root, ".bridge-tools/luadec/luadec")
        lua_src = safe_path(root, ".bridge-tools/luadec/lua-5.1/src")
        source = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/lundump.c")
        exe = safe_path(root, ".bridge-tools/luadec/luadec/luadec")
        if not tool_root.is_dir() or not luadec_dir.is_dir() or not lua_src.is_dir():
            raise ValueError("Expected LuaDec and Lua 5.1 build directories are missing")
        if any(p.is_symlink() for p in (tool_root,luadec_dir,lua_src,source)):
            raise ValueError("Symlinked build paths are not allowed")
        patched = source.read_text(encoding="utf-8")
        if patched.count("size_t_size") != 3 or "unsigned int size32;" not in patched:
            raise ValueError("Lua 5.1 runtime loader patch is not present; refusing build")
        backup_dir = root / BACKUP_DIR
        backup_dir.mkdir(exist_ok=True)
        exe_backup = backup_dir / "luadec.pre-runtime-loader-rebuild"
        backup_status = "no prior executable"
        if exe.exists():
            if exe_backup.exists():
                # Preserve the existing backup; never overwrite or delete it.
                backup_status = "existing backup preserved"
            else:
                shutil.copy2(exe,exe_backup)
                backup_status = "new backup created"
        make = shutil.which("make")
        if not make:
            raise RuntimeError("make executable not found")
        steps = [
            ("clean_luadec", [make,"clean"], luadec_dir),
            ("clean_lua51", [make,"clean"], lua_src),
            ("build_lua51", [make,"linux"], lua_src),
            ("build_luadec", [make,"luadec","LUAVER=5.1"], luadec_dir),
        ]
        reports=[]
        for label,argv,cwd in steps:
            rc,out=run_process(argv,cwd,timeout=BUILD_TIMEOUT)
            reports.append(f"--- {label} exit_code={rc} ---\\n{out}")
            if rc != 0:
                return "\\n".join(reports) + "\\nBuild stopped after failure; no game files were touched."
        if not exe.is_file():
            return "\\n".join(reports) + "\\nERROR: expected LuaDec executable was not produced."
        digest=hashlib.sha256(exe.read_bytes()).hexdigest()
        old_digest=hashlib.sha256(exe_backup.read_bytes()).hexdigest() if exe_backup.exists() else "no prior executable"
        return ("\\n".join(reports)+f"\\nnew_executable: {rel(root,exe)}"
                +f"\\nnew_sha256: {digest}\\nprevious_sha256: {old_digest}"
                +f"\\nbackup_status: {backup_status}"
                +f"\\nexecutable_changed: {digest != old_digest}")

    if op == "luadec-force-relink-install" and not rest:
        tool_dir = safe_path(root, ".bridge-tools/luadec/luadec")
        lua_src = safe_path(root, ".bridge-tools/luadec/lua-5.1/src")
        project_exe = safe_path(root, ".bridge-tools/luadec/luadec/luadec")
        lua_archive = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/liblua.a")
        lua_loader = safe_path(root, ".bridge-tools/luadec/lua-5.1/src/lundump.c")
        if any(p.is_symlink() for p in (tool_dir,lua_src,project_exe,lua_archive,lua_loader)):
            raise ValueError("Symlinked LuaDec build path refused")
        if not tool_dir.is_dir() or not lua_src.is_dir() or not project_exe.is_file() or not lua_archive.is_file():
            raise ValueError("Expected rebuilt LuaDec inputs or executable are missing")
        patched = lua_loader.read_text(encoding="utf-8")
        if patched.count("size_t_size") != 3 or "unsigned int size32;" not in patched:
            raise ValueError("Patched Lua 5.1 loader not verified; refusing relink")
        if not project_exe.read_bytes().startswith(b"\x7fELF"):
            raise ValueError("Existing LuaDec project executable is not ELF")
        backup_dir = root / BACKUP_DIR
        backup_dir.mkdir(exist_ok=True)
        project_backup = backup_dir / "luadec.pre-force-relink"
        old_hash = hashlib.sha256(project_exe.read_bytes()).hexdigest()
        if project_backup.exists() or project_backup.is_symlink():
            if project_backup.is_symlink() or not project_backup.is_file():
                raise FileExistsError("Existing project backup is not a regular file")
            backup_hash = hashlib.sha256(project_backup.read_bytes()).hexdigest()
            if backup_hash != old_hash:
                raise FileExistsError("Existing project backup does not match current executable; refusing overwrite")
            backup_status = "existing verified backup"
        else:
            shutil.copy2(project_exe, project_backup)
            backup_status = "created verified backup"
        make = shutil.which("make")
        if not make:
            raise RuntimeError("make executable not found")
        rc_lua, out_lua = run_process([make, "-B", "linux"], lua_src, timeout=BUILD_TIMEOUT)
        if rc_lua != 0:
            return f"lua_runtime_build_exit_code: {rc_lua}\\nproject_backup: {rel(root,project_backup)}\\n{out_lua}"
        rc, out = run_process([make, "-B", "luadec", "LUAVER=5.1"], tool_dir, timeout=BUILD_TIMEOUT)
        out = "=== forced Lua 5.1 runtime rebuild ===\\n" + out_lua + "\\n=== LuaDec relink ===\\n" + out
        if rc != 0:
            return f"force_relink_exit_code: {rc}\\nproject_backup: {rel(root,project_backup)}\\n{out}"
        if not project_exe.is_file() or not project_exe.read_bytes().startswith(b"\x7fELF"):
            raise RuntimeError("Forced relink did not produce a valid ELF executable")
        new_hash = hashlib.sha256(project_exe.read_bytes()).hexdigest()
        if new_hash == old_hash:
            return f"ERROR: executable hash unchanged after forced relink\\nsha256: {new_hash}\\n{out}"
        home = pathlib.Path.home().resolve(strict=True)
        private_dir = home / ".bridge-tools" / "luadec"
        if private_dir.is_symlink() or not private_dir.is_dir():
            raise ValueError("Private LuaDec directory missing or symlinked")
        private_exe = private_dir / "luadec"
        if private_exe.is_symlink() or not private_exe.is_file():
            raise ValueError("Private LuaDec executable missing or symlinked")
        private_backup = private_dir / "luadec.pre-runtime-loader-fix"
        if private_backup.exists() or private_backup.is_symlink():
            raise FileExistsError("Private runtime-loader backup already exists; refusing overwrite")
        temp = private_dir / "luadec.new-runtime-loader-fix"
        if temp.exists() or temp.is_symlink():
            raise FileExistsError("Private temporary executable already exists; refusing overwrite")
        shutil.copy2(private_exe, private_backup)
        shutil.copyfile(project_exe, temp)
        os.chmod(temp, 0o700)
        if hashlib.sha256(temp.read_bytes()).hexdigest() != new_hash:
            raise RuntimeError("Private executable staged-copy verification failed")
        os.replace(temp, private_exe)
        return (f"forced_relink_exit_code: 0\\nold_project_sha256: {old_hash}\\n"
                f"new_project_sha256: {new_hash}\\nproject_backup: {rel(root,project_backup)}\\n"
                f"private_backup: {private_backup}\\nprivate_installed_sha256: "
                f"{hashlib.sha256(private_exe.read_bytes()).hexdigest()}\\n{out}")
    if op == "make" and len(rest) >= 1:
        build_dir = safe_path(root, rest[0])
        build_root = (root / BUILD_ROOT / "luadec").resolve()
        if not build_dir.is_dir() or (build_dir != build_root and build_root not in build_dir.parents):
            raise ValueError("make is restricted to directories inside " + BUILD_ROOT + "/luadec")
        make_args = rest[1:]
        allowed_make_args = {"linux", "LUAVER=5.1", "luadec"}
        if any(arg not in allowed_make_args for arg in make_args):
            raise ValueError("Allowed make arguments: linux, LUAVER=5.1")
        exe = shutil.which("make")
        if not exe:
            raise RuntimeError("make executable not found; run pkg-install make clang first")
        rc, out = run_process([exe, *make_args], build_dir, timeout=BUILD_TIMEOUT)
        return f"exit_code: {rc}\\nbuild_directory: {rel(root,build_dir)}\\narguments: {' '.join(make_args) or '(default)'}\\n{out}"
    if op == "pwd" and not rest:
        return "project root (local absolute path hidden)"
    if op == "ls" and len(rest) <= 1:
        target = safe_path(root, rest[0] if rest else ".")
        if target.is_file():
            items = [target]
        else:
            items = sorted(target.iterdir(), key=lambda p: p.name.casefold())
        lines = []
        for p in items[:300]:
            st = p.lstat()
            kind = "d" if p.is_dir() else ("l" if p.is_symlink() else "-")
            lines.append(f"{kind} {st.st_size:>12} {p.name}")
        return "\n".join(lines) or "(empty)"
    if op == "stat" and len(rest) == 1:
        p = safe_path(root, rest[0])
        st = p.stat()
        return (f"path: {rel(root,p)}\nsize: {st.st_size}\n"
                f"type: {'directory' if p.is_dir() else 'file'}\n"
                f"modified_utc: {datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()}")
    if op == "file" and len(rest) == 1:
        p = safe_path(root, rest[0])
        if p.is_dir():
            return f"{rel(root,p)}: directory"
        with p.open("rb") as f:
            head = f.read(32)
        if head.startswith(b"BFPK"):
            kind = "BFPK archive"
        elif head.startswith(b"MZ"):
            kind = "Windows executable"
        elif head.startswith(b"\x7fELF"):
            kind = "ELF executable"
        elif b"\x00" in head:
            kind = "binary data"
        else:
            kind = "text or unknown data"
        return f"{rel(root,p)}: {kind}"
    if op == "sha256sum" and len(rest) == 1:
        p = safe_path(root, rest[0])
        if not p.is_file():
            raise ValueError("sha256sum requires a file")
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return f"{h.hexdigest()}  {rel(root,p)}"
    if op == "lbt-inspect" and len(rest) == 1:
        p = safe_path(root, rest[0])
        if not p.is_file() or p.suffix.lower() != ".lbt":
            raise ValueError("lbt-inspect requires an existing .lbt file")
        size = p.stat().st_size
        if size > 5 * 1024 * 1024:
            raise ValueError("LBT exceeds 5 MiB inspection limit")
        data = p.read_bytes()
        import re
        ascii_runs = re.findall(rb"[\x20-\x7e]{4,}", data)
        utf16_runs = re.findall(rb"(?:[\x20-\x7e]\x00){4,}", data)
        strings = []
        seen = set()
        for raw in ascii_runs:
            value = raw.decode("ascii", "replace")
            if value not in seen:
                seen.add(value)
                strings.append("ASCII: " + value[:240])
        for raw in utf16_runs:
            value = raw.decode("utf-16le", "replace").rstrip("\x00")
            if value and value not in seen:
                seen.add(value)
                strings.append("UTF16LE: " + value[:240])
        return (f"path: {rel(root,p)}\nsize: {size}\n"
                f"header_hex: {data[:128].hex()}\n"
                f"printable_strings_found: {len(strings)}\n" +
                "\n".join(strings[:180]))
    if op == "lbt-context" and len(rest) in (2, 3):
        p = safe_path(root, rest[0])
        if not p.is_file() or p.suffix.lower() not in (".lbt", ".luac"):
            raise ValueError("lbt-context requires an existing .lbt or .luac file")
        if p.stat().st_size > 5 * 1024 * 1024:
            raise ValueError("File exceeds 5 MiB context limit")
        try:
            offset = int(rest[1], 0)
            length = int(rest[2], 0) if len(rest) == 3 else 256
        except ValueError:
            raise ValueError("Offset and length must be decimal or 0x-prefixed integers")
        if offset < 0 or length < 1 or length > 512 or offset >= p.stat().st_size:
            raise ValueError("Offset must be in-file; length must be 1..512 bytes")
        with p.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(min(length, p.stat().st_size - offset))
        lines = [f"path: {rel(root,p)}", f"offset: 0x{offset:x}", f"bytes: {len(data)}"]
        for i in range(0, len(data), 16):
            chunk = data[i:i+16]
            hexpart = " ".join(f"{b:02x}" for b in chunk)
            textpart = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
            lines.append(f"{offset+i:08x}  {hexpart:<47}  {textpart}")
        return "\n".join(lines)
    if op == "lbt-extract-range" and len(rest) == 4:
        src = safe_path(root, rest[0])
        if not src.is_file() or src.suffix.lower() != ".lbt":
            raise ValueError("lbt-extract-range requires an existing .lbt source")
        try:
            offset = int(rest[1], 0)
            length = int(rest[2], 0)
        except ValueError:
            raise ValueError("Offset and length must be decimal or 0x-prefixed integers")
        if offset < 0 or length < 16 or length > 5 * 1024 * 1024:
            raise ValueError("Offset must be nonnegative; length must be 16 bytes..5 MiB")
        if offset + length > src.stat().st_size:
            raise ValueError("Requested range extends beyond source file")
        dest = safe_path(root, rest[3], must_exist=False)
        if dest == src or dest.exists():
            raise FileExistsError("Refusing to overwrite source or existing output")
        if dest.suffix.lower() != ".luac":
            raise ValueError("Output filename must end in .luac")
        with src.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(length)
        if len(data) != length:
            raise ValueError("Short read while extracting byte range")
        if not data.startswith(bytes([0x1b]) + b"LuaQ"):
            raise ValueError("Range does not begin with a standard Lua 5.1 bytecode signature")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as handle:
            handle.write(data)
        return (f"Extracted Lua 5.1 candidate: {rel(root,dest)}\n"
                f"source: {rel(root,src)}\noffset: 0x{offset:x}\n"
                f"bytes: {len(data)}\nsha256: {hashlib.sha256(data).hexdigest()}")

    if op == "lbt-search" and len(rest) >= 2:
        p = safe_path(root, rest[0])
        if not p.is_file() or p.suffix.lower() != ".lbt":
            raise ValueError("lbt-search requires an existing .lbt file")
        if p.stat().st_size > 5 * 1024 * 1024:
            raise ValueError("LBT exceeds 5 MiB search limit")
        terms = [x.casefold() for x in rest[1:]]
        data = p.read_bytes()
        import re
        found = []
        for pattern, encoding in ((rb"[\x20-\x7e]{4,}", "ASCII"),
                                  (rb"(?:[\x20-\x7e]\x00){4,}", "UTF16LE")):
            for match in re.finditer(pattern, data):
                raw = match.group(0)
                value = raw.decode("ascii" if encoding == "ASCII" else "utf-16le", "replace").rstrip("\x00")
                if any(term in value.casefold() for term in terms):
                    found.append((match.start(), encoding, value[:240]))
        found.sort(key=lambda item: item[0])
        lines = [f"path: {rel(root,p)}", f"size: {len(data)}",
                 f"terms: {', '.join(rest[1:])}", f"matches: {len(found)}"]
        lines.extend(f"offset=0x{offset:x} {encoding}: {value}" for offset, encoding, value in found[:120])
        return "\n".join(lines)

    if op == "archive-writes-enable-direct" and not rest:
        if CONFIG.is_symlink() or not CONFIG.is_file():
            raise ValueError("Bridge config is missing or symlinked")
        current_cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        if current_cfg.get("archive_writes") is True:
            cfg["archive_writes"] = True
            return "archive_writes already enabled"
        current_cfg["archive_writes"] = True
        CONFIG.write_text(json.dumps(current_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(CONFIG, 0o600)
        cfg["archive_writes"] = True
        return "archive_writes enabled\nconfig_backup_created: no"
    if op == "archive-writes-enable" and not rest:
        if CONFIG.is_symlink() or not CONFIG.is_file():
            raise ValueError("Bridge config is missing or symlinked")
        current_cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        if current_cfg.get("archive_writes") is True:
            cfg["archive_writes"] = True
            return "archive_writes already enabled"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        config_backup = CONFIG.with_name(CONFIG.name + ".pre-archive-writes." + stamp + ".bak")
        if config_backup.exists() or config_backup.is_symlink():
            raise FileExistsError("Config backup already exists; refusing overwrite")
        shutil.copy2(CONFIG, config_backup)
        temp_config = CONFIG.with_name(CONFIG.name + ".archive-writes.tmp")
        if temp_config.exists() or temp_config.is_symlink():
            raise FileExistsError("Config temporary file already exists; refusing overwrite")
        current_cfg["archive_writes"] = True
        try:
            with temp_config.open("x", encoding="utf-8") as handle:
                json.dump(current_cfg, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(temp_config, CONFIG.stat().st_mode & 0o777)
            os.replace(temp_config, CONFIG)
        except Exception:
            if temp_config.exists():
                temp_config.unlink()
            raise
        cfg["archive_writes"] = True
        return f"archive_writes enabled\nconfig_backup: {config_backup}"

    if op == "lbt-patch-fixed-string" and len(rest) == 5:
        rel_arg, offset_arg, expected_sha, old_text, new_text = rest
        candidate = root / rel_arg
        if candidate.is_symlink():
            raise ValueError("Refusing symlinked LBT patch target")
        p = safe_path(root, rel_arg)
        if not p.is_file() or p.suffix.lower() != ".lbt" or p.name != "char_iceelemental.lbt":
            raise ValueError("This patch command is restricted to char_iceelemental.lbt")
        if old_text != "SwitchSndLoop1" or new_text != "Effects.NoopXX":
            raise ValueError("Only the approved same-length SwitchSndLoop1 guard patch is allowed")
        if len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha.lower()):
            raise ValueError("Expected SHA-256 must contain 64 hexadecimal characters")
        try:
            offset = int(offset_arg, 0)
        except ValueError:
            raise ValueError("Patch offset must be decimal or 0x-prefixed")
        old_bytes = old_text.encode("ascii")
        new_bytes = new_text.encode("ascii")
        if len(old_bytes) != len(new_bytes):
            raise ValueError("Patch must preserve exact byte length")
        raw = p.read_bytes()
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != expected_sha.lower():
            raise ValueError("LBT source SHA-256 mismatch; no changes made")
        if offset < 0 or offset + len(old_bytes) > len(raw) or raw[offset:offset+len(old_bytes)] != old_bytes:
            raise ValueError("Expected bytes do not match at requested offset; no changes made")
        backup_root = root / BACKUP_DIR
        if backup_root.is_symlink():
            raise ValueError("Refusing symlinked backup directory")
        backup_root.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = backup_root / (p.name + ".pre-fx-guard." + stamp + ".bak")
        if backup.exists() or backup.is_symlink():
            raise FileExistsError("LBT backup already exists; refusing overwrite")
        shutil.copy2(p, backup)
        temp_path = p.with_name(p.name + ".patch.tmp")
        if temp_path.exists() or temp_path.is_symlink():
            raise FileExistsError("LBT patch temporary file already exists; refusing overwrite")
        patched = bytearray(raw)
        patched[offset:offset+len(old_bytes)] = new_bytes
        try:
            with temp_path.open("xb") as handle:
                handle.write(patched)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp_path, p.stat().st_mode & 0o777)
            os.replace(temp_path, p)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise
        final_data = p.read_bytes()
        new_sha = hashlib.sha256(final_data).hexdigest()
        if final_data[offset:offset+len(new_bytes)] != new_bytes or len(final_data) != len(raw):
            restore_path = p.with_name(p.name + ".restore.tmp")
            if restore_path.exists() or restore_path.is_symlink():
                raise RuntimeError("Patch verification failed and restore path is occupied; backup retained")
            shutil.copy2(backup, restore_path)
            os.replace(restore_path, p)
            raise RuntimeError("Patch verification failed; original restored from backup")
        return (f"patched: {rel(root,p)}\noffset: 0x{offset:x}\n"
                f"old: {old_text}\nnew: {new_text}\nbytes_preserved: {len(final_data)}\n"
                f"old_sha256: {actual_sha}\nnew_sha256: {new_sha}\nbackup: {rel(root,backup)}")

    if op == "archive-replace-direct" and len(rest) == 4:
        if not cfg.get("archive_writes", False):
            raise PermissionError("Archive writes are disabled locally; run archive-writes-enable-direct first")
        target_arg, source_arg, expected_old_sha, expected_new_sha = rest
        if target_arg != "Data00.dat":
            raise ValueError("Archive replacement is restricted to the original Data00.dat")
        target_candidate = root / target_arg
        source_candidate = root / source_arg
        if target_candidate.is_symlink() or source_candidate.is_symlink():
            raise ValueError("Refusing symlinked archive paths")
        target = safe_path(root, target_arg)
        source = safe_path(root, source_arg)
        if target == source or not target.is_file() or not source.is_file() or source.suffix.lower() != ".dat":
            raise ValueError("Expected existing Data00.dat and a separate replacement .dat archive")
        def direct_hash_file(path):
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        if len(expected_old_sha) != 64 or len(expected_new_sha) != 64:
            raise ValueError("Both expected SHA-256 values must be 64 hexadecimal characters")
        old_sha = direct_hash_file(target)
        new_sha = direct_hash_file(source)
        if old_sha != expected_old_sha.lower():
            raise ValueError("Original Data00.dat SHA-256 mismatch; no replacement made")
        if new_sha != expected_new_sha.lower():
            raise ValueError("Replacement archive SHA-256 mismatch; no replacement made")
        old_size = target.stat().st_size
        new_size = source.stat().st_size
        os.replace(source, target)
        final_sha = direct_hash_file(target)
        if final_sha != new_sha or target.stat().st_size != new_size:
            raise RuntimeError("Direct replacement verification failed; original was not backed up")
        return (f"replaced_direct: {rel(root,target)}\nold_sha256: {old_sha}\n"
                f"new_sha256: {final_sha}\nold_bytes: {old_size}\nnew_bytes: {new_size}\n"
                "backup_created: no")
    if op == "archive-replace" and len(rest) == 4:
        if not cfg.get("archive_writes", False):
            raise PermissionError("Archive writes are disabled locally; run archive-writes-enable first")
        target_arg, source_arg, expected_old_sha, expected_new_sha = rest
        if target_arg != "Data00.dat":
            raise ValueError("Archive replacement is restricted to the original Data00.dat")
        target_candidate = root / target_arg
        source_candidate = root / source_arg
        if target_candidate.is_symlink() or source_candidate.is_symlink():
            raise ValueError("Refusing symlinked archive paths")
        target = safe_path(root, target_arg)
        source = safe_path(root, source_arg)
        if target == source or not target.is_file() or not source.is_file() or source.suffix.lower() != ".dat":
            raise ValueError("Expected existing Data00.dat and a separate replacement .dat archive")
        def hash_file(path):
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        if len(expected_old_sha) != 64 or len(expected_new_sha) != 64:
            raise ValueError("Both expected SHA-256 values must be 64 hexadecimal characters")
        old_sha = hash_file(target)
        new_sha = hash_file(source)
        if old_sha != expected_old_sha.lower():
            raise ValueError("Original Data00.dat SHA-256 mismatch; no replacement made")
        if new_sha != expected_new_sha.lower():
            raise ValueError("Replacement archive SHA-256 mismatch; no replacement made")
        backup_root = root / BACKUP_DIR
        if backup_root.is_symlink():
            raise ValueError("Refusing symlinked backup directory")
        backup_root.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = backup_root / (target.name + ".pre-replace." + stamp + ".bak")
        if backup.exists() or backup.is_symlink():
            raise FileExistsError("Archive backup already exists; refusing overwrite")
        shutil.copy2(target, backup)
        if hash_file(backup) != old_sha:
            raise RuntimeError("Original archive backup verification failed; replacement aborted")
        os.replace(source, target)
        final_sha = hash_file(target)
        if final_sha != new_sha:
            restore_path = target.with_name(target.name + ".restore.tmp")
            if restore_path.exists() or restore_path.is_symlink():
                raise RuntimeError("Replacement verification failed and restore path is occupied; backup retained")
            shutil.copy2(backup, restore_path)
            os.replace(restore_path, target)
            raise RuntimeError("Replacement verification failed; original restored from backup")
        return (f"replaced: {rel(root,target)}\nold_sha256: {old_sha}\n"
                f"new_sha256: {final_sha}\nbytes: {target.stat().st_size}\n"
                f"backup: {rel(root,backup)}")

    if op == "backup" and len(rest) == 1:
        p = safe_path(root, rest[0])
        if not p.is_file():
            raise ValueError("backup requires a file")
        backup_root = root / BACKUP_DIR
        backup_root.mkdir(exist_ok=True)
        dest = backup_root / (p.name + "." + str(int(time.time())) + ".bak")
        shutil.copy2(p, dest)
        return f"Backup created: {rel(root,dest)}\nbytes: {dest.stat().st_size}"
    if op == "mercury-version" and not rest:
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        rc, out = run_process([exe, "--version"], root, timeout=30)
        return f"exit_code: {rc}\n{out}"
    if op == "mercury-scan" and len(rest) == 1:
        p = safe_path(root, rest[0])
        if not p.is_file() or p.suffix.lower() != ".dat":
            raise ValueError("mercury-scan requires an existing .dat archive")
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        rc, out = run_process([exe, "scan", str(p), "--verbose"], root, timeout=PROCESS_TIMEOUT)
        return f"exit_code: {rc}\n{out}"
    if op == "mercury-scan-match" and len(rest) >= 2:
        p = safe_path(root, rest[0])
        if not p.is_file() or p.suffix.lower() != ".dat":
            raise ValueError("mercury-scan-match requires an existing .dat archive")
        terms = [x.casefold() for x in rest[1:]]
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        scan = subprocess.run([exe, "scan", str(p), "--verbose"], cwd=str(root),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace",
                              timeout=PROCESS_TIMEOUT, shell=False)
        rc, out = scan.returncode, scan.stdout or ""
        lines = out.splitlines()
        matched = [line for line in lines if any(term in line.casefold() for term in terms)]
        summary = [f"scan_exit_code: {rc}", f"captured_lines: {len(lines)}", f"matching_lines: {len(matched)}"]
        return "\n".join(summary + matched[:250])
    if op == "mercury-extract-name" and len(rest) == 2:
        p = safe_path(root, rest[0])
        wanted = rest[1].casefold()
        if not p.is_file() or p.suffix.lower() != ".dat":
            raise ValueError("mercury-extract-name requires an existing .dat archive")
        if "/" in wanted or "\\" in wanted or not wanted.endswith(".lbt"):
            raise ValueError("Provide a .lbt basename only")
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        scan = subprocess.run([exe, "scan", str(p), "--verbose"], cwd=str(root),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace",
                              timeout=PROCESS_TIMEOUT, shell=False)
        if scan.returncode != 0:
            raise RuntimeError("MercuryKit scan failed: " + (scan.stdout or "")[-1500:])
        import re
        pattern = re.compile(r"path='([^']+)' offset=(\d+) compressed_size=(\d+) uncompressed_size=(\d+)")
        entries = []
        for line in (scan.stdout or "").splitlines():
            m = pattern.search(line)
            if m and pathlib.PurePosixPath(m.group(1)).name.casefold() == wanted:
                if "compression='zlib'" not in line:
                    raise ValueError("Matched entry is not confirmed zlib-compressed")
                entries.append((m.group(1), *(int(m.group(i)) for i in (2,3,4))))
        if not entries:
            return "No matching .lbt entries found"
        if len(entries) > 20 or sum(e[3] for e in entries) > 5 * 1024 * 1024:
            raise ValueError("Extraction safety limit exceeded")
        outroot = root / ".bridge-extracted" / p.stem
        outroot.mkdir(parents=True, exist_ok=True)
        results = []
        with p.open("rb") as archive:
            for entry_path, offset, packed_size, unpacked_size in entries:
                if offset < 0 or packed_size <= 0 or unpacked_size <= 0 or unpacked_size > 5 * 1024 * 1024:
                    raise ValueError("Invalid entry size or offset")
                if offset + packed_size > p.stat().st_size:
                    raise ValueError("Entry extends beyond archive size")
                archive.seek(offset)
                packed = archive.read(packed_size)
                if len(packed) != packed_size:
                    raise ValueError("Short read while extracting entry")
                data = zlib.decompress(packed)
                if len(data) != unpacked_size:
                    raise ValueError("Decompressed size does not match archive metadata")
                dest = safe_path(root, ".bridge-extracted/" + p.stem + "/" + entry_path, must_exist=False)
                if dest.exists():
                    raise FileExistsError("Refusing to overwrite extracted file: " + rel(root,dest))
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as handle:
                    handle.write(data)
                results.append(f"{rel(root,dest)} | {len(data)} bytes | sha256={hashlib.sha256(data).hexdigest()}")
        return "Extracted entries: " + str(len(results)) + "\n" + "\n".join(results)
    if op == "mercury-extract-path" and len(rest) == 2:
        p = safe_path(root, rest[0])
        wanted = rest[1].replace("\\", "/").casefold()
        if not p.is_file() or p.suffix.lower() != ".dat":
            raise ValueError("mercury-extract-path requires an existing .dat archive")
        if wanted.startswith("/") or ".." in pathlib.PurePosixPath(wanted).parts or not wanted.endswith(".lbt"):
            raise ValueError("Provide a safe archive-relative .lbt path")
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        scan = subprocess.run([exe, "scan", str(p), "--verbose"], cwd=str(root),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace",
                              timeout=PROCESS_TIMEOUT, shell=False)
        if scan.returncode != 0:
            raise RuntimeError("MercuryKit scan failed: " + (scan.stdout or "")[-1500:])
        import re
        pattern = re.compile(r"path='([^']+)' offset=(\d+) compressed_size=(\d+) uncompressed_size=(\d+)")
        matches = []
        for line in (scan.stdout or "").splitlines():
            m = pattern.search(line)
            if m and m.group(1).replace("\\", "/").casefold() == wanted:
                if "compression='zlib'" not in line:
                    raise ValueError("Matched entry is not confirmed zlib-compressed")
                matches.append((m.group(1), *(int(m.group(i)) for i in (2,3,4))))
        if len(matches) != 1:
            raise ValueError("Expected exactly one matching archive path; found " + str(len(matches)))
        entry_path, offset, packed_size, unpacked_size = matches[0]
        if offset < 0 or packed_size <= 0 or unpacked_size <= 0 or unpacked_size > 5 * 1024 * 1024:
            raise ValueError("Invalid entry size or offset; 5 MiB per-file limit")
        if offset + packed_size > p.stat().st_size:
            raise ValueError("Entry extends beyond archive size")
        with p.open("rb") as archive:
            archive.seek(offset)
            packed = archive.read(packed_size)
        if len(packed) != packed_size:
            raise ValueError("Short read while extracting entry")
        data = zlib.decompress(packed)
        if len(data) != unpacked_size:
            raise ValueError("Decompressed size does not match archive metadata")
        dest = safe_path(root, ".bridge-extracted/" + p.stem + "/" + entry_path, must_exist=False)
        if dest.exists():
            raise FileExistsError("Refusing to overwrite extracted file: " + rel(root,dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as handle:
            handle.write(data)
        return (f"Extracted exact path: {entry_path}\n{rel(root,dest)} | {len(data)} bytes | "
                f"sha256={hashlib.sha256(data).hexdigest()}")

    if op in ("mercury-unpack", "mercury-repack"):
        if not cfg.get("archive_writes", False):
            raise PermissionError("Archive writes are disabled locally. Set archive_writes=true in the phone config only when ready.")
        exe = shutil.which("mercurykit")
        if not exe:
            raise RuntimeError("mercurykit executable not found in Termux PATH")
        if op == "mercury-unpack" and len(rest) == 2:
            src = safe_path(root, rest[0])
            dest = safe_path(root, rest[1], must_exist=False)
            if not src.is_file() or src.suffix.lower() != ".dat":
                raise ValueError("Source must be an existing .dat archive")
            if dest.exists():
                raise FileExistsError("Destination already exists; refusing to overwrite")
            dest.parent.mkdir(parents=True, exist_ok=True)
            rc, out = run_process([exe, "unpack", str(src), "--dest", str(dest)], root, timeout=PROCESS_TIMEOUT)
            return f"exit_code: {rc}\noutput: {rel(root,dest)}\n{out}"
        if op == "mercury-repack" and len(rest) == 2:
            src = safe_path(root, rest[0])
            dest = safe_path(root, rest[1], must_exist=False)
            if not src.is_dir():
                raise ValueError("Repack source must be an existing directory")
            if dest.exists():
                raise FileExistsError("Output already exists; refusing to overwrite")
            if dest.suffix.lower() != ".dat":
                raise ValueError("Output filename must end in .dat")
            dest.parent.mkdir(parents=True, exist_ok=True)
            rc, out = run_process([exe, "repack", str(src), "--output", str(dest),
                                   "--option", "layout=lords_of_shadow_ultimate",
                                   "--option", "archive_version=0x3",
                                   "--option", "compression_level=6"], root, timeout=PROCESS_TIMEOUT)
            return f"exit_code: {rc}\noutput: {rel(root,dest)}\n{out}"
    raise ValueError("Unsupported command or invalid arguments. Run: help")

def main():
    if not CONFIG.exists():
        raise SystemExit("Existing config not found: ~/.termux-bridge-github.json")
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    token = (cfg.get("token") or "").strip()
    if not token:
        raise SystemExit("GitHub token missing from local config")
    root = get_root(cfg)
    os.chmod(CONFIG, 0o600)
    state = json.loads(STATE.read_text()) if STATE.exists() else {"processed": []}
    processed = set(state.get("processed", []))
    print("Termux Bridge v2.13 ready. Restricted command runner; Ctrl+C to stop.", flush=True)
    marker = "```command\n"
    while True:
        try:
            # GitHub's Issues API returns newest-first by default. Fetch every
            # page, then execute owned [TERMUX] issues in ascending issue-number
            # order so queued commands run oldest-first.
            issues = []
            for page in range(1, 101):
                batch = request(
                    API + "/repos/" + REPO
                    + "/issues?state=open&per_page=100&page=" + str(page),
                    token
                )
                issues.extend(batch)
                if len(batch) < 100:
                    break
            else:
                raise RuntimeError(
                    "More than 10000 open issues; refusing unordered partial queue"
                )
            issues.sort(key=lambda item: int(item.get("number", 0)))
            for issue in issues:
                if "pull_request" in issue:
                    continue
                if issue.get("user", {}).get("login", "").lower() != OWNER.lower():
                    continue
                title = issue.get("title", "")
                if not title.startswith("[TERMUX] "):
                    continue
                number = issue["number"]
                if number in processed:
                    continue
                body = issue.get("body") or ""
                if marker not in body:
                    result = "ERROR: Put one supported command in a fenced code block labelled command."
                else:
                    command = body.split(marker, 1)[1].split("```", 1)[0].strip()
                    try:
                        result = "exit_code: 0\n" + execute(command, root, cfg, token)
                    except subprocess.TimeoutExpired:
                        result = "ERROR: command timed out; no shell was invoked."
                    except Exception as exc:
                        result = "ERROR: " + type(exc).__name__ + ": " + str(exc)
                comment = "### Termux Bridge v2 result\n\n```text\n" + result[:MAX_OUTPUT] + "\n```"
                request(API + f"/repos/{REPO}/issues/{number}/comments", token, "POST", {"body": comment})
                request(API + f"/repos/{REPO}/issues/{number}", token, "PATCH", {"state": "closed"})
                processed.add(number)
                state["processed"] = sorted(processed)[-1000:]
                STATE.write_text(json.dumps(state))
                if (command.startswith("github-delete-all-issues-except-1256 ")
                        and result.startswith("exit_code: 0\nRepository issue cleanup sections completed and verified.")):
                    node_id = issue.get("node_id")
                    if not node_id:
                        raise RuntimeError("Cleanup trigger has no GraphQL node ID")
                    mutation = (
                        "mutation { deleteIssue(input: { issueId: \"" + node_id + "\" }) "
                        "{ repository { id } } }"
                    )
                    response = request(API + "/graphql", token, "POST", {"query": mutation})
                    if response.get("errors") or not response.get("data", {}).get("deleteIssue"):
                        raise RuntimeError("Cleanup trigger deletion failed: " + json.dumps(response.get("errors") or response))
                    try:
                        request(API + f"/repos/{REPO}/issues/{number}", token)
                    except urllib.error.HTTPError as exc:
                        if exc.code not in (404, 410):
                            raise
                    else:
                        raise RuntimeError("Cleanup trigger still exists after deletion")
                    print("Final cleanup trigger #" + str(number) + " deleted and verified.", flush=True)
                print("Completed issue #" + str(number), flush=True)
        except KeyboardInterrupt:
            print("\nStopped.", flush=True)
            return
        except Exception as exc:
            print("Polling error:", type(exc).__name__, str(exc), flush=True)
        time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    main()
