"""Lightweight source-code context from an uploaded repository zip.

Reads files in memory (nothing is extracted to disk, no code is executed) and extracts
routes, form fields and validation hints for common frameworks. This gives the test
generator code-level context; deep static analysis is a later-phase capability.
"""
from __future__ import annotations

import io
import re
import zipfile

MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_FILES = 20000
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_UNCOMPRESSED = 400 * 1024 * 1024
CODE_EXT = (".py", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".rb", ".php", ".java", ".kt", ".cs", ".go",
            ".html", ".htm", ".erb", ".jinja", ".j2", ".twig", ".blade.php", ".cshtml")
SKIP_DIRS = ("node_modules/", ".git/", "dist/", "build/", ".next/", "vendor/", "__pycache__/", "venv/", ".venv/", "target/")

ROUTE_PATTERNS = [
    ("express", re.compile(r"\b(?:app|router)\.(get|post|put|patch|delete)\(\s*['\"`]([^'\"`]+)['\"`]")),
    ("flask", re.compile(r"@\w+\.route\(\s*['\"]([^'\"]+)['\"](?:.*?methods\s*=\s*\[([^\]]+)\])?")),
    ("fastapi", re.compile(r"@\w+\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")),
    ("django", re.compile(r"\b(?:re_)?path\(\s*r?['\"]([^'\"]*)['\"]")),
    ("react-router", re.compile(r"<Route[^>]*\bpath\s*=\s*['\"{]+([^'\"}]+)")),
    ("rails", re.compile(r"^\s*(get|post|put|patch|delete)\s+['\"]([^'\"]+)['\"]", re.M)),
    ("laravel", re.compile(r"Route::(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")),
    ("spring", re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:value\s*=\s*)?['\"]([^'\"]+)['\"]")),
]
INPUT_RE = re.compile(r"<(input|textarea|select)\b([^>]*)>", re.I)
ATTR_RE = re.compile(r"(\w[\w-]*)\s*=\s*[\"'{]([^\"'}]*)[\"'}]")
VALIDATION_HINT = re.compile(r"(required|minlength|maxlength|pattern|min=|max=|\.min\(|\.max\(|\.email\(|isEmail|validators?\.|@NotBlank|@Size|@Email|validates?\s)", re.I)


class ZipRejected(Exception):
    pass


def analyze_zip(data: bytes) -> dict:
    if len(data) > MAX_ZIP_BYTES:
        raise ZipRejected("Archive exceeds 100 MB limit")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ZipRejected("Not a valid zip archive") from exc
    infos = zf.infolist()
    if len(infos) > MAX_FILES:
        raise ZipRejected("Archive contains too many files")
    if sum(i.file_size for i in infos) > MAX_TOTAL_UNCOMPRESSED:
        raise ZipRejected("Archive expands beyond the allowed size (possible zip bomb)")
    routes: list[dict] = []
    forms: list[dict] = []
    hints: list[dict] = []
    frameworks: set[str] = set()
    files_scanned = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        if info.is_dir() or name.startswith("/") or ".." in name.split("/") or any(d in name for d in SKIP_DIRS):
            continue
        low = name.lower()
        if low.endswith(("package.json", "requirements.txt", "pyproject.toml", "gemfile", "composer.json", "pom.xml")):
            try:
                txt = zf.read(info)[:MAX_FILE_BYTES].decode("utf-8", errors="ignore").lower()
            except Exception:
                continue
            for fw in ("next", "react", "vue", "angular", "express", "django", "flask", "fastapi", "rails", "laravel", "spring"):
                if f'"{fw}' in txt or f"{fw}" in txt.split():
                    frameworks.add(fw)
        if not low.endswith(CODE_EXT) or info.file_size > MAX_FILE_BYTES:
            continue
        files_scanned += 1
        text = zf.read(info).decode("utf-8", errors="ignore")
        # Next.js / file-system routing
        m = re.match(r"(?:.*/)?(?:src/)?(pages|app)/(.+?)(?:/page|/index)?\.(?:jsx?|tsx?)$", name)
        if m and not re.search(r"(^|/)_(app|document)|/api/|layout\.|loading\.|error\.", name):
            route = "/" + re.sub(r"\[([^\]]+)\]", r"{\1}", m.group(2)).replace("index", "").strip("/")
            routes.append({"framework": "nextjs", "method": "GET", "path": route or "/", "file": name})
            frameworks.add("next")
        for fw, pat in ROUTE_PATTERNS:
            for rm in pat.finditer(text):
                g = rm.groups()
                if fw in ("flask",):
                    path, methods = g[0], (g[1] or "GET").replace("'", "").replace('"', "")
                elif fw in ("django", "react-router"):
                    path, methods = g[0], "GET"
                else:
                    methods, path = g[0].upper(), g[1]
                routes.append({"framework": fw, "method": methods.upper(), "path": path if path.startswith("/") else "/" + path,
                               "file": name})
                frameworks.add(fw)
        for im in INPUT_RE.finditer(text):
            attrs = {k.lower(): v for k, v in ATTR_RE.findall(im.group(2))}
            if attrs.get("type") in ("hidden", "submit", "button"):
                continue
            fld = {"file": name, "tag": im.group(1).lower(), "name": attrs.get("name") or attrs.get("id", ""),
                   "type": attrs.get("type", "text")}
            for k in ("required", "minlength", "maxlength", "pattern", "min", "max"):
                if k in attrs or re.search(rf"\b{k}\b", im.group(2), re.I):
                    fld[k] = attrs.get(k, True)
            forms.append(fld)
        for line_no, line in enumerate(text.splitlines(), 1):
            if VALIDATION_HINT.search(line) and len(hints) < 300 and not INPUT_RE.search(line):
                hints.append({"file": name, "line": line_no, "code": line.strip()[:200]})
    seen = set()
    uniq_routes = []
    for r in routes:
        k = (r["method"], r["path"])
        if k not in seen:
            seen.add(k)
            uniq_routes.append(r)
    items = [{"ref": f"CODE-R{i + 1:03d}", "type": "code_route", "text": f"{r['method']} {r['path']} ({r['framework']}, {r['file']})"}
             for i, r in enumerate(uniq_routes[:150])]
    items += [{"ref": f"CODE-F{i + 1:03d}", "type": "code_field",
               "text": f"Field '{f['name']}' ({f['type']}) in {f['file']}: " +
                       ", ".join(f"{k}={v}" for k, v in f.items() if k in ('required', 'minlength', 'maxlength', 'pattern', 'min', 'max'))}
              for i, f in enumerate(forms[:150])]
    items += [{"ref": f"CODE-V{i + 1:03d}", "type": "code_validation", "text": f"{h['file']}:{h['line']} {h['code']}"}
              for i, h in enumerate(hints[:100])]
    return {"frameworks": sorted(frameworks), "files_scanned": files_scanned, "routes": uniq_routes[:500],
            "fields": forms[:500], "validation_hints": hints, "items": items, "item_count": len(items)}
