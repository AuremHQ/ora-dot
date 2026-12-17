"""Tests for Phase 2: Media Studio engine + Skills/Plugins loader
with the SkillSpector scan gate.

Media tests use tiny FFmpeg-generated fixtures (no real media needed).
Loader tests use an injected fake scan for the deterministic
pass/fail paths, plus one real SkillSpector scan of the built-in
cinematic pack. API tests run the new routes through TestClient.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import media, plugin_loader
from ora_dot.config import Settings
from ora_dot.database import Database

FFMPEG = "ffmpeg"


def _ffmpeg_ok() -> bool:
    import shutil
    return shutil.which(FFMPEG) is not None


def _make_image(tmp_path: Path) -> Path:
    out = tmp_path / "pic.png"
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=1",
         "-frames:v", "1", str(out)],
        capture_output=True, check=True, timeout=60)
    return out


def _make_video(tmp_path: Path) -> Path:
    out = tmp_path / "clip.mp4"
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i",
         "testsrc=duration=2:size=64x64:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(out)],
        capture_output=True, check=True, timeout=60)
    return out


def _make_audio(tmp_path: Path) -> Path:
    out = tmp_path / "pod.wav"
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-t", "3", str(out)],
        capture_output=True, check=True, timeout=60)
    return out


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", workdir=tmp_path)


# --- Media Studio: banner ---------------------------------------------

def test_banner_happy_path(tmp_path):
    s = _settings(tmp_path)
    r = media.create_banner(s, "Aurem Loop", preset="youtube",
                            subtitle="local-first AI")
    assert r["ok"], r
    assert r["preset"] == "youtube"
    assert (r["width"], r["height"]) == (2560, 1440)
    out = Path(r["path"])
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert "Aurem Loop" in text and "local-first AI" in text
    assert 'width="2560"' in text


def test_banner_presets_and_failure_paths(tmp_path):
    s = _settings(tmp_path)
    r = media.create_banner(s, "X", preset="instagram")
    assert r["ok"] and (r["width"], r["height"]) == (1080, 1080)
    r = media.create_banner(s, "X", preset="billboard")
    assert not r["ok"] and "unknown preset" in r["error"]
    r = media.create_banner(s, "   ")
    assert not r["ok"] and "title" in r["error"]


# --- Media Studio: ffmpeg jobs -----------------------------------------

@pytest.mark.skipif(not _ffmpeg_ok(), reason="ffmpeg not installed")
def test_image_resize_happy_and_failure(tmp_path):
    s = _settings(tmp_path)
    src = _make_image(tmp_path)
    r = media.resize_image(s, str(src), 32, 32)
    assert r["ok"], r
    assert Path(r["path"]).is_file()
    assert (r["width"], r["height"]) == (32, 32)
    r = media.resize_image(s, str(tmp_path / "nope.png"), 32, 32)
    assert not r["ok"] and "not found" in r["error"]
    r = media.resize_image(s, str(src), 8, 32)
    assert not r["ok"] and "between 16 and 8192" in r["error"]
    r = media.resize_image(s, str(_make_video(tmp_path)), 32, 32)
    assert not r["ok"] and "unsupported" in r["error"]


@pytest.mark.skipif(not _ffmpeg_ok(), reason="ffmpeg not installed")
def test_video_trim_and_vertical(tmp_path):
    s = _settings(tmp_path)
    src = _make_video(tmp_path)
    r = media.trim_video(s, str(src), 0, 1)
    assert r["ok"], r
    assert Path(r["path"]).is_file()
    assert Path(r["path"]).stat().st_size > 0
    r = media.vertical_video(s, str(src))
    assert r["ok"], r
    assert (r["width"], r["height"]) == (720, 1280)
    assert Path(r["path"]).is_file()
    r = media.trim_video(s, str(tmp_path / "nope.mp4"), 0, 1)
    assert not r["ok"] and "not found" in r["error"]
    r = media.trim_video(s, str(src), -1, 1)
    assert not r["ok"] and "start_seconds" in r["error"]
    r = media.trim_video(s, str(src), 0, 0)
    assert not r["ok"] and "duration_seconds" in r["error"]


@pytest.mark.skipif(not _ffmpeg_ok(), reason="ffmpeg not installed")
def test_audio_trim_happy_and_failure(tmp_path):
    s = _settings(tmp_path)
    src = _make_audio(tmp_path)
    r = media.trim_audio(s, str(src), 0, 1, fade_out_seconds=0.5)
    assert r["ok"], r
    assert Path(r["path"]).is_file()
    r = media.trim_audio(s, str(tmp_path / "nope.wav"), 0, 1)
    assert not r["ok"] and "not found" in r["error"]
    r = media.trim_audio(s, str(src), 0, 1, fade_out_seconds=1)
    assert not r["ok"] and "fade_out_seconds" in r["error"]


# --- Plugin loader: scan gate ------------------------------------------

def _skill_folder(tmp_path: Path, name: str = "demo-skill") -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "SKILL.md").write_text(
        "# Demo Skill\n\nDoes demo things.\n", encoding="utf-8")
    return d


def _clean_scan(source, report_path):
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps({
        "risk_assessment": {"score": 0, "severity": "LOW",
                            "recommendation": "safe"},
        "issues": [],
    }), encoding="utf-8")
    return plugin_loader.ScanResult(
        blocked=False, score=0, severity="LOW", issues=[],
        reason="scan clean", report_path=str(report_path))


def _dirty_scan(source, report_path):
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps({
        "risk_assessment": {"score": 25, "severity": "HIGH",
                            "recommendation": "block"},
        "issues": [{"severity": "HIGH", "category": "shell",
                    "pattern": "curl-pipe", "file": "SKILL.md",
                    "line": 3}],
    }), encoding="utf-8")
    return plugin_loader.ScanResult(
        blocked=True, score=25, severity="HIGH",
        issues=[{"severity": "HIGH", "category": "shell",
                 "pattern": "curl-pipe", "file": "SKILL.md", "line": 3}],
        reason="scan blocked: 1 high finding(s)",
        report_path=str(report_path))


def test_loader_gate_blocks_failing_scan(tmp_path):
    s = _settings(tmp_path)
    src = _skill_folder(tmp_path)
    r = plugin_loader.install_plugin(s, src, approved=True,
                                     scan_fn=_dirty_scan)
    assert not r["ok"] and r["blocked"] is True
    assert r["score"] == 25
    assert r["findings"][0]["severity"] == "HIGH"
    # Refused: nothing installed, refusal recorded and visible.
    listed = plugin_loader.list_plugins(s)
    assert listed["plugins"] == []
    assert len(listed["refused"]) == 1
    assert listed["refused"][0]["name"] == "demo-skill"
    assert not (s.data_dir / "plugins" / "demo-skill").exists()


def test_loader_gate_passes_clean_scan(tmp_path):
    s = _settings(tmp_path)
    src = _skill_folder(tmp_path)
    r = plugin_loader.install_plugin(s, src, approved=True,
                                     scan_fn=_clean_scan)
    assert r["ok"], r
    assert r["plugin"]["name"] == "demo-skill"
    assert r["plugin"]["enabled"] is True
    assert (s.data_dir / "plugins" / "demo-skill" / "SKILL.md").is_file()
    listed = plugin_loader.list_plugins(s)
    assert [p["name"] for p in listed["plugins"]] == ["demo-skill"]
    assert listed["refused"] == []


def test_loader_install_needs_approval(tmp_path):
    s = _settings(tmp_path)
    src = _skill_folder(tmp_path)
    r = plugin_loader.install_plugin(s, src, approved=False,
                                     scan_fn=_clean_scan)
    assert not r["ok"] and "approval" in r["error"]
    assert plugin_loader.list_plugins(s)["plugins"] == []


def test_loader_toggle_and_double_confirm_uninstall(tmp_path):
    s = _settings(tmp_path)
    src = _skill_folder(tmp_path)
    assert plugin_loader.install_plugin(
        s, src, approved=True, scan_fn=_clean_scan)["ok"]
    r = plugin_loader.set_plugin_enabled(s, "demo-skill", False)
    assert r["ok"] and r["plugin"]["enabled"] is False
    r = plugin_loader.set_plugin_enabled(s, "demo-skill", True)
    assert r["ok"] and r["plugin"]["enabled"] is True
    r = plugin_loader.set_plugin_enabled(s, "nope", True)
    assert not r["ok"] and "unknown plugin" in r["error"]
    # One confirmation is never enough (v2 delete rule).
    r = plugin_loader.uninstall_plugin(s, "demo-skill", confirm=True)
    assert not r["ok"] and "two confirmations" in r["error"]
    assert (s.data_dir / "plugins" / "demo-skill").exists()
    r = plugin_loader.uninstall_plugin(
        s, "demo-skill", confirm=True, confirm_again=True)
    assert r["ok"] and r["removed"] == "demo-skill"
    assert not (s.data_dir / "plugins" / "demo-skill").exists()
    assert plugin_loader.list_plugins(s)["plugins"] == []


def test_scan_fails_closed_without_scanner(tmp_path):
    report = tmp_path / "report.json"
    result = plugin_loader.scan_skill(
        tmp_path, report, binary=Path("/nonexistent/skillspector"))
    assert result.blocked is True
    assert "not found" in result.reason


def test_real_scanner_passes_builtin_cinematic_pack(tmp_path):
    scanner = plugin_loader._find_scanner()
    if scanner is None:
        pytest.skip("skillspector not installed")
    builtin = (Path(__file__).resolve().parents[1] / "backend" / "ora_dot"
               / "plugins_builtin" / "cinematic")
    report = tmp_path / "report.json"
    result = plugin_loader.scan_skill(builtin, report)
    assert not result.blocked, result
    assert result.score is not None


# --- API -----------------------------------------------------------------

def _client(tmp_path: Path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path / "data",
                                  workdir=tmp_path)
    app.state.skills = skills.load_skills()
    return TestClient(app)


def test_api_media_banner_and_audit(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/media/banner",
                    json={"title": "Hello", "preset": "thumbnail"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"], body
    assert (body["width"], body["height"]) == (1280, 720)
    assert Path(body["path"]).is_file()
    r = client.post("/api/media/banner",
                    json={"title": "Hello", "preset": "nope"})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    # The job is in the audit log.
    r = client.get("/api/audit")
    actions = [e["action"] for e in r.json()["events"]]
    assert "banner" in actions


def test_api_plugins_install_blocked_and_clean(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/plugins")
    assert r.status_code == 200
    assert r.json() == {"plugins": [], "refused": []}
    # No approval, no install.
    src = _skill_folder(tmp_path)
    r = client.post("/api/plugins/install",
                    json={"path": str(src), "approved": False})
    assert r.json()["ok"] is False
    # Missing source.
    r = client.post("/api/plugins/install",
                    json={"path": str(tmp_path / "nope"), "approved": True})
    assert r.json()["ok"] is False
    # Real scan of the built-in cinematic pack installs cleanly.
    builtin = (Path(__file__).resolve().parents[1] / "backend" / "ora_dot"
               / "plugins_builtin" / "cinematic")
    r = client.post("/api/plugins/install",
                    json={"path": str(builtin), "approved": True})
    assert r.status_code == 200
    body = r.json()
    if plugin_loader._find_scanner() is None:
        # CI runner par SkillSpector nahi hota: unscanned skill kabhi
        # install nahi honi chahiye (fail-closed), yahi assert karo.
        assert body["ok"] is False and body["blocked"] is True, body
        pytest.skip("skillspector not installed; fail-closed verified")
    assert body["ok"], body
    assert body["plugin"]["name"] == "cinematic"
    r = client.get("/api/plugins")
    assert [p["name"] for p in r.json()["plugins"]] == ["cinematic"]
    # Uninstall needs two confirmations through the API too.
    r = client.request("DELETE", "/api/plugins/cinematic",
                       json={"confirm": True})
    assert r.json()["ok"] is False
    r = client.request("DELETE", "/api/plugins/cinematic",
                       json={"confirm": True, "confirm_again": True})
    assert r.json()["ok"] is True
    assert client.get("/api/plugins").json()["plugins"] == []


def test_api_media_tools_via_run_tool(tmp_path):
    from ora_dot import tools

    s = _settings(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    r = tools.run_tool(db, s, "media_banner",
                       {"title": "Tool Banner", "preset": "instagram"})
    assert r["ok"], r
    assert Path(r["path"]).is_file()
    r = tools.run_tool(db, s, "media_nope", {})
    assert not r["ok"] and "unknown tool" in r["error"]
