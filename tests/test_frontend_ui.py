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
    built on the browser's speech services. Live conversation's loop
    is wired (lane I, Nov 26: WebSocket mic -> agent turn -> TTS
    audio, barge-in live) but honestly gated — Start stays disabled
    until a local STT + TTS engine is installed, and no audio is
    ever sent to a cloud service instead. Nothing may pretend live
    conversation works without an engine."""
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
    # Live conversation: the loop is wired, and honestly gated on a
    # local engine — the old "Coming Soon" box is gone, and Start is
    # disabled without an engine (never a fake live button).
    assert "Live conversation — Coming Soon" not in voice
    assert "Start live conversation" in voice
    assert "engine_available" in voice
    # The pane shows the backend's honest reason ("Not available
    # yet: <note>") when no engine is installed — the note text
    # itself ("No local speech engine…") lives in the API response
    # and is asserted in test_live_voice_loop.py.
    assert "Not available yet" in voice
    # The loop itself lives in the shared hook (also used by the
    # composer, spec 15) — the WS URL and WebSocket live there, not
    # in the pane.
    hook = read_src("hooks/useLiveVoice.ts")
    assert "/api/voice/live" in hook
    assert "WebSocket" in hook
    assert "conversation_id" in hook
    # The published latency is shown, honestly (p95 null until a
    # real turn is measured).
    assert "Voice latency on this PC" in voice
    assert "no voice turn measured yet" in voice
    # The chat composer now HAS voice (spec 15, Nov 26) — the old
    # "no mic button at all" rule is superseded on purpose: a small
    # line-icon mic (dictation) + filled waveform (live voice) live
    # in the composer, and the dead "Coming Soon" pointer is gone.
    assert "ComposerVoice" in app
    assert "Voice — see the Voice section" not in app
    assert "Voice — Coming Soon" not in app
    assert "Live conversation — Coming Soon" not in app


def test_composer_voice_spec_15():
    """Presentation guide spec 15 (Week 4): the mic lives INSIDE
    the chat page, in the composer — small line-icon mic for
    dictation + filled waveform for live voice, never a full-screen
    orb as default. Spoken replies appear as TEXT in the thread,
    the user can interrupt Dot, and End / Mute / Type instead are
    always visible while live. Mic on only when tapped."""
    composer = read_src("components/ComposerVoice.tsx")
    app = read_src("App.tsx")
    hook = read_src("hooks/useLiveVoice.ts")
    # Two inline-SVG buttons (no emoji icons): line-icon mic for
    # dictation, filled waveform bars for live voice.
    assert '"Dictate"' in composer
    assert '"Stop dictation"' in composer
    assert 'aria-label="Live voice"' in composer
    assert "<svg" in composer
    # Dictation: tap to toggle; the transcript lands in the input
    # box (App appends it), it is never auto-sent.
    assert "SpeechRecognition" in composer
    assert "onDictated" in composer
    assert "setInput" in app
    # STT language chip next to the mic (hi-IN / pa-IN included).
    assert "stt-chip" in composer
    assert "ASR_LANGUAGES" in composer
    # Live voice: the shared loop, started only on tap; the button
    # stays disabled without a local engine.
    assert "useLiveVoice" in composer
    assert "live.start()" in composer
    assert "engine_available" in composer
    # While live: state + level meter + End / Mute / Type instead
    # always visible; Type instead ends live and focuses the input.
    assert "End" in composer
    assert "Mute" in composer
    assert "Type instead" in composer
    assert "level-meter" in composer
    assert "onTypeInstead" in composer
    assert "inputRef.current?.focus()" in app
    # Spoken turns land in the thread as text: user transcript +
    # Dot's reply both appended to chat, and the reply carries the
    # open conversation id (backend: reply_text.conversation_id).
    assert "onVoiceUser" in composer
    assert "onVoiceReply" in composer
    assert 'role: "user"' in app
    assert 'role: "assistant"' in app
    assert "conversation_id" in hook
    # While live, the text composer is disabled — the voice turn
    # owns the one-active-run slot.
    assert "liveVoiceActive" in app
    # No dead "Coming Soon" anywhere in the composer voice UI.
    assert "Coming Soon" not in composer
    assert "Coming Soon" not in app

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
