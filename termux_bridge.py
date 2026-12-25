#!/usr/bin/env python3
"""Termux Bridge worker: bounded, read-only GitHub issue runner."""
import json
import os
import pathlib
import resource
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = "morotv82-gif/Termux-Bridge"
OWNER = "morotv82-gif"
API = "https://api.github.com"
CONFIG = pathlib.Path.home() / ".termux-bridge-github.json"
STATE = pathlib.Path.home() / ".termux-bridge-github-state.json"
MAX_OUTPUT = 10000
MAX_ARGS = 12
POLL_SECONDS = 30
COMMANDS = {"pwd", "ls", "find", "grep", "cat", "head", "tail", "wc", "stat", "sha256sum", "du", "file"}
SHELL_TOKENS = (";", "&&", "||", "|", ">", "<", "$(", "`", "\n", "\r")

def request(url, token, method="GET", data=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Termux-Bridge",
        "Authorization": "Bearer " + token,
    }
    body = json.dumps(data).encode("utf-8") if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as response:
        raw = response.read(2_000_000)
        return json.loads(raw.decode("utf-8")) if raw else {}

def safe_path(root, value):
    p = pathlib.Path(value or ".")
    if p.is_absolute():
        raise ValueError("المسار المطلق مرفوض")
    target = (root / p).resolve(strict=True)
    if target != root and root not in target.parents:
        raise ValueError("المسار خارج مجلد المشروع")
    return target

def parse_command(command, root):
    if len(command) > 1000 or any(token in command for token in SHELL_TOKENS):
        raise ValueError("صيغة الأمر مرفوضة: لا يُسمح بالربط أو الأنابيب أو إعادة التوجيه")
    args = shlex.split(command)
    if not args or len(args) > MAX_ARGS:
        raise ValueError("الأمر فارغ أو يحتوي معاملات كثيرة")
    exe, rest = args[0], args[1:]
    if exe not in COMMANDS:
        raise ValueError("الأمر غير مسموح. المسموح: " + ", ".join(sorted(COMMANDS)))

    clean = [exe]
    paths = []
    if exe == "pwd":
        if rest: raise ValueError("pwd لا يقبل معاملات")
        return clean

    if exe == "ls":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            flag = rest[i]
            if not flag.startswith("-") or any(c not in "lah" for c in flag[1:]):
                raise ValueError("خيارات ls المسموحة فقط: -l -a -h")
            clean.append(flag); i += 1
        paths = rest[i:] or ["."]
    elif exe == "find":
        if len(rest) > 1:
            raise ValueError("find يقبل مساراً واحداً فقط؛ خيارات find معطلة")
        paths = rest or ["."]
    elif exe == "grep":
        if len(rest) < 2:
            raise ValueError("الاستخدام: grep PATTERN PATH")
        if rest[0].startswith("-"):
            raise ValueError("خيارات grep معطلة")
        clean.append(rest[0]); paths = rest[1:]
    elif exe in ("head", "tail"):
        if len(rest) == 2 and rest[0] == "-n" and rest[1].isdigit():
            n = int(rest[1])
            if not 1 <= n <= 500: raise ValueError("الحد المسموح 1 إلى 500 سطر")
            clean += ["-n", str(n)]
            paths = []
        elif len(rest) == 1 and not rest[0].startswith("-"):
            paths = rest
        elif len(rest) == 3 and rest[0] == "-n" and rest[1].isdigit() and not rest[2].startswith("-"):
            n = int(rest[1])
            if not 1 <= n <= 500: raise ValueError("الحد المسموح 1 إلى 500 سطر")
            clean += ["-n", str(n)]; paths = [rest[2]]
        else:
            raise ValueError("صيغة head/tail غير مسموحة")
    elif exe == "wc":
        if rest and any(x.startswith("-") for x in rest):
            raise ValueError("خيارات wc معطلة")
        paths = rest or ["."]
    else:
        if not rest or any(x.startswith("-") for x in rest):
            raise ValueError("المعاملات أو الخيارات غير مسموحة لهذا الأمر")
        paths = rest

    if len(paths) > 8:
        raise ValueError("عدد المسارات أكبر من الحد المسموح")
    for value in paths:
        target = safe_path(root, value)
        clean.append(str(target))
    return clean

def limit_output_file():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))

def run_command(command, root):
    clean = parse_command(command, root)
    # Enforce the cap in the child process so the temporary file cannot grow unbounded.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(clean, cwd=str(root), stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT,
                                env={"PATH": os.environ.get("PATH", "/system/bin:/system/xbin")},
                                preexec_fn=limit_output_file)
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise ValueError("انتهت مهلة الأمر (30 ثانية)")
        size = output.tell()
        output.seek(max(0, size - MAX_OUTPUT))
        data = output.read(MAX_OUTPUT).decode("utf-8", "replace")
    prefix = "تم بلوغ حد المخرجات؛ عُرض الحد الأقصى فقط.\n" if size >= MAX_OUTPUT else ""
    return "exit_code: " + str(code) + "\n" + prefix + (data or "(بدون مخرجات)")

def save_state(state):
    fd, name = tempfile.mkstemp(prefix="termux-bridge-state-", dir=str(STATE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, STATE)
    finally:
        try: os.unlink(name)
        except FileNotFoundError: pass

def main():
    if not CONFIG.exists():
        print("إعداد الجسر غير موجود:", CONFIG)
        sys.exit(2)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    token = str(cfg.get("token", "")).strip()
    if not token:
        raise SystemExit("رمز GitHub غير موجود في ملف الإعداد المحلي.")
    root = pathlib.Path(os.path.expanduser(cfg["root"])).resolve()
    if not root.is_dir():
        raise SystemExit("مجلد المشروع غير موجود.")
    try: os.chmod(CONFIG, 0o600)
    except OSError: pass
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"processed": []}
    processed = set(state.get("processed", []))
    print("Termux Bridge worker started. Local project root is configured.", flush=True)
    marker = "```command\n"
    while True:
        try:
            issues = request(API + "/repos/" + REPO + "/issues?state=open&per_page=100", token)
            for issue in issues:
                if "pull_request" in issue or issue.get("user", {}).get("login", "").lower() != OWNER:
                    continue
                if not issue.get("title", "").startswith("[TERMUX] "):
                    continue
                number = issue["number"]
                if number in processed:
                    continue
                body = issue.get("body") or ""
                if marker not in body:
                    result = "صيغة المهمة غير صحيحة. ضع أمراً واحداً داخل code block لغته command."
                else:
                    command = body.split(marker, 1)[1].split("```", 1)[0].strip()
                    try: result = run_command(command, root)
                    except Exception as exc: result = "ERROR: " + str(exc)
                comment = "### Termux Bridge result\n\n" + "```text\n" + result[:MAX_OUTPUT] + "\n```"
                request(API + "/repos/" + REPO + "/issues/" + str(number) + "/comments", token, "POST", {"body": comment})
                request(API + "/repos/" + REPO + "/issues/" + str(number), token, "PATCH", {"state": "closed"})
                processed.add(number)
                state["processed"] = sorted(processed)[-500:]
                save_state(state)
                print("Completed issue #" + str(number), flush=True)
        except KeyboardInterrupt:
            print("\nStopped.", flush=True)
            return
        except Exception as exc:
            print("Poll error:", str(exc)[:300], flush=True)
        time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    main()
