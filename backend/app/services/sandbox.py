"""Host uploaded website code in the isolated preview sandbox so it can be tested before deployment."""
from __future__ import annotations

import fcntl
import io
import json
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.core.config import settings

MAX_ZIP_BYTES = 150 * 1024 * 1024
MAX_UNCOMPRESSED = 600 * 1024 * 1024
MAX_FILES = 30000
PREFERRED_ROOTS = ("dist", "build", "out", "public", "www", "docs", "site", "_site", "html", "")
SKIP_PARTS = {"node_modules", ".git", "__MACOSX", ".next", ".cache", "vendor"}
SERVER_SIDE_EXT = (".php", ".py", ".rb", ".jsp", ".aspx", ".cshtml", ".erb")


class SandboxError(Exception):
    pass


@dataclass
class HostedSite:
    site_id: str
    port: int
    root: str
    spa: bool
    internal_url: str
    public_url: str
    files: int
    notes: list[str]


def _sites_dir() -> Path:
    d = Path(settings.preview_sites_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _allocate_port() -> int:
    d = _sites_dir()
    with open(d / ".ports.lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        used = set()
        for meta in d.glob("*/site.json"):
            try:
                used.add(int(json.loads(meta.read_text())["port"]))
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                continue
        for port in range(settings.preview_port_start, settings.preview_port_end + 1):
            if port not in used:
                return port
    raise SandboxError("No free preview slots; delete an old uploaded site first")


def _detect_root(names: list[str]) -> tuple[str, bool, list[str]]:
    """Find the directory containing the site's index.html (build output preferred)."""
    notes: list[str] = []
    html = [n for n in names if n.lower().endswith((".html", ".htm"))]
    indexes = [n for n in html if PurePosixPath(n).name.lower() in ("index.html", "index.htm")]
    if not indexes:
        pkg = [n for n in names if PurePosixPath(n).name == "package.json"]
        server = [n for n in names if n.lower().endswith(SERVER_SIDE_EXT)]
        if pkg:
            raise SandboxError("This looks like un-built front-end source (package.json but no index.html). Run your build "
                               "(e.g. `npm run build`) and upload the output folder (dist/, build/ or out/), or deploy it to a "
                               "staging URL. Uploaded code is never executed on the platform for security reasons.")
        if server:
            raise SandboxError("This project needs a server-side runtime (PHP/Python/Ruby/...). Deploy it to a staging URL and "
                               "test that URL instead; the preview sandbox serves static files only.")
        raise SandboxError("No index.html found in the archive")

    def rank(path: str) -> tuple:
        parts = PurePosixPath(path).parts[:-1]
        pref = min((PREFERRED_ROOTS.index(p.lower()) for p in parts if p.lower() in PREFERRED_ROOTS), default=len(PREFERRED_ROOTS))
        return (len(parts), pref)

    best = sorted(indexes, key=rank)[0]
    root = str(PurePosixPath(best).parent) if PurePosixPath(best).parent != PurePosixPath(".") else ""
    if any(n.lower().endswith(SERVER_SIDE_EXT) for n in names):
        notes.append("Server-side files were found; only static files are served, so server features will not work in the preview.")
    return root, len([h for h in html if h.startswith(root)]) == 1, notes


def host_zip(data: bytes, name: str) -> HostedSite:
    if len(data) > MAX_ZIP_BYTES:
        raise SandboxError("Archive exceeds the 150 MB limit")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SandboxError("Not a valid .zip archive") from exc
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        raise SandboxError("Archive contains too many files")
    if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
        raise SandboxError("Archive expands beyond 600 MB (possible zip bomb)")
    safe: list[zipfile.ZipInfo] = []
    for i in infos:
        n = i.filename.replace("\\", "/")
        parts = PurePosixPath(n).parts
        if n.startswith("/") or ".." in parts or any(p in SKIP_PARTS for p in parts) or (i.external_attr >> 16) & 0o170000 == 0o120000:
            continue  # absolute paths, traversal, symlinks and dependency folders are ignored
        safe.append(i)
    names = [i.filename.replace("\\", "/") for i in safe]
    root, single_html, notes = _detect_root(names)
    index_name = (f"{root}/" if root else "") + "index.html"
    index_info = next((i for i in safe if i.filename.replace("\\", "/").lower() in (index_name.lower(), index_name[:-1].lower())), None)
    spa = False
    if single_html and index_info is not None:
        with zf.open(index_info) as fh:
            head = fh.read(200_000).decode("utf-8", errors="ignore")
        # Client-side routed apps (React/Vue/Svelte/Next export) need unknown paths to fall back to index.html.
        spa = bool(re.search(r'id=["\'](root|app|__next|svelte)["\']|<script[^>]+type=["\']module', head))
    site_id = uuid.uuid4().hex[:12]
    dest = _sites_dir() / site_id
    files_dir = dest / "files"
    files_dir.mkdir(parents=True)
    try:
        for i in safe:
            target = (files_dir / i.filename.replace("\\", "/")).resolve()
            if files_dir.resolve() not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)
        port = _allocate_port()
        (dest / "site.json").write_text(json.dumps({"port": port, "root": root, "spa": spa, "name": name[:120]}))
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    if root:
        notes.append(f"Website root detected at '{root}/'.")
    return HostedSite(site_id=site_id, port=port, root=root, spa=spa,
                      internal_url=f"http://{settings.preview_internal_host}:{port}/",
                      public_url=f"http://{settings.preview_public_host}:{port}/", files=len(safe), notes=notes)


def remove_site(site_id: str) -> None:
    if re.fullmatch(r"[0-9a-f]{12}", site_id or ""):
        shutil.rmtree(_sites_dir() / site_id, ignore_errors=True)
