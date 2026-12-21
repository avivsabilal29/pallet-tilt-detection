"""Test F5: kontrak aset UI lokal, halaman dashboard/settings, dan responsif."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from pallet_tilt import hmi
from pallet_tilt.config import load_config

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "pallet_tilt" / "web"


def _make_app(tmp_path: Path):
    config = load_config(DEFAULT_PATH)
    return hmi.create_app(
        config=config,
        result_path=tmp_path / "result.shm",
        preview_path=tmp_path / "preview.shm",
        capture_path=tmp_path / "capture.shm",
        settings_path=tmp_path / "settings.shm",
        data_dir=tmp_path / "data",
    )


def _asset_texts() -> dict[str, str]:
    return {
        name: (WEB_DIR / name).read_text(encoding="utf-8")
        for name in ("index.html", "app.css", "app.js")
    }


def test_index_serves_local_assets_and_required_pages(tmp_path):
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        index = client.get("/")
        css = client.get("/assets/app.css")
        js = client.get("/assets/app.js")
        logo = client.get("/assets/shell-logo.png")
    assert index.status_code == 200
    assert "text/html" in index.headers["content-type"]
    assert '<link rel="stylesheet" href="/assets/app.css">' in index.text
    assert '<script src="/assets/app.js" defer></script>' in index.text
    for page in ("dashboard", "logs", "settings", "about"):
        assert f'data-page="{page}"' in index.text
        assert f'id="{page}"' in index.text
    assert '<video id="stream"' in index.text
    assert '<video id="settings-stream"' in index.text
    assert "text/css" in css.headers["content-type"]
    assert "application/javascript" in js.headers["content-type"]
    assert logo.status_code == 200
    assert "image/png" in logo.headers["content-type"]
    assert "Industrial Pallet Stack Vision" in index.text
    assert 'src="/assets/shell-logo.png"' in index.text
    assert "/api/settings/apply" in js.text
    assert "/api/settings/mode" in js.text
    assert "/api/profiles/save" in js.text
    assert "/api/profiles/load" in js.text
    assert "/api/profiles/revert" in js.text
    assert 'profile_id: "default"' in js.text
    assert "profile-default-btn" in js.text
    assert "/api/profiles/auto-calibrate" in js.text
    assert "You used Auto Calibration. Do you want to save this to the default profile?" in js.text
    assert "commit: true" in js.text
    assert "/api/events" in js.text
    assert "/capture" in js.text
    assert "/ws" in js.text


def test_capture_button_is_in_feed_panel_header(tmp_path):
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        html = client.get("/").text
    panel_start = html.index('<section class="panel feed-panel">')
    panel_end = html.index("</section>", panel_start)
    feed = html[panel_start:panel_end]
    assert 'class="panel-head"' in feed
    assert 'class="feed-actions"' in feed
    assert '<button id="capture-btn"' in feed
    assert "Capture photo" in feed
    assert '<video id="stream"' in feed
    assert 'id="capture-msg"' in feed


def test_settings_and_dashboard_contract_in_assets(tmp_path):
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        html = client.get("/").text
        css = client.get("/assets/app.css").text
        js = client.get("/assets/app.js").text
    assert 'id="mode-btn"' in html
    assert 'id="tuning-banner"' in html
    assert 'data-level="default"' in html
    assert 'data-level="advanced"' in html
    assert 'id="advanced-apply-btn"' in html
    assert 'id="settings-revert-btn"' in html
    assert 'id="settings-resync-btn"' in html
    assert 'id="settings-readonly-banner"' in html
    assert 'id="active-profile-label"' in html
    assert 'id="profile-save-btn"' in html
    assert 'id="profile-load-btn"' in html
    assert 'id="profile-revert-btn"' in html
    assert 'id="profile-default-btn"' in html
    assert 'id="auto-calibration-btn"' in html
    assert 'id="profile-select"' in html
    assert "Preview Kamera" in html
    assert "Lensa Manual" in html
    assert "settings-grid" in html
    for element_id in (
        "verdict-label",
        "verdict-ring",
        "metric-tilt",
        "metric-offset-x",
        "metric-offset-y",
        "trend-chart",
        "recent-events",
        "logs-body",
        "sys-camera",
        "sys-processing",
        "sys-fps",
        "sys-latency",
    ):
        assert f'id="{element_id}"' in html
    assert "scheduleApply" in js
    assert "applyEdited" in js
    assert "220" in js
    assert "state.applying" in js
    assert "selectors" in js
    assert "live_safe" in js
    assert "tuning_only" in js
    assert "Tuning" in js
    assert "settings-preview-placeholder" in html
    assert "data-sha" not in js
    assert "@media (max-width: 1100px)" in css
    assert "@media (max-width: 900px)" in css
    assert "@media (max-width: 700px)" in css
    assert "grid-template-columns" in css


def test_assets_have_no_external_urls_and_no_fake_metrics(tmp_path):
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        combined = "\n".join(
            client.get(path).text for path in ("/", "/assets/app.css", "/assets/app.js")
        )
    for name, text in _asset_texts().items():
        assert not re.search(r"https?://", text), name
        assert "cdn." not in text.lower(), name
        assert "googleapis" not in text.lower(), name
        assert "import pypylon" not in text.lower(), name
        assert "from pypylon" not in text.lower(), name
    assert "pypylon" not in (WEB_DIR / "app.js").read_text(encoding="utf-8").lower()
    assert "2.8°" not in combined
    assert "Shell" not in combined
    assert "1280 × 720" not in combined


def test_assets_reject_traversal_unknown_and_missing(tmp_path):
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/assets/app.txt").status_code == 404
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/assets/%2e%2e/%2e%2e/src/pallet_tilt/hmi.py").status_code == 404
        assert client.get("/assets/..%2fsrc%2fpallet_tilt%2fhmi.py").status_code == 404


def test_ui_reads_settings_schema_instead_of_hardcoded_controls():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "Object.values(state.schema" in js
    assert "spec.selectors" in js
    assert "spec.kind" in js
    assert "spec.risk" in js
    assert "spec.level" in js
    assert "loadSettings" in js
    assert "/api/settings" in js
    assert "waitForFrameAfter" in js
    assert "Resync" in js
