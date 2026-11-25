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
    ("Voice", "PLANNED"),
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


def test_voice_is_honestly_coming_soon():
    """Voice has no engine today: the mic must be disabled and the
    screen must say so. Nothing may pretend to listen."""
    app = read_src("App.tsx")
    voice = read_src("components/VoicePane.tsx")
    assert "Voice — Coming Soon" in voice
    assert "No voice engine is running yet" in voice
    assert "Mic — Soon" in voice
    assert 'title="Voice — Coming Soon"' in app
    assert "Listening" not in all_src_text()
    assert "Voice — Live" not in all_src_text()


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


def test_light_theme_tokens():
    """The mock's light theme tokens must be in the stylesheet."""
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "#f6f7f9" in css
    assert "#0f766e" in css
    assert "#14181f" in css


def test_package_json_untouched():
    """The UI rebuild must not change dependencies — the vite upgrade
    (PR #10, merged 2026-11-24) is the version now on main."""
    pkg = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    assert pkg["devDependencies"]["vite"] == "^8.3.8"
    assert pkg["devDependencies"]["@vitejs/plugin-react"] == "^6.0.0"
    assert pkg["dependencies"]["react"] == "^18.3.1"


def test_collapsible_sidebar_toggle():
    """Collapsible sidebar (Nov 25): a toggle in Sidebar.tsx, the
    collapsed state in App.tsx, persisted in localStorage, and the
    icons-only rail in the stylesheet. The toggle must not remove
    any section or the Approvals pending-count badge — the badge
    stays visible on its tile when collapsed."""
    sidebar = read_src("components/Sidebar.tsx")
    assert 'aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}' in sidebar
    assert "onToggleCollapse" in sidebar
    assert "nav-icon" in sidebar
    # Every section still renders its label and its status tag; the
    # Approvals count badge is still rendered (not deleted).
    assert "nav-label" in sidebar
    assert "STATUS_TAG[s.status]" in sidebar
    assert 's.id === "approvals" && approvalsPending > 0' in sidebar
    app = read_src("App.tsx")
    assert "sidebarCollapsed" in app
    assert "ora-dot.sidebar-collapsed" in app
    assert "localStorage.getItem" in app
    assert "localStorage.setItem" in app
    assert "sidebar-collapsed" in app
    # The Activity panel must not cover the chat on first load at
    # phone width — it starts closed on small screens only.
    assert "window.innerWidth > 900" in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "@media (min-width: 901px)" in css
    assert ".app.sidebar-collapsed" in css
    assert "grid-template-columns: 64px 1fr 300px" in css
    assert ".side.collapsed .nav-label { display: none; }" in css
    # The count badge survives the collapse (only status tags hide).
    assert ".side.collapsed .tag:not(.count) { display: none; }" in css


def test_mobile_sidebar_overlay():
    """Small screens (~390px): the sidebar is a hidden overlay opened
    by the hamburger, main content goes full width, and tapping the
    scrim closes it. The collapsed desktop rail must not apply on
    small screens even if it was persisted."""
    app = read_src("App.tsx")
    assert "menu-btn" in app
    assert 'aria-label="Open navigation"' in app
    assert "side-open" in app
    assert 'className="scrim"' in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert ".app.side-open .side { transform: none; }" in css
    assert ".app.side-open .scrim" in css
    assert ".collapse-btn { display: none; }" in css
    assert ".app.sidebar-collapsed, .app.sidebar-collapsed.activity-closed { grid-template-columns: 1fr; }" in css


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
