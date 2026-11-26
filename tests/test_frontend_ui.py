"""Frontend UI checks for the Dot UI rebuild (Nov 2026).

Static checks: every sidebar section label + status tag exists in the
source, planned sections carry their honest labels, and no fake-voice
or fake-progress strings appear. Build check: ``npm run build`` must
pass (skipped when node/npm or node_modules is unavailable — run
``npm install`` in frontend/ first).

These tests never touch the backend and never need the app running.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
SRC = FRONTEND / "src"

# The 14 sidebar sections, in the brief's order, with their honest tag.
SECTIONS = [
    ("Chat", "LIVE"),
    ("Approvals", "LIVE"),
    ("Scheduled Tasks", "LIVE"),
    ("Documents & Links", "LIVE"),
    ("Drop Inbox", "APPROVED"),
    ("Vault", "PLANNED"),
    ("Memory", "LIVE"),
    ("Notes", "LIVE"),
    ("Devices", "LIVE"),
    ("Cited Sources", "TARGET"),
    ("Voice", "LIVE"),
    ("Activity", "LIVE"),
    ("Media Studio", "PLANNED"),
    ("Skills & Plugins", "PLANNED"),
]

COMPONENTS = [
    "Sidebar.tsx",
    "ActivityPanel.tsx",
    "ApprovalCard.tsx",
    "ApprovalsPane.tsx",
    "ScheduledTasksPane.tsx",
    "DropInboxPane.tsx",
    "VaultPane.tsx",
    "VoicePane.tsx",
    "CitedSourcesPane.tsx",
    "StructuredAnswer.tsx",
    "StudioPane.tsx",
    "SkillsPane.tsx",
]


def read_src(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def all_src_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.tsx"))


def test_all_sections_present_with_status():
    text = read_src("sections.ts")
    for label, tag in SECTIONS:
        assert label in text, f"missing sidebar section: {label}"
        assert tag in text, f"missing status tag {tag} for {label}"
    assert len(SECTIONS) == 14


def test_all_components_exist():
    for name in COMPONENTS:
        assert (SRC / "components" / name).exists(), f"missing component: {name}"


def test_planned_sections_labelled_honestly():
    """A planned feature must say PLANNED on the screen, not look live.
    Approvals + Scheduled Tasks went LIVE in Dot v2, so the honest
    labels now live on the still-planned slots (Studio, Skills, Vault)."""
    assert "PLANNED — design preview." in read_src(
        "components/StudioPane.tsx"
    )
    assert "PLANNED — design preview." in read_src(
        "components/SkillsPane.tsx"
    )
    assert "PLANNED — design preview." in read_src("components/VaultPane.tsx")
    assert "DESIGN APPROVED — not built yet." in read_src(
        "components/DropInboxPane.tsx"
    )
    assert "TARGET — P2, not built yet." in read_src(
        "components/CitedSourcesPane.tsx"
    )


def test_voice_is_honestly_live():
    """Voice went LIVE (Lane B, Nov 25): read-aloud + push-to-talk are
    built on the browser's speech services, and live conversation is
    still honestly disabled with "Coming Soon". Nothing may pretend
    live conversation works."""
    app = read_src("App.tsx")
    voice = read_src("components/VoicePane.tsx")
    # Read-aloud is real: speaks Dot's latest reply, with a Stop.
    assert "Read last reply aloud" in voice
    assert "Stop speaking" in voice
    assert "speechSynthesis" in voice
    # Push-to-talk is real: hold to talk, transcript becomes a chat
    # message; the "Listening" state only exists while holding.
    assert "Hold to talk" in voice
    assert "Listening… release to send" in voice
    assert "SpeechRecognition" in voice or "webkitSpeechRecognition" in voice
    # The three settings are separate controls, not one blob.
    assert "ASR language" in voice
    assert "Reply language" in voice
    assert "Voice — the read-aloud voice" in voice
    # Live conversation is still honestly disabled — never live.
    assert "Live conversation — Coming Soon" in voice
    assert "Live conversation — Live" not in voice
    assert "no ASR or TTS" in voice
    # The chat box mic is still unwired — it points at the Voice
    # section instead of pretending to listen.
    assert 'title="Voice — see the Voice section"' in app
    assert "Voice — Coming Soon" not in app

def test_chat_keeps_stop_and_export():
    """P1 behaviour must survive the rebuild: real stages, Stop, Export."""
    app = read_src("App.tsx")
    assert "Stop" in app
    assert "Export chat" in app
    assert "Export this answer" in app
    assert "stage_label" in app
    # No fake percentage anywhere in the chat flow.
    assert "100%" not in all_src_text()


def test_uncited_answers_are_marked():
    """An answer that read nothing must be flagged, not look sourced."""
    app = read_src("App.tsx")
    assert "No sources — documents mein nahi mila" in app
    assert "uncited" in app
    structured = read_src("components/StructuredAnswer.tsx")
    assert "sourcesFromActions" in structured
    assert "search_documents" in structured


def test_approval_undo_window():
    """Approvals: Approve starts a 60-second Undo; the countdown only
    starts after Approve."""
    card = read_src("components/ApprovalCard.tsx")
    assert "remaining: 60" not in card  # the window lives in App state
    assert "formatCountdown" in card
    assert "Undo" in card
    app = read_src("App.tsx")
    assert "remaining: 60" in app
    assert "00:" in card


def test_upload_and_links_present():
    """Upload (.txt/.md, button + drag-and-drop) and the Links preview."""
    docs = read_src("components/DocumentsPane.tsx")
    assert "accept=\".txt,.md\"" in docs
    assert "dragging" in docs
    assert "Add link" in docs
    assert "PLANNED — design preview." in docs
    app = read_src("App.tsx")
    assert "Upload a document (.txt / .md)" in app


def test_compact_design_tokens():
    """Compact UI redesign (Nov 2026) replaced the mock's light theme
    tokens (#f6f7f9 / #0f766e / #14181f) with the approved 60:30:10
    system: dark default, light opt-in. The tokens live in the new
    tokens.css, wired in through main.tsx."""
    tokens = (SRC / "tokens.css").read_text(encoding="utf-8")
    assert "#0b0d11" in tokens  # dark canvas
    assert "#13161d" in tokens  # dark surface
    assert "#181c25" in tokens  # dark card
    assert "#4f8cff" in tokens  # dark accent
    assert "#f8fafc" in tokens  # light canvas
    assert "#2563eb" in tokens  # light accent
    assert "#22c55e" in tokens  # ok
    assert "#f59e0b" in tokens  # warn
    assert "#ef4444" in tokens  # danger
    assert "#38bdf8" in tokens  # running
    assert "tokens.css" in read_src("main.tsx")


def test_package_json_untouched():
    """The UI rebuild must not change dependencies — the vite upgrade
    (PR #10, merged 2026-11-24) is the version now on main."""
    pkg = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    assert pkg["devDependencies"]["vite"] == "^8.3.8"
    assert pkg["devDependencies"]["@vitejs/plugin-react"] == "^6.0.0"
    assert pkg["dependencies"]["react"] == "^18.3.1"


@pytest.mark.skipif(
    shutil.which("npm") is None or not (FRONTEND / "node_modules").exists(),
    reason="npm or node_modules missing — run `npm install` in frontend/ first",
)
def test_frontend_build_passes():
    r = subprocess.run(
        ["npm", "run", "build"],
        cwd=FRONTEND,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert r.returncode == 0, r.stdout + r.stderr
