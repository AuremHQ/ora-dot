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


# --- Lane M: approval card into the thread + diff + file card (Nov 2026) ---

def test_in_thread_approval_card():
    """Spec 1: the approval card renders inline at the turn that
    triggered it; the bottom dock is only the fallback for approvals
    arriving in another section. The run id stamped on the assistant
    message is what attaches a card to its turn; approvals the run
    opened arrive with the run result, not only via the poll."""
    app = read_src("App.tsx")
    assert "inThreadForRun(m.run_id)" in app
    assert "inThreadForRun(running.run_id)" in app
    assert "fallbackInThread" in app
    assert "run_id: s.run_id" in app
    assert "pending_approvals" in app
    assert "in-thread-approval" in app
    # The dock stays — as the fallback, excluding cards already
    # rendered in the thread.
    assert "approval-dock" in app
    assert "firstWaiting" in app
    assert "!inThreadIds.has(a.id)" in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".in-thread-approval" in css


def test_approval_input_guard():
    """Spec 1, the dangerous failure: the card never steals focus
    and never auto-focuses Approve; every Approve activation inside
    300 ms of the card appearing is ignored."""
    card = read_src("components/ApprovalCard.tsx")
    assert "INPUT_GUARD_MS = 300" in card
    assert "guardPassed()" in card
    # No autoFocus prop anywhere (the word appears only in the
    # header comment explaining the rule).
    assert "autoFocus=" not in card and "autoFocus}" not in card
    # The only .focus() calls are the trap's, inside the Tab handler:
    # they move focus between buttons the user already tabbed into —
    # never a focus grab on mount.
    assert card.count(".focus()") == 2
    assert "onCardKeyDown" in card
    # The guard gates every Approve path, including the delete
    # second-confirmation and "don't ask again".
    assert card.count("if (guardPassed())") >= 3
    app = read_src("App.tsx")
    assert "autoFocus" not in app or "setupName" in app  # setup only


def test_approval_diff_view():
    """Spec 19: every file write shows a unified diff — summary on
    the card, full diff behind Details, and the decided card keeps
    the diff as its receipt. Per-file accept falls out of the design
    (one card per write_file call); there is no Accept-all button."""
    card = read_src("components/ApprovalCard.tsx")
    assert "DiffView" in card
    assert "diff-summary" in card
    assert "See changes" in card
    assert "diff-view" in card
    assert "diff-add" in card and "diff-del" in card
    assert "Accept all" not in card
    client = read_src("api/client.ts")
    assert "ApprovalDiff" in client
    assert "diff?: ApprovalDiff | null" in client
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".diff-view" in css
    assert ".diff-add" in css
    assert ".diff-del" in css


def test_approval_deny_with_reason_and_dont_ask():
    """Spec 1 buttons: Approve / Approve + don't ask this kind /
    Deny with reason. The grant covers one exact target only, is
    revocable in the Approvals pane, and is never offered for
    deletes."""
    card = read_src("components/ApprovalCard.tsx")
    assert "Approve + don&apos;t ask this kind again" in card
    assert "grant_scope" in card
    assert "Revoke it in Approvals" in card
    assert "Deny" in card
    assert "Why not? (optional)" in card
    assert "Confirm deny" in card
    assert 'approval.kind !== "delete"' in card
    client = read_src("api/client.ts")
    assert "dont_ask_again" in client
    assert "reason" in client
    assert "StandingGrant" in client
    assert "/api/approvals/grants" in client
    pane = read_src("components/ApprovalsPane.tsx")
    assert "Don&apos;t ask again" in pane
    assert "Revoke — ask again" in pane


def test_file_card_one_pattern():
    """Spec 5b: ONE file-card pattern for Drop Inbox export, browser
    downloads, and media outputs. Never auto-downloads: the file only
    downloads when Download is tapped, and a failure shows Retry.
    NOTE (rebase onto main 88cb8558): the chat-export leg is GONE —
    #45 removed the Export buttons and its test forbids them, so the
    App.tsx staging (exportCards/stageExportCard) was dropped with
    the buttons. FileCard itself + its three pane usages survive."""
    assert (SRC / "components" / "FileCard.tsx").exists()
    file_card = read_src("components/FileCard.tsx")
    assert "Download" in file_card
    assert "Open" in file_card
    assert "Retry" in file_card
    assert "Saved to Downloads" in file_card
    assert "size unknown" in file_card
    app = read_src("App.tsx")
    assert "downloadText" not in app  # staging replaced auto-download
    assert "FileCard" in read_src("components/DropInboxPane.tsx")
    assert "FileCard" in read_src("components/BrowserAgentPane.tsx")
    assert "FileCard" in read_src("components/StudioPane.tsx")
    client = read_src("api/client.ts")
    assert "/api/files/download" in client
    assert "/api/files/info" in client
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".file-card" in css


def test_focus_trap_esc_ctrl_z():
    """G47: focus trap + Esc on cards; Ctrl+Z undoes the last Dot
    write. Esc never decides the approval — it leaves the card and
    returns focus to the composer. Ctrl+Z never fires while typing
    (native text undo keeps working there)."""
    card = read_src("components/ApprovalCard.tsx")
    assert "onEscape" in card
    assert '"Escape"' in card
    assert '"Tab"' in card
    assert "onCardKeyDown" in card
    app = read_src("App.tsx")
    assert "composerRef" in app
    assert "onEscape={() => composerRef.current?.focus()}" in app
    assert 'e.key.toLowerCase() !== "z"' in app
    assert "isContentEditable" in app
    assert "handleUndo(last.id)" in app


def test_files_api_router_registered():
    """The file-card download endpoint exists server-side and is
    wired into the app."""
    api_files = (ROOT / "backend" / "ora_dot" / "api" / "files.py")
    assert api_files.exists()
    text = api_files.read_text(encoding="utf-8")
    assert "/api/files/download" in text
    assert "/api/files/info" in text
    assert "never downloadable" in text
    main = (ROOT / "backend" / "ora_dot" / "main.py").read_text(
        encoding="utf-8")
    assert "files_router" in main
