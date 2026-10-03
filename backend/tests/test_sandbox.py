import io
import json
import zipfile

import pytest

from app.core.config import settings
from app.services.sandbox import SandboxError, host_zip, remove_site


@pytest.fixture(autouse=True)
def sites_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "preview_sites_dir", str(tmp_path))
    return tmp_path


def z(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as f:
        for n, c in files.items():
            f.writestr(n, c)
    return buf.getvalue()


def test_static_site_in_wrapping_folder(sites_dir):
    site = host_zip(z({"my-site/index.html": "<h1>Hi</h1>", "my-site/about.html": "x", "my-site/css/a.css": "b{}"}), "s.zip")
    meta = json.loads((sites_dir / site.site_id / "site.json").read_text())
    assert site.root == "my-site" and meta["root"] == "my-site" and not site.spa
    assert (sites_dir / site.site_id / "files" / "my-site" / "about.html").exists()
    assert site.internal_url.endswith(f":{site.port}/")


def test_build_output_preferred_and_spa_detected():
    site = host_zip(z({"src/index.html": "<div id='root'></div>", "package.json": "{}",
                       "dist/index.html": "<div id='root'></div><script type='module' src='/assets/a.js'></script>",
                       "dist/assets/a.js": "1"}), "app.zip")
    assert site.root == "dist" and site.spa


def test_rejects_unbuilt_source_and_server_apps():
    with pytest.raises(SandboxError, match="npm run build"):
        host_zip(z({"package.json": "{}", "src/App.jsx": "x"}), "a.zip")
    with pytest.raises(SandboxError, match="server-side"):
        host_zip(z({"app.py": "print(1)"}), "b.zip")
    with pytest.raises(SandboxError):
        host_zip(b"nope", "c.zip")


def test_zip_slip_and_dependency_folders_are_ignored(sites_dir):
    site = host_zip(z({"index.html": "ok", "../../evil.html": "pwn", "node_modules/x/index.js": "1"}), "d.zip")
    files = [p.name for p in (sites_dir / site.site_id / "files").rglob("*") if p.is_file()]
    assert files == ["index.html"] and not (sites_dir.parent / "evil.html").exists()


def test_ports_are_unique_and_site_removal(sites_dir):
    a = host_zip(z({"index.html": "a"}), "a.zip")
    b = host_zip(z({"index.html": "b"}), "b.zip")
    assert a.port != b.port
    remove_site(a.site_id)
    assert not (sites_dir / a.site_id).exists()
