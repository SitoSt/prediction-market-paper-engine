import re
from pathlib import Path

import pytest
from test_web_server import FakeSource, raw_http, serve_and_run

from prediction_engine.web import server as web_server

STATIC = Path(web_server.__file__).parent / "static"


def test_committed_bundle_uses_relative_assets_that_exist():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"]+)"', html)
    assets = [ref for ref in refs if not ref.startswith(("data:", "#"))]
    assert any(ref.endswith(".js") for ref in assets) and any(ref.endswith(".css") for ref in assets)
    for ref in assets:
        assert ref.startswith("./"), f"asset path must be relative: {ref}"
        assert (STATIC / ref).is_file(), f"missing asset: {ref}"
    assert not (STATIC / "placeholder.js").exists()


@pytest.mark.parametrize(
    ("name", "expected"),
    [("a.js", b"text/javascript"), ("a.css", b"text/css"), ("a.woff2", b"font/woff2"), ("a.svg", b"image/svg+xml")],
)
def test_server_sends_the_right_content_type_for_bundle_files(tmp_path, name, expected):
    (tmp_path / name).write_bytes(b"x")

    async def body(port, server):
        return await raw_http(port, f"GET /{name} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())

    response = serve_and_run([FakeSource()], body, static_dir=tmp_path)
    head = response.split(b"\r\n\r\n", 1)[0].lower()
    assert response.startswith(b"HTTP/1.1 200")
    assert b"content-type: " + expected in head
    assert b"x-content-type-options: nosniff" in head and b"cache-control: no-store" in head


def test_committed_page_and_styles_reference_no_absolute_urls():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html
    for css in (STATIC / "assets").glob("*.css"):
        assert "http://" not in css.read_text(encoding="utf-8") and "https://" not in css.read_text(encoding="utf-8")


def test_every_static_file_is_covered_by_a_package_data_glob():
    import fnmatch
    import tomllib

    root = Path(__file__).resolve().parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    globs = config["tool"]["setuptools"]["package-data"]["prediction_engine"]
    package_dir = STATIC.parent.parent
    files = [p for p in STATIC.rglob("*") if p.is_file()]
    assert files
    for path in files:
        rel = path.relative_to(package_dir).as_posix()
        # setuptools globs: "*" does not cross directories.
        assert any(
            fnmatch.fnmatchcase(rel, g) and rel.count("/") == g.count("/") for g in globs
        ), f"not shipped by package-data: {rel}"
