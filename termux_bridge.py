#!/usr/bin/env python3
"""Termux Bridge worker: polls GitHub issues and runs a read-only command set."""
import json, os, pathlib, shlex, subprocess, sys, time, urllib.request

REPO = "morotv82-gif/Termux-Bridge"
OWNER = "morotv82-gif"
API = "https://api.github.com"
CONFIG = pathlib.Path.home() / ".termux-bridge-github.json"
STATE = pathlib.Path.home() / ".termux-bridge-github-state.json"
ALLOWED = {"pwd", "ls", "find", "grep", "cat", "head", "tail", "wc", "stat", "sha256sum", "du", "file"}
MAX_OUTPUT = 10000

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
    p = pathlib.Path(value or ".")
    if p.is_absolute():
        raise ValueError("المسار لازم يكون نسبي داخل مجلد المشروع")
    target = (root / p).resolve()
    if target != root and root not in target.parents:
        raise ValueError("ممنوع الخروج من مجلد المشروع")
    if not target.exists():
        raise ValueError("المسار غير موجود")
    return target

def run_command(command, root):
    args = shlex.split(command)
    if not args:
        raise ValueError("الأمر فارغ")
    exe = args[0]
    if exe not in ALLOWED:
        raise ValueError("الأمر غير مسموح. المسموح: " + ", ".join(sorted(ALLOWED)))
    if any(x in command for x in (";", "&&", "||", "|", ">", "<", "$(", "\n", "\r")):
        raise ValueError("الأنابيب والربط وإعادة التوجيه غير مسموحة")
    clean = [exe]
    for arg in args[1:]:
        if arg.startswith("-"):
            if "/" in arg or "\\" in arg or ".." in arg:
                raise ValueError("خيار غير مسموح")
            clean.append(arg)
            continue
        if exe == "grep" and len(clean) == 1:
            clean.append(arg)
            continue
        if exe in ("head", "tail", "wc", "stat", "sha256sum", "file", "du", "ls", "find", "cat", "grep"):
            clean.append(str(safe_path(root, arg)))
        else:
            clean.append(arg)
    result = subprocess.run(clean, cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, timeout=30,
                            env={"PATH": os.environ.get("PATH", "")})
    return "exit_code: " + str(result.returncode) + "\n" + (result.stdout[-MAX_OUTPUT:] or "(بدون مخرجات)")

def main():
    if not CONFIG.exists():
        print("أنشئ ملف الإعداد المحلي:", CONFIG)
        print('{"token":"GITHUB_TOKEN","root":"~/storage/shared/Download/CastlevaniaLoS"}')
        sys.exit(2)
    cfg = json.loads(CONFIG.read_text())
    token = cfg["token"].strip()
    root = pathlib.Path(os.path.expanduser(cfg["root"])).resolve()
    if not root.is_dir():
        raise SystemExit("مجلد المشروع غير موجود: " + str(root))
    try:
        os.chmod(CONFIG, 0o600)
    except OSError:
        pass
    state = json.loads(STATE.read_text()) if STATE.exists() else {"processed": []}
    processed = set(state.get("processed", []))
    print("Termux Bridge GitHub worker — root:", root, flush=True)
    marker = chr(96) * 3 + "command\n"
    while True:
        try:
            issues = request(API + "/repos/" + REPO + "/issues?state=open&per_page=100")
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
                    result = "صيغة المهمة غير صحيحة. ضع الأمر داخل code block لغته command."
                else:
                    command = body.split(marker, 1)[1].split(chr(96) * 3, 1)[0].strip()
                    try:
                        result = run_command(command, root)
                    except Exception as exc:
                        result = "ERROR: " + str(exc)
                comment = "### Termux Bridge result\n\nRoot: " + str(root) + "\n\n" + chr(96)*3 + "text\n" + result[:MAX_OUTPUT] + "\n" + chr(96)*3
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
            print("Poll error:", exc, flush=True)
        time.sleep(12)

if __name__ == "__main__":
    main()
