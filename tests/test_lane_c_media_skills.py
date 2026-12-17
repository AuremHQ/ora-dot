"""Lane C additions (Nov 25 2026): tests for the code Lane C added
on top of draft PR #16 — the built-in pack endpoint, the media API
endpoints PR #16 did not cover at API level (image resize, video
trim/vertical, audio trim), the plugins enable/disable API flow, and
the v2 gate treatment of media tools (a chat-origin media call opens
an approval card naming the exact file — it never runs silently).
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gates, tools
from ora_dot.config import Settings
from ora_dot.database import Database

FFMPEG = "ffmpeg"


def _ffmpeg_ok() -> bool:
    import shutil
    return shutil.which(FFMPEG) is not None


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", workdir=tmp_path)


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


def _make_image(tmp_path: Path) -> Path:
    out = tmp_path / "pic.png"
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=1",
         "-frames:v", "1", str(out)],
        capture_output=True, check=True, timeout=60)
    return out


def _make_audio(tmp_path: Path) -> Path:
    out = tmp_path / "pod.wav"
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-t", "3", str(out)],
        capture_output=True, check=True, timeout=60)
    return out


def test_builtin_endpoint_lists_cinematic_pack(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/plugins/builtin")
    assert r.status_code == 200
    builtin = r.json()["builtin"]
    assert [b["name"] for b in builtin] == ["cinematic"]
    assert "Cinematic" in builtin[0]["description"]
    assert Path(builtin[0]["path"], "SKILL.md").is_file()


@pytest.mark.skipif(not _ffmpeg_ok(), reason="ffmpeg not installed")
def test_api_media_image_video_audio(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/media/image/resize",
                    json={"path": str(_make_image(tmp_path)),
                          "width": 32, "height": 32})
    assert r.status_code == 200 and r.json()["ok"], r.json()
    assert Path(r.json()["path"]).is_file()
    r = client.post("/api/media/video/trim",
                    json={"path": str(_make_video(tmp_path)),
                          "start_seconds": 0, "duration_seconds": 1})
    assert r.status_code == 200 and r.json()["ok"], r.json()
    assert Path(r.json()["path"]).is_file()
    r = client.post("/api/media/video/vertical",
                    json={"path": str(_make_video(tmp_path))})
    assert r.status_code == 200 and r.json()["ok"], r.json()
    assert (r.json()["width"], r.json()["height"]) == (720, 1280)
    r = client.post("/api/media/audio/trim",
                    json={"path": str(_make_audio(tmp_path)),
                          "start_seconds": 0, "duration_seconds": 1,
                          "fade_out_seconds": 0.5})
    assert r.status_code == 200 and r.json()["ok"], r.json()
    assert Path(r.json()["path"]).is_file()
    # Every job is in the audit log.
    actions = [e["action"] for e in client.get("/api/audit").json()["events"]]
    for expected in ("image_resize", "video_trim", "video_vertical",
                     "audio_trim"):
        assert expected in actions


def test_api_plugins_enable_disable_flow(tmp_path):
    from ora_dot import plugin_loader
    client = _client(tmp_path)
    builtin = (Path(__file__).resolve().parents[1] / "backend" / "ora_dot"
               / "plugins_builtin" / "cinematic")
    r = client.post("/api/plugins/install",
                    json={"path": str(builtin), "approved": True})
    if plugin_loader._find_scanner() is None:
        # CI runner par SkillSpector nahi: unscanned install blocked
        # (fail-closed) hi sahi behaviour hai, enable flow scanner
        # wali machine par chalta hai.
        assert r.json()["ok"] is False and r.json()["blocked"] is True
        pytest.skip("skillspector not installed; fail-closed verified")
    assert r.json()["ok"], r.json()
    assert r.json()["plugin"]["score"] is not None
    r = client.post("/api/plugins/cinematic/disable")
    assert r.json()["ok"] and r.json()["plugin"]["enabled"] is False
    r = client.post("/api/plugins/cinematic/enable")
    assert r.json()["ok"] and r.json()["plugin"]["enabled"] is True
    r = client.post("/api/plugins/nope/enable")
    assert not r.json()["ok"] and "unknown plugin" in r.json()["error"]


def test_media_tools_are_gated_for_chat(tmp_path):
    """A model acting on a chat message does NOT run a media job
    silently: the gate opens an approval naming the exact file."""
    s = _settings(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    for name in ("media_banner", "media_image_resize", "media_video_trim",
                 "media_audio_trim"):
        assert name in gates.MUTATING_TOOLS
    what, _, files, kind = gates.describe_tool_call(
        "media_image_resize",
        {"path": "pic.png", "width": 32, "height": 32})
    assert "pic.png" in what and "32x32" in what
    assert kind == "change" and files and files[0]["path"] == "pic.png"
    gate = gates.Gate(origin="chat", run_id="run-lane-c")
    r = tools.run_tool(db, s, "media_banner",
                       {"title": "No Silent Run", "preset": "thumbnail"},
                       gate=gate)
    assert not r["ok"] and "needs approval" in r["error"]
    assert r["approval_id"]
    assert "No Silent Run" in r["approval"]["what"]
    # Nothing was created: the job did not run.
    assert not (s.data_dir / "media").exists()
