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
    ("Drop Inbox", "LIVE"),
    ("Vault", "LIVE"),
    ("Memory", "LIVE"),
    ("Notes", "LIVE"),
    ("Devices", "LIVE"),
    ("Cited Sources", "TARGET"),
    ("Voice", "LIVE"),
    ("Activity", "LIVE"),
    ("Media Studio", "LIVE"),
    ("Skills & Plugins", "LIVE"),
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
    "EmptyState.tsx",
    "SettingsPane.tsx",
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
    Media Studio + Skills & Plugins went LIVE in Lane C (Nov 25),
    Drop Inbox in PR #17, Voice in PR #18, Vault in PR #22 — so no
    live pane may carry a PLANNED label. The live panes must call
    their real APIs instead, and the Skills pane must show the
    SkillSpector score for each plugin."""
    assert "PLANNED — design preview." not in read_src(
        "components/StudioPane.tsx"
    )
    assert "PLANNED — design preview." not in read_src(
        "components/SkillsPane.tsx"
    )
    assert "PLANNED — design preview." not in read_src("components/VaultPane.tsx")
    # Drop Inbox went LIVE in PR #17, so it no longer carries the
    # "DESIGN APPROVED — not built yet." label — the live pane replaced it.
    # The live pane talks to the Drop Inbox API (status/items/draft/export).
    assert "api.dropInbox" in read_src("components/DropInboxPane.tsx")
    assert "TARGET — P2, not built yet." in read_src(
        "components/CitedSourcesPane.tsx"
    )
    studio = read_src("components/StudioPane.tsx")
    assert "api.media.banner" in studio
    assert "api.media.videoVertical" in studio
    assert "api.media.audioTrim" in studio
    skills_pane = read_src("components/SkillsPane.tsx")
    assert "api.plugins.list" in skills_pane
    assert "api.plugins.install" in skills_pane
    assert "SkillSpector" in skills_pane
    client = read_src("api/client.ts")
    assert "/api/media/banner" in client
    assert "/api/plugins/install" in client


def test_vault_pane_is_live_and_masked_only():
    """Vault went LIVE with the Lane A build: real add/list/delete
    against /api/vault, passwords masked only — no reveal, no copy of
    a password, no PLANNED label left on the pane."""
    vault = read_src("components/VaultPane.tsx")
    assert "PLANNED — design preview." not in vault
    assert "password_masked" in vault
    assert "••••••••" in vault
    assert "Pakka delete kar dun?" in vault
    assert "Reveal" not in vault
    assert "Copy password" not in vault
    assert "session-only" not in vault
    client = (SRC / "api" / "client.ts").read_text(encoding="utf-8")
    assert "vault:" in client
    assert "/api/vault" in client
    assert "confirm_again" in client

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
    # The chat composer has NO mic button at all (preview match,
    # Nov 26): no dead control, no "see the Voice section" pointer.
    assert 'className="mic"' not in app
    assert "Voice — see the Voice section" not in app
    assert "Voice — Coming Soon" not in app

def test_chat_keeps_stop_and_plain_replies():
    """P1 behaviour must survive the rebuild: real stages, Stop.
    Replies are plain (Teji, 2026-11-26 22:09): NO metadata footer,
    NO export link anywhere in a reply. The composer has suggestion
    chips + Clear, and the thread always scrolls to the newest."""
    app = read_src("App.tsx")
    assert "Stop" in app
    assert "Export chat" not in app
    assert "Export this answer" not in app
    assert "meta-strip" not in app
    assert "AnswerMeta" not in app
    assert "stage_label" in app
    assert "Check unpaid invoices" in app
    assert "chat-clear" in app
    assert "scrollHeight" in app
    # No fake percentage anywhere in the chat flow.
    assert "100%" not in all_src_text()


def test_uncited_answers_are_marked():
    """An answer that read nothing must be flagged, not look sourced.
    The "No sources" banner text itself is gone (Teji, 2026-11-26
    22:09 — replies are plain); the uncited state is carried by the
    .answer.uncited hook + the missing-evidence note."""
    app = read_src("App.tsx")
    assert "No sources — documents mein nahi mila" not in app
    assert "uncited" in app
    assert "Selected documents mein nahi mila" in app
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
    # The composer "+" button is gone (preview match) — upload is
    # drag-and-drop onto the thread, plus the Documents pane.
    assert "Upload a document (.txt / .md)" not in app
    assert "uploadChatFile" in app
    assert "onDrop" in app


def test_compact_design_tokens():
    """Compact UI redesign (Nov 2026) replaced the mock's light theme
    tokens (#f6f7f9 / #0f766e / #14181f) with the approved 60:30:10
    system: dark default, light opt-in. The tokens live in the new
    tokens.css, wired in through main.tsx."""
    tokens = (SRC / "tokens.css").read_text(encoding="utf-8")
    assert "#0b0d11" in tokens  # dark canvas
    assert "#10141b" in tokens  # dark surface (preview panel)
    assert "#151a23" in tokens  # dark card (preview panel2)
    assert "#4f8cff" in tokens  # dark accent
    assert "#f8fafc" in tokens  # light canvas
    assert "#2563eb" in tokens  # light accent
    assert "#22c55e" in tokens  # ok
    assert "#4ade80" in tokens  # LIVE green (preview)
    assert "#f59e0b" in tokens  # warn
    assert "#ef4444" in tokens  # danger
    assert "#38bdf8" in tokens  # running
    assert "tokens.css" in read_src("main.tsx")


def test_collapsible_sidebar_toggle():
    """Collapsible sidebar (Nov 25, rebased onto the compact UI):
    the toggle lives in the TOP BAR (preview match, Nov 26), state
    in the useCompactSidebar hook (224px sidebar <-> 60px rail,
    Ctrl+B, persisted in localStorage), and the rail keeps the
    first-letter tiles plus the Approvals pending-count badge. The
    toggle must not remove any section or the badge — the badge stays
    visible on its tile when collapsed."""
    sidebar = read_src("components/Sidebar.tsx")
    assert "onToggleCollapse" not in sidebar
    assert "collapse-btn" not in sidebar
    assert "nav-icon" in sidebar
    # Every section still renders its label and its status tag; the
    # Approvals count badge is still rendered (not deleted).
    assert "nav-label" in sidebar
    assert "STATUS_TAG[s.status]" in sidebar
    assert 's.id === "approvals" && approvalsPending > 0' in sidebar
    assert "rail-count" in sidebar
    hook = read_src("hooks/useCompactSidebar.ts")
    assert "ora-dot-sidebar-collapsed" in hook
    assert "localStorage.getItem" in hook
    assert "localStorage.setItem" in hook
    assert 'e.key.toLowerCase() !== "b"' in hook
    assert "1180" in hook
    app = read_src("App.tsx")
    assert "useCompactSidebar" in app
    assert '" nav-rail"' in app
    assert "sidebar-toggle" in app
    assert 'aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}' in app
    tokens = (SRC / "tokens.css").read_text(encoding="utf-8")
    assert "--sidebar-w: 224px" in tokens
    assert "--rail-w: 60px" in tokens
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".side.rail" in css
    assert ".app.nav-rail" in css


def test_mobile_sidebar_overlay():
    """Small screens (~390px): the sidebar is a hidden drawer opened
    by the hamburger, main content goes full width, and tapping the
    backdrop closes it. The collapsed desktop rail must not apply
    on small screens even if it was persisted — the drawer always
    renders expanded and its collapse toggle is hidden. The
    Inspector starts closed always (preview has no inspector column)
    — it never covers the chat on first load at any width."""
    app = read_src("App.tsx")
    assert "menu-btn" in app
    assert 'aria-label="Open navigation"' in app
    assert "side-open" in app
    assert 'className="backdrop"' in app
    # Inspector starts closed ALWAYS (preview has no inspector
    # column) — opened from the top-bar Activity button.
    assert "window.innerWidth >= 768" not in app
    assert "useState<boolean>(false)" in app
    hook = read_src("hooks/useCompactSidebar.ts")
    assert "MOBILE_WIDTH = 768" in hook
    assert "mobile ? false :" in hook
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "@media (max-width: 767px)" in css
    assert ".app.side-open .side { transform: none; }" in css
    assert ".sidebar-toggle { display: none; }" in css
    assert ".inspector {" in css


def test_package_json_untouched():
    """The UI rebuild must not change dependencies — the vite upgrade
    (PR #10, merged 2026-11-24) is the version now on main."""
    pkg = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    assert pkg["devDependencies"]["vite"] == "^8.3.8"
    assert pkg["devDependencies"]["@vitejs/plugin-react"] == "^6.0.0"
    assert pkg["dependencies"]["react"] == "^18.3.1"


def test_approval_history_hides_raw_selector():
    """PR #35's no-raw-selector rule also covers History: the pane
    renders the human line (displayApprovalWhat), never a.what raw."""
    pane = read_src("components/ApprovalsPane.tsx")
    assert "displayApprovalWhat" in pane
    assert "<b>{a.what}</b>" not in pane
    card = read_src("components/ApprovalCard.tsx")
    assert "export function displayApprovalWhat" in card


def test_preview_match_plain_paper():
    """Preview-match pass (Nov 26): suggestion chips + Clear in the
    composer, pill switches in Scheduled/Skills, green Approve +
    filters in Approvals, plain-paper chat (no card/bubble around
    messages), top-bar collapse toggle, word theme label."""
    app = read_src("App.tsx")
    assert "chat-suggestions" in app
    assert "chat-chip" in app
    assert "chat-welcome" in app
    assert "sidebar-toggle" in app
    assert '{theme === "dark" ? "Light" : "Dark"}' in app
    assert "topbar-brand" not in app
    assert "Scheduler:" not in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".chat-chip" in css
    assert ".sched-switch" in css
    assert ".sys-switch" in css
    assert ".btn.approve" in css
    assert ".appr-filter" in css
    assert ".voice-record-btn" in css
    # Plain paper: the user bubble + answer card backgrounds are gone.
    assert "var(--user-bubble)" not in css
    assert ".answer.uncited" not in css
    tasks = read_src("components/ScheduledTasksPane.tsx")
    assert "sched-switch" in tasks
    assert 'className="switch"' not in tasks
    skills = read_src("components/SkillsPane.tsx")
    assert "sys-switch" in skills
    # No Enable/Disable TEXT BUTTON anymore — the words survive only
    # in the switch's title / aria-label, never as button content.
    assert ">Disable<" not in skills
    assert ">Enable<" not in skills
    card = read_src("components/ApprovalCard.tsx")
    assert "btn approve" in card
    pane = read_src("components/ApprovalsPane.tsx")
    assert "appr-filter" in pane
    assert "Decided" in pane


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


def test_empty_states_four_kinds_distinct():
    """Spec 9b: first-use / cleared / no-results / error must look
    different, and a failed load must never look like a true empty.
    One shared component carries the four kinds; every converted
    pane uses it, gates on loading, and the error kind carries
    Retry. No pane may show a bare "No records" while loading."""
    empty = read_src("components/EmptyState.tsx")
    for kind in ("first-use", "cleared", "no-results", "error"):
        assert f'"{kind}"' in empty or f"'{kind}'" in empty, kind
    assert "Retry" in empty
    assert "No results for" in empty
    assert "data-kind" in empty
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    for kind in ("first-use", "cleared", "no-results", "error"):
        assert f".empty-state.kind-{kind}" in css, kind
    assert "No records" not in all_src_text()
    # Every converted pane renders EmptyState, never the old bare hint.
    for pane in (
        "DocumentsPane.tsx",
        "NotesPane.tsx",
        "MemoryPane.tsx",
        "ApprovalsPane.tsx",
        "ScheduledTasksPane.tsx",
        "DropInboxPane.tsx",
        "VaultPane.tsx",
        "DevicesPane.tsx",
        "SkillsPane.tsx",
    ):
        text = read_src(f"components/{pane}")
        assert "EmptyState" in text, pane
        assert 'kind="error"' in text, pane
        assert "onRetry" in text or "Retry" in text, pane
        assert "Loading…" in text, pane
        assert "loadError" in text, pane
    # No-results names the query and offers Clear search (search panes).
    docs = read_src("components/DocumentsPane.tsx")
    assert 'kind="no-results"' in docs
    assert "Clear search" in docs
    notes = read_src("components/NotesPane.tsx")
    assert 'kind="no-results"' in notes
    assert "Clear search" in notes
    # First-use vs cleared are told apart (a session that had items).
    assert "hadItems" in docs
    assert "hadItems" in notes


def test_settings_gear_and_six_pages():
    """Spec 12: the gear sits at the bottom of the left sidebar and
    opens six pages — General / Model / Notifications / Shortcuts /
    Privacy / About. The big three (approval mode, notifications,
    voice) sit on top of General with their current value at a
    glance; everything autosaves; the dangerous settings live at the
    bottom of Privacy with the delete rules from feature 11."""
    sidebar = read_src("components/Sidebar.tsx")
    assert "onOpenSettings" in sidebar
    assert 'aria-label="Settings"' in sidebar
    assert "settings-btn" in sidebar
    # The gear is in the bottom foot, not a nav row: Settings is not
    # in the SECTIONS list (still 14), only in the SectionId union.
    sections = read_src("sections.ts")
    assert '"settings"' in sections
    assert sections.count('id: "settings"') == 0
    settings = read_src("components/SettingsPane.tsx")
    for label in (
        "General",
        "Model",
        "Notifications",
        "Shortcuts",
        "Privacy",
        "About",
    ):
        assert f'"{label}"' in settings, label
    assert "Ask before acting" in settings
    assert "Change in Notifications" in settings
    assert "Saved ✓" in settings
    assert "Rotate desktop token" in settings
    assert "Delete all Dot data" in settings
    assert "Erase everything" in settings
    assert "type the owner" in settings.lower() or "Type the owner" in settings
    assert "two confirmations" in settings
    app = read_src("App.tsx")
    assert "SettingsPane" in app
    assert "onOpenSettings" in app
    assert 'section === "settings"' in app
    client = read_src("api/client.ts")
    assert "settings:" in client
    assert "/api/settings" in client
    assert "/api/settings/erase-all" in client
    assert "/api/models" in client
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".settings-btn" in css
    assert ".settings-nav" in css
    assert ".danger-zone" in css


def test_chat_starter_chips_from_real_documents():
    """Spec 9b, chat-empty: "Ask Dot anything about your documents."
    stays, and three real starter chips come from the user's actual
    files — first run only. No hardcoded invoice chips."""
    app = read_src("App.tsx")
    assert "Ask Dot anything about your documents." in app
    assert "starter-chip" in app
    assert "ora-dot-starters-done" in app
    assert "api.documents" in app
    assert "doc.title" in app
    # The three chips are built from the titles, not from hardcoded
    # strings — each question interpolates a real document title.
    assert "Summarise “${titles[0]}”" in app
    assert "What is in “${titles[1]}”?" in app
    assert "What are the key points in “${titles[2]}”?" in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".starter-chip" in css
