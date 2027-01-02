#!/usr/bin/env python3
"""Termux Bridge v3: bounded project inspection and local APK analysis."""
import hashlib
import json
import os
import pathlib
import shlex
import socket
import ssl
import shutil
import subprocess
import struct
import zipfile
import xml.etree.ElementTree as ET
import sys
import time
import urllib.request
from datetime import datetime, timezone

REPO = "morotv82-gif/Termux-Bridge"
OWNER = "morotv82-gif"
API = "https://api.github.com"
CONFIG = pathlib.Path.home() / ".termux-bridge-github.json"
STATE = pathlib.Path.home() / ".termux-bridge-github-v3-state.json"
ALLOWED = {"pwd", "ls", "grep", "cat", "head", "tail", "wc", "stat", "sha256sum", "du", "file", "apk-inspect", "bridge-info", "netdiag"}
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
            lines.append(f"{kind} {st.st_size:>12} {name}")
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


def storage_file(value):
    """Resolve only an explicitly aliased shared-storage file; never follow child symlinks."""
    if not value.startswith("shared:/"):
        raise ValueError("المسار لازم يبدأ بـ shared:/Download/")
    relative = value[len("shared:/"):]
    parts = pathlib.PurePosixPath(relative).parts
    if not parts or parts[0] != "Download" or any(p in ("", ".", "..") for p in parts):
        raise ValueError("فحص APK مسموح فقط داخل Download")
    base_link = pathlib.Path.home() / "storage" / "shared"
    if not base_link.exists():
        raise ValueError("تخزين Android غير مربوط؛ شغّل termux-setup-storage وامنح الإذن")
    base = base_link.resolve(strict=True)
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("الروابط الرمزية غير مسموحة داخل مسار APK")
    target = current.resolve(strict=True)
    if target != base and base not in target.parents:
        raise ValueError("المسار خارج نطاق التخزين المسموح")
    if not target.is_file() or target.suffix.lower() != ".apk":
        raise ValueError("المسار لازم يكون ملف APK عادي")
    return target

def hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def copy_apk_to_workspace(source):
    if source.stat().st_size <= 0 or source.stat().st_size > 200 * 1024 * 1024:
        raise ValueError("حجم APK خارج الحد المسموح (1 byte إلى 200 MiB)")
    work = pathlib.Path.home() / "GameHub_Analysis"
    if work.is_symlink():
        raise ValueError("مجلد التحليل رابط رمزي؛ تم رفضه")
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not work.is_dir():
        raise ValueError("مسار التحليل ليس مجلداً عادياً")
    try:
        os.chmod(work, 0o700)
    except OSError:
        pass
    destination = work / "GameHub_7.0.2.apk"
    source_hash = hash_file(source)
    if destination.exists():
        if not destination.is_file() or destination.is_symlink():
            raise ValueError("وجهة النسخ موجودة وليست ملفاً عادياً؛ لم يتم تغييرها")
        existing_hash = hash_file(destination)
        if existing_hash != source_hash:
            raise ValueError("توجد نسخة سابقة مختلفة؛ لم يتم استبدالها")
        return destination, source_hash, "existing_verified"
    created = False
    try:
        with source.open("rb") as src, destination.open("xb") as dst:
            created = True
            shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        copied_hash = hash_file(destination)
        if copied_hash != source_hash:
            raise ValueError("فشل تحقق SHA-256 بعد النسخ")
        try:
            os.chmod(destination, 0o600)
        except OSError:
            pass
        return destination, source_hash, "copied_and_verified"
    except Exception:
        if created:
            try:
                destination.unlink()
            except OSError:
                pass
        raise

def _u8len(data, pos):
    first = data[pos]
    if first & 0x80:
        return ((first & 0x7f) << 8) | data[pos + 1], pos + 2
    return first, pos + 1

def _u16len(data, pos):
    first = struct.unpack_from("<H", data, pos)[0]
    if first & 0x8000:
        second = struct.unpack_from("<H", data, pos + 2)[0]
        return ((first & 0x7fff) << 16) | second, pos + 4
    return first, pos + 2

def parse_binary_manifest(data):
    """Small bounded AXML reader for package/version/SDK attributes."""
    result = {}
    strings = []
    pos = 8
    while pos + 8 <= len(data):
        chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, pos)
        if chunk_size < 8 or pos + chunk_size > len(data):
            break
        if chunk_type == 0x0001 and header_size >= 28:
            string_count, style_count, flags, strings_start, styles_start = struct.unpack_from("<IIIII", data, pos + 8)
            if string_count > 50000 or header_size + string_count * 4 > chunk_size:
                raise ValueError("Android string pool غير صالح")
            offsets = struct.unpack_from("<" + "I" * string_count, data, pos + header_size) if string_count else ()
            utf8 = bool(flags & 0x100)
            strings = []
            for off in offsets:
                q = pos + strings_start + off
                try:
                    if utf8:
                        _, q = _u8len(data, q)
                        byte_len, q = _u8len(data, q)
                        value = data[q:q + byte_len].decode("utf-8", "replace")
                    else:
                        char_len, q = _u16len(data, q)
                        value = data[q:q + char_len * 2].decode("utf-16le", "replace")
                    strings.append(value)
                except (IndexError, struct.error):
                    strings.append("")
        elif chunk_type == 0x0102 and strings and header_size >= 16 and chunk_size >= 36:
            name_idx = struct.unpack_from("<I", data, pos + 20)[0]
            element = strings[name_idx] if name_idx < len(strings) else ""
            attr_start, attr_size, attr_count = struct.unpack_from("<HHH", data, pos + 24)
            if attr_size < 20 or attr_count > 256:
                pos += chunk_size
                continue
            attrs_pos = pos + 16 + attr_start
            attrs = {}
            for index in range(attr_count):
                off = attrs_pos + index * attr_size
                if off + 20 > pos + chunk_size:
                    break
                ns_idx, attr_name_idx, raw_idx = struct.unpack_from("<III", data, off)
                value_size, res0, value_type, value_data = struct.unpack_from("<HBBI", data, off + 12)
                key = strings[attr_name_idx] if attr_name_idx < len(strings) else ""
                if raw_idx != 0xffffffff and raw_idx < len(strings):
                    value = strings[raw_idx]
                elif value_type == 3 and value_data < len(strings):
                    value = strings[value_data]
                elif value_type in (0x10, 0x11):
                    value = str(value_data)
                else:
                    value = ""
                attrs[key] = value
            if element == "manifest":
                result.update({k: attrs[k] for k in ("package", "versionCode", "versionName") if k in attrs})
            elif element == "uses-sdk":
                result.update({k: attrs[k] for k in ("minSdkVersion", "targetSdkVersion") if k in attrs})
        pos += chunk_size
    return result

def parse_manifest(data):
    if data.startswith(b"<?xml") or data.lstrip().startswith(b"<"):
        try:
            root = ET.fromstring(data)
            ns = "{http://schemas.android.com/apk/res/android}"
            out = {"package": root.attrib.get("package", "")}
            for key in ("versionCode", "versionName"):
                if ns + key in root.attrib:
                    out[key] = root.attrib[ns + key]
            for child in root:
                if child.tag.endswith("uses-sdk"):
                    for key in ("minSdkVersion", "targetSdkVersion"):
                        if ns + key in child.attrib:
                            out[key] = child.attrib[ns + key]
            return out
        except ET.ParseError:
            return {}
    return parse_binary_manifest(data)

def parse_elf(data):
    if len(data) < 52 or data[:4] != b"\x7fELF":
        return {"format": "not ELF"}
    elf_class, encoding = data[4], data[5]
    if elf_class not in (1, 2) or encoding not in (1, 2):
        return {"format": "unsupported ELF header"}
    endian = "<" if encoding == 1 else ">"
    machine = struct.unpack_from(endian + "H", data, 18)[0]
    if elf_class == 2:
        if len(data) < 64:
            return {"format": "truncated ELF64"}
        phoff = struct.unpack_from(endian + "Q", data, 32)[0]
        phentsize, phnum = struct.unpack_from(endian + "HH", data, 54)
        phfmt, dynfmt, dynsize = endian + "IIQQQQQQ", endian + "qQ", 16
    else:
        phoff = struct.unpack_from(endian + "I", data, 28)[0]
        phentsize, phnum = struct.unpack_from(endian + "HH", data, 42)
        phfmt, dynfmt, dynsize = endian + "IIIIIIII", endian + "iI", 8
    if phnum > 4096 or phentsize == 0 or phoff + phentsize * phnum > len(data):
        return {"format": "invalid program header table"}
    segments = []
    notes = []
    for i in range(phnum):
        off = phoff + i * phentsize
        vals = struct.unpack_from(phfmt, data, off)
        if elf_class == 2:
            p_type, p_offset, p_vaddr, p_filesz = vals[0], vals[2], vals[3], vals[5]
        else:
            p_type, p_offset, p_vaddr, p_filesz = vals[0], vals[1], vals[2], vals[4]
        if p_offset + p_filesz > len(data):
            continue
        if p_type == 1:
            segments.append((p_vaddr, p_offset, p_filesz))
        elif p_type == 2:
            dyn_off, dyn_len = p_offset, p_filesz
        elif p_type == 4:
            notes.append((p_offset, p_filesz))
    def vaddr_to_offset(addr):
        for vaddr, fileoff, filesz in segments:
            if vaddr <= addr < vaddr + filesz:
                return fileoff + addr - vaddr
        return None
    tags = []
    dyn_off = locals().get("dyn_off")
    dyn_len = locals().get("dyn_len", 0)
    if dyn_off is not None:
        for off in range(dyn_off, min(dyn_off + dyn_len, len(data)), dynsize):
            if off + dynsize > len(data):
                break
            tag, val = struct.unpack_from(dynfmt, data, off)
            if tag == 0:
                break
            tags.append((tag, val))
    strtab_addr = next((v for t, v in tags if t == 5), None)
    strtab_size = next((v for t, v in tags if t == 10), 0)
    strtab_off = vaddr_to_offset(strtab_addr) if strtab_addr is not None else None
    needed, soname = [], ""
    if strtab_off is not None and strtab_size and strtab_off + strtab_size <= len(data):
        table = data[strtab_off:strtab_off + strtab_size]
        for tag, value in tags:
            if tag in (1, 14) and value < len(table):
                end = table.find(b"\0", value)
                name = table[value:end if end >= 0 else len(table)].decode("utf-8", "replace")
                if tag == 1:
                    needed.append(name)
                else:
                    soname = name
    build_id = ""
    for note_off, note_len in notes:
        cursor, end = note_off, note_off + note_len
        while cursor + 12 <= end:
            namesz, descsz, note_type = struct.unpack_from(endian + "III", data, cursor)
            cursor += 12
            name = data[cursor:cursor + namesz]
            cursor += (namesz + 3) & ~3
            desc = data[cursor:cursor + descsz]
            cursor += (descsz + 3) & ~3
            if note_type == 3 and name.startswith(b"GNU"):
                build_id = desc.hex()
                break
        if build_id:
            break
    machine_names = {3: "x86", 8: "MIPS", 40: "ARM", 62: "x86_64", 183: "AArch64", 243: "RISC-V"}
    return {
        "class": "ELF64" if elf_class == 2 else "ELF32",
        "machine": machine_names.get(machine, "machine-" + str(machine)),
        "soname": soname or "(none)",
        "needed": needed,
        "build_id": build_id or "(none)"
    }

def cmd_apk_inspect(args):
    if len(args) != 1:
        raise ValueError("الصيغة: apk-inspect shared:/Download/filename.apk")
    source = storage_file(args[0])
    copied, apk_hash, copy_status = copy_apk_to_workspace(source)
    report = [
        "GameHub APK analysis",
        "copy_status: " + copy_status,
        "source_file: " + source.name,
        "size_bytes: " + str(copied.stat().st_size),
        "sha256: " + apk_hash,
    ]
    with zipfile.ZipFile(copied, "r") as archive:
        infos = archive.infolist()
        if len(infos) > 5000:
            raise ValueError("APK يحتوي عناصر أكثر من الحد الآمن")
        total_uncompressed = sum(x.file_size for x in infos)
        if total_uncompressed > 600 * 1024 * 1024:
            raise ValueError("الحجم غير المضغوط تجاوز حد الفحص")
        if any(x.file_size > 250 * 1024 * 1024 for x in infos):
            raise ValueError("عنصر داخل APK أكبر من الحد الآمن")
        bad = archive.testzip()
        if bad:
            raise ValueError("فشل سلامة ZIP عند العنصر: " + pathlib.PurePosixPath(bad).name)
        names = [x.filename for x in infos]
        manifest = {}
        try:
            manifest = parse_manifest(archive.read("AndroidManifest.xml"))
        except KeyError:
            report.append("manifest: missing")
        report.append("manifest: " + (", ".join(k + "=" + str(v) for k, v in manifest.items()) if manifest else "binary XML present; metadata parser returned no attributes"))
        dex = sorted(n for n in names if n == "classes.dex" or (n.startswith("classes") and n.endswith(".dex")))
        assets = [n for n in names if n.startswith("assets/")]
        signatures = [n for n in names if n.startswith("META-INF/")]
        libs = sorted(n for n in names if n.startswith("lib/") and n.endswith(".so"))
        report.extend(["dex_files: " + str(len(dex)), "asset_entries: " + str(len(assets)), "META-INF_entries: " + str(len(signatures)), "native_libraries: " + str(len(libs))])
        report.append("dex: " + (", ".join(dex[:30]) if dex else "(none)"))
        report.append("native_library_details:")
        for name in libs[:80]:
            info = archive.getinfo(name)
            digest = hashlib.sha256()
            elf_buffer = bytearray()
            elf_too_large = False
            with archive.open(info) as stream:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    if len(elf_buffer) + len(chunk) <= 64 * 1024 * 1024 and not elf_too_large:
                        elf_buffer.extend(chunk)
                    else:
                        elf_too_large = True
                        elf_buffer.clear()
            elf = parse_elf(bytes(elf_buffer)) if not elf_too_large else {"format": "ELF inspection skipped: library exceeds 64 MiB"}
            abi = name.split("/")[1] if len(name.split("/")) > 2 else "unknown"
            report.append(
                name + " | abi=" + abi + " | bytes=" + str(info.file_size) +
                " | sha256=" + digest.hexdigest() +
                " | " + str(elf.get("class", elf.get("format", "unknown"))) +
                " | " + str(elf.get("machine", "")) +
                " | soname=" + str(elf.get("soname", "")) +
                " | needed=" + ",".join(elf.get("needed", [])) +
                " | build_id=" + str(elf.get("build_id", ""))
            )
        if len(libs) > 80:
            report.append("native_libraries_omitted: " + str(len(libs) - 80))
        report.append("signature_entries: " + (", ".join(signatures[:30]) if signatures else "(none)"))
    text_report = "\n".join(report)
    report_path = pathlib.Path.home() / "GameHub_Analysis" / "analysis_report.txt"
    report_path.write_text(text_report + "\n", encoding="utf-8")
    try:
        os.chmod(report_path, 0o600)
    except OSError:
        pass
    return text_report[:MAX_OUTPUT] + ("\n(report truncated in public comment; full report saved locally)" if len(text_report) > MAX_OUTPUT else "\n(full report saved locally)")


def _read_proc_text(path, limit=65536):
    """Read only fixed, non-secret kernel network counters; never accept a user path."""
    try:
        with open(path, "r", encoding="ascii", errors="replace") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            return None
        return data
    except (OSError, UnicodeError):
        return None


def parse_default_route(text):
    if not text:
        return None
    lines = text.splitlines()
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 8:
            continue
        iface, destination, gateway, flags = fields[:4]
        try:
            is_default = int(destination, 16) == 0
            is_up = bool(int(flags, 16) & 1)
            gateway_ip = socket.inet_ntoa(struct.pack("<I", int(gateway, 16)))
        except (ValueError, OSError, struct.error):
            continue
        if is_default and is_up:
            return {"interface": iface, "gateway": gateway_ip}
    return None



def _route_from_ip_command():
    """Use only a fixed, read-only iproute2 query; never invoke a shell."""
    executable = shutil.which("ip")
    if not executable:
        for candidate in ("/system/bin/ip", "/system/xbin/ip"):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                executable = candidate
                break
    if not executable:
        return None
    try:
        completed = subprocess.run(
            [executable, "-4", "route", "show", "default"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
            check=False,
            shell=False,
        )
        if completed.returncode != 0:
            return None
        for line in completed.stdout.splitlines()[:4]:
            fields = line.split()
            gateway = None
            interface = None
            if "via" in fields:
                idx = fields.index("via")
                if idx + 1 < len(fields):
                    gateway = fields[idx + 1]
            if "dev" in fields:
                idx = fields.index("dev")
                if idx + 1 < len(fields):
                    interface = fields[idx + 1]
            if gateway and interface:
                socket.inet_aton(gateway)
                return {"gateway": gateway, "interface": interface}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _router_tcp_ports(gateway):
    """Probe only common router-management ports; never send credentials or modify settings."""
    results = {}
    for port in (80, 443, 8080, 8443):
        results[str(port)] = _tcp_probe(gateway, port=port, timeout=1.2)
    return results

def _dns_probe(server, timeout=2.0):
    """Send one bounded DNS A query and return only status and elapsed time."""
    transaction_id = int(time.monotonic_ns() & 0xffff)
    name = b"\x07example\x03com\x00"
    packet = struct.pack("!HHHHHH", transaction_id, 0x0100, 1, 0, 0, 0)
    packet += name + struct.pack("!HH", 1, 1)
    started = time.monotonic()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(packet, (server, 53))
            response, _ = sock.recvfrom(512)
        elapsed = (time.monotonic() - started) * 1000
        if len(response) < 12:
            return {"status": "invalid_response", "ms": round(elapsed, 1)}
        rid, flags = struct.unpack_from("!HH", response)
        if rid != transaction_id:
            return {"status": "mismatched_response", "ms": round(elapsed, 1)}
        rcode = flags & 0x000f
        return {"status": "ok" if rcode == 0 else "dns_rcode_" + str(rcode), "ms": round(elapsed, 1)}
    except (OSError, TimeoutError):
        return {"status": "timeout_or_unreachable", "ms": None}


def _tcp_probe(host, port=443, timeout=3.0):
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"status": "connected", "ms": round((time.monotonic() - started) * 1000, 1)}
    except OSError:
        return {"status": "failed_or_timeout", "ms": None}


def _wifi_signal():
    text = _read_proc_text("/proc/net/wireless", 8192)
    if not text:
        return {"status": "unavailable"}
    for line in text.splitlines()[2:]:
        fields = line.split()
        if len(fields) >= 4:
            try:
                quality = float(fields[2].rstrip("."))
                level = float(fields[3].rstrip("."))
                return {"status": "available", "link_quality": quality, "level_dbm": level}
            except ValueError:
                continue
    return {"status": "no_wireless_interface_reported"}


def _interface_counters(interface):
    text = _read_proc_text("/proc/net/dev", 16384)
    if not text:
        return {"status": "unavailable"}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, values = line.split(":", 1)
        if name.strip() != interface:
            continue
        fields = values.split()
        if len(fields) < 16:
            break
        try:
            return {
                "status": "available",
                "rx_bytes": int(fields[0]),
                "rx_packets": int(fields[1]),
                "rx_errors": int(fields[2]),
                "rx_dropped": int(fields[3]),
                "tx_bytes": int(fields[8]),
                "tx_packets": int(fields[9]),
                "tx_errors": int(fields[10]),
                "tx_dropped": int(fields[11]),
            }
        except ValueError:
            break
    return {"status": "interface_not_found"}


def cmd_netdiag():
    """Bounded, read-only Wi-Fi/Internet diagnostics; no identifiers are reported."""
    route_text = _read_proc_text("/proc/net/route", 16384)
    route = parse_default_route(route_text)
    route_source = "proc_net_route" if route else "unavailable"
    if not route:
        route = _route_from_ip_command()
        if route:
            route_source = "ip_route_fixed_query"
    lines = ["Termux Bridge network diagnostics v2", "privacy: local IP, gateway IP, SSID, BSSID, MAC and interface name are not reported", "route_source: " + route_source]
    if route:
        iface = route["interface"]
        lines.extend(["default_route: present", "interface_type: " + ("wifi" if iface.startswith(("wlan", "wifi")) else "other")])
        wifi = _wifi_signal()
        lines.append("wifi_signal: " + json.dumps(wifi, ensure_ascii=True, sort_keys=True))
        counters = _interface_counters(iface)
        lines.append("interface_counters: " + json.dumps(counters, ensure_ascii=True, sort_keys=True))
        gateway_dns = _dns_probe(route["gateway"])
        lines.append("router_dns_probe: " + json.dumps(gateway_dns, ensure_ascii=True, sort_keys=True))
        router_ports = _router_tcp_ports(route["gateway"])
        lines.append("router_tcp_ports: " + json.dumps(router_ports, ensure_ascii=True, sort_keys=True))
    else:
        lines.extend(["default_route: unavailable", "wifi_signal: " + json.dumps(_wifi_signal(), sort_keys=True)])
        gateway_dns = {"status": "skipped_no_default_route"}
        lines.append("router_dns_probe: " + json.dumps(gateway_dns, sort_keys=True))
        lines.append("router_tcp_ports: {\"status\": \"skipped_no_default_route\"}")

    for label, server in (("cloudflare_dns", "1.1.1.1"), ("google_dns", "8.8.8.8")):
        samples = [_dns_probe(server) for _ in range(3)]
        lines.append(label + ": " + json.dumps(samples, ensure_ascii=True, sort_keys=True))

    for label, host in (("cloudflare_tcp", "1.1.1.1"), ("google_tcp", "8.8.8.8")):
        samples = [_tcp_probe(host) for _ in range(3)]
        lines.append(label + ": " + json.dumps(samples, ensure_ascii=True, sort_keys=True))

    started = time.monotonic()
    download = {"status": "not_started"}
    try:
        request_obj = urllib.request.Request(
            "https://speed.cloudflare.com/__down?bytes=524288",
            headers={"User-Agent": "Termux-Bridge-NetDiag/1.0", "Accept": "*/*"},
            method="GET",
        )
        context = ssl.create_default_context()
        with urllib.request.urlopen(request_obj, timeout=15, context=context) as response:
            received = 0
            while received < 524288:
                chunk = response.read(min(65536, 524288 - received))
                if not chunk:
                    break
                received += len(chunk)
        elapsed = max(time.monotonic() - started, 0.001)
        download = {
            "status": "ok" if received else "empty_response",
            "bytes": received,
            "seconds": round(elapsed, 2),
            "mbps": round((received * 8 / elapsed) / 1_000_000, 2) if received else None,
        }
    except Exception as exc:
        download = {"status": "failed", "error_type": type(exc).__name__}
    lines.append("https_download_test_512KiB: " + json.dumps(download, ensure_ascii=True, sort_keys=True))
    lines.append("limitations: router TCP checks only test ports 80/443/8080/8443 without login; TCP/DNS probes are not ICMP ping; run netdiag during a dropout for comparison")
    return "\n".join(lines)


def cmd_bridge_info():
    return "Termux Bridge v3.2\\ncommands: existing read-only project commands, bridge-info, apk-inspect, netdiag\\nnetdiag: bounded router route/port probes; fixed ip route query only, no shell\\napk-inspect: copies one APK from shared:/Download into private ~/GameHub_Analysis, verifies SHA-256, then inspects ZIP/manifest/DEX/native ELF metadata. No shell execution; no APK upload."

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
    if exe == "netdiag":
        if rest:
            raise ValueError("netdiag ما يقبل معاملات")
        output = cmd_netdiag()
    elif exe == "apk-inspect":
        output = cmd_apk_inspect(rest)
    elif exe == "bridge-info":
        if rest:
            raise ValueError("bridge-info ما يقبل معاملات")
        output = cmd_bridge_info()
    elif exe == "pwd":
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
    if STATE.exists():
        state = json.loads(STATE.read_text())
        processed = set(state.get("processed", []))
    else:
        # Bootstrap: do not replay old public issues when v3 is first installed.
        existing = request(API + "/repos/" + REPO + "/issues?state=open&per_page=100", token)
        processed = {item["number"] for item in existing if "pull_request" not in item}
        state = {"processed": sorted(processed)}
        STATE.write_text(json.dumps(state))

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
                comment = "### Termux Bridge result\n\n" + chr(96)*3 + "text\n" + result[:MAX_OUTPUT] + "\n" + chr(96)*3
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
