#!/usr/bin/env python3
"""Termux Bridge: bounded, read-only project inspection via GitHub issues."""
import hashlib
import json
import os
import pathlib
import shlex
import sys
import time
import urllib.request
from datetime import datetime, timezone

REPO = "morotv82-gif/Termux-Bridge"
OWNER = "morotv82-gif"
API = "https://api.github.com"
CONFIG = pathlib.Path.home() / ".termux-bridge-github.json"
STATE = pathlib.Path.home() / ".termux-bridge-github-state.json"
ALLOWED = {"pwd", "ls", "grep", "cat", "head", "tail", "wc", "stat", "sha256sum", "du", "file"}
MAX_OUTPUT = 10000
MAX_TEXT_FILE = 2 * 1024 * 1024
MAX_GREP_FILE = 8 * 1024 * 1024

def request(url, token=None, method="GET", data=None):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Termux-Bridge"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = json.dumps(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as response:
        raw = response.read()
        return json.loads(raw.decode()) if raw else {}

def safe_path(root, value):
    if not value or "\x00" in value:
        raise ValueError("مسار غير صالح")
    p = pathlib.Path(value)
    if p.is_absolute():
        raise ValueError("المسار لازم يكون نسبي داخل مجلد المشروع")
    try:
        target = (root / p).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("المسار غير موجود أو غير قابل للوصول")
    if target != root and root not in target.parents:
        raise ValueError("ممنوع الخروج من مجلد المشروع، بما في ذلك الروابط الرمزية")
    return target

def rel_name(root, path):
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = "."
    return rel or "."

def read_text(path, limit=MAX_TEXT_FILE):
    if not path.is_file():
        raise ValueError("المسار مو ملف")
    if path.stat().st_size > limit:
        raise ValueError("الملف أكبر من حد القراءة الآمن")
    data = path.read_bytes()
    if b"\x00" in data[:4096]:
        raise ValueError("الملف ثنائي؛ عرض النص غير متاح")
    return data.decode("utf-8", errors="replace")

def size_text(size):
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024

def cmd_ls(root, args):
    options = [a for a in args if a.startswith("-")]
    paths = [a for a in args if not a.startswith("-")]
    allowed = {"-l", "-a", "-h", "-la", "-al", "-lah", "-alh", "-hl", "-lh"}
    if any(opt not in allowed for opt in options) or len(paths) > 1:
        raise ValueError("خيار أو صيغة ls غير مسموحة")
    show_all = any("a" in opt for opt in options)
    long_format = any("l" in opt for opt in options)
    human_size = any("h" in opt for opt in options)
    target = safe_path(root, paths[0] if paths else ".")
    entries = [target] if target.is_file() else sorted(target.iterdir(), key=lambda p: p.name.casefold())
    lines = []
    for item in entries:
        if not show_all and item.name.startswith("."):
            continue
        name = json.dumps(item.name + ("/" if item.is_dir() else ""), ensure_ascii=False)
        if long_format:
            st = item.lstat()
            kind = "d" if item.is_dir() else ("l" if item.is_symlink() else "-")
            if human_size:
                value = float(st.st_size)
                for unit in ("B", "K", "M", "G", "T"):
                    if value < 1024 or unit == "T":
                        size_str = f"{int(value)}{unit}" if unit == "B" else f"{value:.1f}{unit}"
                        break
                    value /= 1024
            else:
                size_str = str(st.st_size)
            lines.append(f"{kind} {size_str:>12} {name}")
        else:
            lines.append(name)
    return "\n".join(lines) if lines else "(المجلد فارغ أو ما بيه عناصر ظاهرة)"

def cmd_grep(root, args):
    if args and args[0] == "-n":
        numbered, args = True, args[1:]
    else:
        numbered = False
    if len(args) != 2 or not args[0] or args[0].startswith("-"):
        raise ValueError("الصيغة: grep [-n] PATTERN FILE")
    pattern, file_arg = args
    path = safe_path(root, file_arg)
    if path.stat().st_size > MAX_GREP_FILE:
        raise ValueError("الملف أكبر من حد البحث الآمن")
    found = []
    for number, line in enumerate(read_text(path, MAX_GREP_FILE).splitlines(), 1):
        if pattern in line:
            prefix = f"{rel_name(root, path)}:{number}:" if numbered else f"{rel_name(root, path)}:"
            found.append(prefix + line)
            if sum(map(len, found)) >= MAX_OUTPUT:
                break
    return "\n".join(found) if found else "ماكو تطابق"

def cmd_cat(root, args):
    if not 1 <= len(args) <= 5 or any(a.startswith("-") for a in args):
        raise ValueError("الصيغة: cat FILE [FILE ...] — بحد أقصى 5 ملفات")
    return "\n".join(f"--- {rel_name(root, p := safe_path(root, a))} ---\n{read_text(p)}" for a in args)

def cmd_lines(root, args, tail=False):
    count = 10
    if args and args[0] == "-n":
        if len(args) != 3 or not args[1].isdigit():
            raise ValueError("الصيغة: head|tail [-n 1..200] FILE")
        count, args = int(args[1]), args[2:]
    if len(args) != 1 or not 1 <= count <= 200:
        raise ValueError("الصيغة: head|tail [-n 1..200] FILE")
    lines = read_text(safe_path(root, args[0])).splitlines()
    return "\n".join(lines[-count:] if tail else lines[:count])

def cmd_wc(root, args):
    if len(args) != 1 or args[0].startswith("-"):
        raise ValueError("الصيغة: wc FILE")
    path = safe_path(root, args[0])
    data = read_text(path, MAX_GREP_FILE)
    return f"lines: {len(data.splitlines())}\nwords: {len(data.split())}\nbytes: {path.stat().st_size}\nfile: {rel_name(root, path)}"

def cmd_stat(root, args):
    if not 1 <= len(args) <= 10 or any(a.startswith("-") for a in args):
        raise ValueError("الصيغة: stat PATH [PATH ...]")
    out = []
    for arg in args:
        path = safe_path(root, arg)
        st = path.stat()
        kind = "directory" if path.is_dir() else "file"
        modified = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
        out.append(f"{rel_name(root, path)}\ntype: {kind}\nsize: {st.st_size} bytes\nmodified_utc: {modified}")
    return "\n\n".join(out)

def cmd_sha256(root, args):
    if not 1 <= len(args) <= 10 or any(a.startswith("-") for a in args):
        raise ValueError("الصيغة: sha256sum FILE [FILE ...]")
    out = []
    for arg in args:
        path = safe_path(root, arg)
        if not path.is_file():
            raise ValueError("sha256sum يحتاج ملفاً")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        out.append(f"{digest.hexdigest()}  {rel_name(root, path)}")
    return "\n".join(out)

def cmd_du(root, args):
    if len(args) > 1 or (args and args[0].startswith("-")):
        raise ValueError("الصيغة: du [PATH]")
    target = safe_path(root, args[0] if args else ".")
    total = 0
    seen = 0
    if target.is_file():
        total = target.stat().st_size
    else:
        for current, dirs, files in os.walk(target, followlinks=False):
            dirs[:] = [d for d in dirs if not pathlib.Path(current, d).is_symlink()]
            for name in files:
                p = pathlib.Path(current, name)
                try:
                    if not p.is_symlink():
                        total += p.stat().st_size
                except OSError:
                    pass
                seen += 1
                if seen > 100000:
                    raise ValueError("عدد الملفات تجاوز حد الفحص الآمن")
    return f"{size_text(total)} ({total} bytes)  {rel_name(root, target)}"

def cmd_file(root, args):
    if not 1 <= len(args) <= 10 or any(a.startswith("-") for a in args):
        raise ValueError("الصيغة: file PATH [PATH ...]")
    out = []
    for arg in args:
        path = safe_path(root, arg)
        if path.is_dir():
            kind = "directory"
        else:
            with path.open("rb") as handle:
                head = handle.read(32)
            if head.startswith(b"MZ"):
                kind = "DOS/Windows executable"
            elif head.startswith(b"BFPK"):
                kind = "BFPK archive/data"
            elif head.startswith(b"PK\x03\x04"):
                kind = "ZIP archive"
            elif head.startswith(b"\x7fELF"):
                kind = "ELF executable"
            elif b"\x00" in head:
                kind = "binary data"
            else:
                kind = "text or unknown data"
        out.append(f"{rel_name(root, path)}: {kind}")
    return "\n".join(out)

def run_command(command, root):
    if any(ch in command for ch in (";", "&", "|", ">", "<", "$", "\n", "\r", "\x00")):
        raise ValueError("الرموز المركبة وإعادة التوجيه غير مسموحة")
    try:
        args = shlex.split(command)
    except ValueError:
        raise ValueError("صيغة الأمر غير صحيحة")
    if not args:
        raise ValueError("الأمر فارغ")
    exe, rest = args[0], args[1:]
    if exe not in ALLOWED:
        raise ValueError("الأمر غير مسموح. المسموح: " + ", ".join(sorted(ALLOWED)))
    if exe == "pwd":
        if rest:
            raise ValueError("pwd ما يقبل معاملات")
        output = "project root (local path hidden)"
    elif exe == "ls":
        output = cmd_ls(root, rest)
    elif exe == "grep":
        output = cmd_grep(root, rest)
    elif exe == "cat":
        output = cmd_cat(root, rest)
    elif exe == "head":
        output = cmd_lines(root, rest)
    elif exe == "tail":
        output = cmd_lines(root, rest, True)
    elif exe == "wc":
        output = cmd_wc(root, rest)
    elif exe == "stat":
        output = cmd_stat(root, rest)
    elif exe == "sha256sum":
        output = cmd_sha256(root, rest)
    elif exe == "du":
        output = cmd_du(root, rest)
    else:
        output = cmd_file(root, rest)
    return "exit_code: 0\n" + (output[-MAX_OUTPUT:] or "(بدون مخرجات)")

def main():
    if not CONFIG.exists():
        print("أنشئ ملف الإعداد المحلي:", CONFIG)
        print('{"token":"GITHUB_TOKEN","root":"~/storage/shared/Download/CastlevaniaLoS"}')
        sys.exit(2)
    cfg = json.loads(CONFIG.read_text())
    token = cfg["token"].strip()
    root = pathlib.Path(os.path.expanduser(cfg["root"])).resolve()
    if not root.is_dir():
        raise SystemExit("مجلد المشروع غير موجود")
    try:
        os.chmod(CONFIG, 0o600)
    except OSError:
        pass
    state = json.loads(STATE.read_text()) if STATE.exists() else {"processed": []}
    processed = set(state.get("processed", []))
    print("Termux Bridge GitHub worker — project root ready (path hidden)", flush=True)
    marker = chr(96) * 3 + "command\n"
    while True:
        try:
            issues = request(API + "/repos/" + REPO + "/issues?state=open&per_page=100", token)
            for issue in issues:
                if "pull_request" in issue:
                    continue
                if issue.get("user", {}).get("login", "").lower() != OWNER.lower():
                    continue
                if not issue.get("title", "").startswith("[TERMUX] "):
                    continue
                number = issue["number"]
                if number in processed:
                    continue
                body = issue.get("body") or ""
                if marker not in body:
                    result = "ERROR: صيغة المهمة غير صحيحة. ضع الأمر داخل code block لغته command."
                else:
                    command = body.split(marker, 1)[1].split(chr(96) * 3, 1)[0].strip()
                    try:
                        result = run_command(command, root)
                    except ValueError as exc:
                        result = "ERROR: " + str(exc)
                    except Exception:
                        result = "ERROR: تعذر تنفيذ الفحص؛ تفاصيل النظام مخفية."
                comment = "### Termux Bridge result\n\n" + chr(96)*3 + "text\n" + result[-MAX_OUTPUT:] + "\n" + chr(96)*3
                request(API + "/repos/" + REPO + "/issues/" + str(number) + "/comments", token, "POST", {"body": comment})
                request(API + "/repos/" + REPO + "/issues/" + str(number), token, "PATCH", {"state": "closed"})
                processed.add(number)
                state["processed"] = sorted(processed)[-500:]
                STATE.write_text(json.dumps(state))
                print("Completed issue #" + str(number), flush=True)
        except KeyboardInterrupt:
            print("\nStopped.")
            return
        except Exception as exc:
            print("Poll error:", type(exc).__name__, flush=True)
        time.sleep(12)

if __name__ == "__main__":
    main()
