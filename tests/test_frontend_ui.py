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

# The 15 sidebar sections, in the brief's order, with their honest tag.
# (Lane G adds Connectors as the 15th, LIVE.)
SECTIONS = [
    ("Chat", "LIVE"),
    ("Approvals", "LIVE"),
    # Phase 2 (Dot Automations): the section was renamed
    # "Scheduled Tasks" -> "Triggers" (id stays "tasks").
    ("Triggers", "LIVE"),
    ("Documents & Links", "LIVE"),
    ("Drop Inbox", "LIVE"),
    ("Secrets", "LIVE"),
    ("Memory", "LIVE"),
    ("Notes", "LIVE"),
    ("Devices", "LIVE"),
    ("Cited Sources", "TARGET"),
    ("Voice", "LIVE"),
    ("Activity", "LIVE"),
    ("Media Studio", "LIVE"),
    ("Skills & Plugins", "LIVE"),
    ("Connectors", "LIVE"),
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
    "ConnectorsPane.tsx",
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
    assert len(SECTIONS) == 15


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
    # T11 Secrets: the pane is headed "Secrets", lists the accounts
    # table (platform / id / masked password) with an Edit action,
    # and the client carries the edit + card-save calls.
    assert "Secrets" in vault
    assert "Accounts" in vault
    assert "Edit" in vault
    assert "edit:" in client
    assert "/api/vault/card-credential" in client
    card = read_src("components/ApprovalCard.tsx")
    assert "Save in Secrets" in card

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
    # The live-voice button was renamed to "Jarvis P2P realtime talk"
    # (stale pin, brand/label change already shipped).
    assert 'aria-label="Jarvis P2P realtime talk"' in composer
    assert "<svg" in composer
    # Dictation: tap to toggle; the transcript lands in the input
    # box (App appends it), it is never auto-sent.
    assert "SpeechRecognition" in composer
    assert "onDictated" in composer
    assert "setInput" in app
    # STT language choice (hi-IN / pa-IN included) now lives in the
    # Voice pane, not the composer (moved; stale composer pin).
    assert "ASR_LANGUAGES" in read_src("components/VoicePane.tsx")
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


def test_voice_local_engines_honest():
    """Lane E (Nov 26): local STT/TTS exist when installed, and the
    pane says so — with the echo-guard measurement and the Kokoro
    block stated plainly. Live conversation's loop is wired (lane I,
    Nov 26): the pane's live section starts only when a local engine
    is installed — single turns still work the same either way."""
    voice = read_src("components/VoicePane.tsx")
    client = read_src("api/client.ts")
    # Local read-aloud + local PTT controls exist.
    assert "Speak with local voice" in voice
    assert "Hold to talk (local)" in voice
    assert "Listening (local)… release to send" in voice
    assert "Retry local voice" in voice
    # The engines section reports what is actually installed.
    assert "Local voice engines" in voice
    assert "Kokoro: blocked" in voice
    # Echo guard: measured, with the spike baseline next to it.
    assert "Echo guard" in voice
    assert "8–37" in voice
    # Silero VAD (Part E G40): the second layer next to the echo guard.
    assert "Voice activity (VAD)" in voice
    assert "Silero VAD" in voice
    # Local audio never leaves the PC and is never stored.
    assert "never leaves" in voice
    assert "never stored" in voice
    # The API surface exists, and the live loop is wired (lane I) —
    # honestly gated on a local engine, never claimed without one.
    assert "/api/voice/engines" in client
    assert "/api/voice/speak" in client
    assert "/api/voice/transcribe" in client
    assert "/api/voice/echo" in client
    assert "Live conversation — Live" not in voice
    # The old "Coming Soon" box is gone (lane I): the live section
    # is real now — Start stays disabled without an engine instead.
    assert "Live conversation — Coming Soon" not in voice
    assert "Start live conversation" in voice

def test_chat_keeps_stop_and_plain_replies():
    """P1 behaviour must survive the rebuild: real stages, Stop.
    Replies are plain (Teji, 2026-11-26 22:09): NO metadata footer,
    NO export link anywhere in a reply. The composer has suggestion
    chips + Clear, and the thread always scrolls to the newest."""
    app = read_src("App.tsx")
    assert "Stop" in app
    # Preview match (#45): no per-answer export, no metadata footer
    # in a reply — the per-answer exportMessage is gone for good.
    assert "Export chat" not in app
    assert "Export this answer" not in app
    assert "meta-strip" not in app
    assert "AnswerMeta" not in app
    # Dot v2 chat table-stakes (lane B): the chat-level Export lives
    # in ChatExportMenu (Markdown / Word / PDF) in the composer
    # tools row — the export itself still exists, just not per-answer.
    assert "ChatExportMenu" in app
    export_menu = read_src("components/ChatExportMenu.tsx")
    assert "Export chat" in export_menu
    assert "Markdown (.md)" in export_menu
    assert "Word (.docx)" in export_menu
    assert "PDF" in export_menu
    assert "stage_label" in app
    assert "Check unpaid invoices" in app
    assert "chat-clear" in app
    assert "scrollHeight" in app
    # No fake percentage anywhere in the chat flow (App.tsx).
    # CSS sizes like width: "100%" in popups are layout, not progress.
    assert "100%" not in app


def test_chat_table_stakes_ui():
    """Dot v2 chat table-stakes (lane B): edit / regenerate / copy,
    drag-drop attach, auto-title (backend), projects, custom
    instructions, prompt library, Markdown answers, temporary
    chats, onboarding — all wired in the chat UI."""
    app = read_src("App.tsx")
    # 1.12 / 1.13 — edit + regenerate + copy on every message.
    assert "Regenerate" in app
    assert "regenerateFrom" in app
    assert "saveEdit" in app
    assert "Save & re-run" in app
    assert "copyMessage" in app
    assert '"Copied"' in app
    # 1.17 — drag-drop attaches files to the turn (multi-file).
    assert "addAttachmentFiles" in app
    assert "attach-chip" in app
    # Spec 23 — preview chips: name, size, thumbnail, per-file
    # "Just this message" vs "Add to Documents", × to remove;
    # drop, paste, and the + picker all feed the same chips.
    assert "attach-thumb" in app
    assert "attach-size" in app
    assert "attach-dest" in app
    assert "Just this message" in app
    assert "Add to Documents" in app
    assert "removeAttachment" in app
    assert "setAttachmentDestination" in app
    assert "onPaste" in app
    assert "clipboardData" in app
    assert "createObjectURL" in app
    assert "revokeObjectURL" in app
    # Images are read now (OCR first, VLM second), never guessed.
    assert "vision_read_image" in app
    styles = read_src("styles.css")
    assert ".attach-thumb" in styles
    assert ".attach-dest" in styles
    # G8 — clipboard write: one engine for copy message, copy last
    # answer, copy code, copy table; "Copied" only on a real write.
    clipboard = read_src("clipboard.ts")
    assert "copyTextToClipboard" in clipboard
    assert "navigator.clipboard.writeText" in clipboard
    assert "execCommand" in clipboard
    assert "copyLastAnswer" in app
    assert "Copy last answer" in app
    assert "copyTextToClipboard" in app
    markdown = read_src("components/Markdown.tsx")
    assert "Copy table" in markdown
    assert "copy-table" in markdown
    assert "tableToTsv" in markdown
    assert "copyTextToClipboard" in markdown
    # 1.14 — temporary (incognito) chats.
    assert "Temporary" in app
    assert "temporary ? null : conversationId" in app
    # 1.6 — projects bar above the thread.
    assert "ProjectsBar" in app
    assert "projects-bar" in read_src("styles.css")
    # 1.16 — prompt library in the composer.
    assert "PromptLibrary" in app
    # 1.21 — clean export menu (see test_chat_keeps_stop_and_export).
    assert "ChatExportMenu" in app
    # 11.11 — first-run guided onboarding, once.
    assert "Onboarding" in app
    assert "ONBOARDING_KEY" in app
    # 1.11 — Markdown answers (tables, code, LaTeX) via StructuredAnswer.
    structured = read_src("components/StructuredAnswer.tsx")
    assert "Markdown" in structured
    markdown = read_src("components/Markdown.tsx")
    assert "marked" in markdown
    assert "DOMPurify" in markdown
    assert "katex" in markdown
    assert "highlightElement" in markdown
    assert "Copy code" in markdown
    # 1.10 — custom instructions + persona live in the Profile pane.
    profile_pane = read_src("components/ProfilePane.tsx")
    assert "Custom instructions" in profile_pane
    assert "persona" in profile_pane.lower()
    # Message ids (edit/regenerate target one exact message).
    client = read_src("api/client.ts")
    assert "regenerate" in client
    assert "editMessage" in client
    assert "conversations" in client
    assert "projects" in client
    assert "prompts" in client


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
    """Approvals: Approve starts a 24-hour Undo (lane K, 4.7 — the
    old 60-second window was too short to be useful); the countdown
    only starts after Approve, from the server's undo_until."""
    card = read_src("components/ApprovalCard.tsx")
    assert "remaining: 60" not in card  # the window lives in App state
    assert "formatCountdown" in card
    assert "Undo" in card
    assert "24h Undo" in card
    app = read_src("App.tsx")
    assert "remaining: 60" not in app  # computed from undo_until now
    assert "undo_until" in app
    # The countdown formats hours now (24h window): H:MM:SS above
    # one hour, MM:SS below it.
    assert "3600" in card


def test_upload_and_links_present():
    """Upload (.txt/.md, button + drag-and-drop) and the Links preview.

    Spec 23 changed the chat + button: it no longer uploads a
    document immediately — it opens the same attach flow as a drop
    or paste (preview chip above the composer), and the chip's
    "Add to Documents" choice uploads it at send. The Documents
    pane still takes .txt/.md directly (asserted above)."""
    docs = read_src("components/DocumentsPane.tsx")
    assert "accept=\".txt,.md\"" in docs
    assert "dragging" in docs
    assert "Add link" in docs
    assert "PLANNED — design preview." in docs
    app = read_src("App.tsx")
    assert "Attach a file or image" in app
    assert "Add to Documents" in app
    # The old immediate-upload "+" is gone (preview match): the +
    # now opens the attach-chip flow, and drop still lands on the
    # thread via onDrop — uploadChatFile went with the old flow.
    assert "Upload a document (.txt / .md)" not in app
    assert "uploadChatFile" not in app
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
    assert "#85CED1" in tokens  # dark accent (Aqua, current brand)
    assert "#f8fafc" in tokens  # light canvas
    assert "#2D4B59" in tokens  # light accent (Deep Tide, current brand)
    assert "#22c55e" in tokens  # ok
    assert "#4ade80" in tokens  # LIVE green (preview)
    assert "#CD7F32" in tokens  # warn (Bronze, current brand)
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
    assert '"Expand sidebar"' in app and '"Collapse sidebar"' in app
    assert "sidebarHidden || sidebarCollapsed" in app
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


def test_api_errors_surface_server_message():
    """Lane K (4.6/5.4): the shared req() helper shows the server's
    own error text — a bare "HTTP 400" would hide the honest
    "runs on Windows only" / CAPTCHA hand-off the backend wrote."""
    src = read_src("api/client.ts")
    assert "data.error" in src
    assert "HTTP ${r.status}" in src  # kept as the fallback only
def test_connectors_pane_gates_sends_and_hides_credentials():
    """Lane G: the Connectors pane never asks for a Google password
    in text, and its Send/Draft buttons say they need approval —
    nothing is sent without the approval card."""
    pane = (SRC / "components" / "ConnectorsPane.tsx").read_text(
        encoding="utf-8")
    assert "never sees your password" in pane
    assert "needs approval" in pane
    assert "Pakka" in pane  # deletes ask twice, like the Vault pane
    # No password field anywhere: the pane never collects a password.
    assert 'type="password"' not in pane


def test_chat_history_panel_wired():
    """Lane C (Dot v2 1.5/1.8/1.9/1.22): the Past-chats panel exists,
    is opened from the chat composer actions (no new sidebar section
    — the 14 stay), and the API client carries every history call.
    Import previews before it writes; delete-forever needs the chat
    in trash plus a second, separate click."""
    panel = read_src("components/ChatHistoryPanel.tsx")
    assert "Search all chats" in panel
    assert "Import chats" in panel
    assert "Import selected" in panel
    assert "Pakka delete?" in panel
    assert "Restore" in panel
    assert "dangerouslySetInnerHTML" not in panel  # snippets render safe
    client = read_src("api/client.ts")
    for call in ("conversations: {", "list:", "search:", "patch:",
                 "trash:", "restore:", "remove:", "branch:",
                 "importPreview:", "importConfirm:"):
        assert call in client, call
    app = read_src("App.tsx")
    assert "Past chats" in app
    assert "ChatHistoryPanel" in app
    assert "Branch from here" in app
    assert "openConversation" in app
    assert "handleBranch" in app
    # No new sidebar section: the panel lives inside the chat view
    # (the 14 sections are asserted by
    # test_all_sections_present_with_status).
    sections = read_src("sections.ts")
    assert '"history"' not in sections
    assert "ChatHistory" not in sections
    styles = (SRC / "styles.css").read_text(encoding="utf-8")
    for cls in (".hist-panel", ".hist-search", ".hist-filter",
                ".import-preview", ".msg-branch"):
        assert cls in styles, cls


def test_chat_history_api_routes_registered():
    """Lane C routes exist on chat_router (the router guard in
    test_migrations.py asserts the full path list)."""
    api = (ROOT / "backend" / "ora_dot" / "api" / "__init__.py").read_text(
        encoding="utf-8")
    for route in ('"/api/conversations"', '"/api/conversations/search"',
                  '"/api/conversations/import/preview"',
                  '"/api/conversations/import/confirm"',
                  '"/api/conversations/{conversation_id}/trash"',
                  '"/api/conversations/{conversation_id}/restore"',
                  '"/api/conversations/{conversation_id}/branch"'):
        assert route in api, route


def test_approval_history_hides_raw_selector():
    """PR #35's no-raw-selector rule also covers History: History
    renders the full ApprovalCard (which rewrites raw selectors via
    displayApprovalWhat) — never a.what raw, never a bare div."""
    pane = read_src("components/ApprovalsPane.tsx")
    assert "<ApprovalCard" in pane
    assert "<b>{a.what}</b>" not in pane
    assert '<div key={a.id} className="card">' not in pane
    card = read_src("components/ApprovalCard.tsx")
    assert "export function displayApprovalWhat" in card


def test_approval_history_has_undo_button():
    """History renders the same ApprovalCard as the waiting list, with
    Undo wired: an executed approval inside its 24h window shows an
    Undo button + countdown; a non-undoable one says so plainly
    instead of faking an undo."""
    pane = read_src("components/ApprovalsPane.tsx")
    # Waiting list + History: exactly two card render sites.
    assert pane.count("<ApprovalCard") == 2
    history = pane.split(">History</h3>", 1)[1]
    assert "<ApprovalCard" in history
    assert "onUndo={() => onUndo(a.id)}" in history
    card = read_src("components/ApprovalCard.tsx")
    assert 'onClick={onUndo}' in card
    assert "This action cannot be undone" in card


# --- Approve button fix (Nov 29, 2026) -------------------------------
# Teji: the Approve tap looked dead — approve() runs the action inside
# the POST (a 30s ping = a 30s round-trip), the row stays "pending"
# until it finishes, and nothing visual happened in the meantime.
# The fix is optimistic: the button changes colour + label in the
# same tick as the click, the card vanishes from the thread once the
# decision lands, and a "Successfully done" note appears. A failed
# call reverts the button and shows the error instead of vanishing.


def test_approve_button_instant_feedback():
    """The Approve click sets the deciding state synchronously, in
    the click handler itself — before any network call — and the
    button turns amber ("working") with an "Approving…" label while
    the request is in flight."""
    card = read_src("components/ApprovalCard.tsx")
    # Optimistic state exists and is set before the handler is called.
    assert '"approving" | "denying" | null' in card
    assert 'setDeciding(kind)' in card
    assert 'decide("approving", () => onApprove(allowCreds))' in card
    # The pending button shows the working state while deciding.
    assert '"Approving…"' in card
    assert '"btn approve working"' in card
    assert 'disabled={deciding !== null}' in card
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".btn.working" in css
    assert "var(--warn)" in css


def test_approve_button_reverts_on_failure():
    """A failed approve must not leave the button stuck amber: the
    card reports the outcome, and a false result (or a thrown
    error) clears the deciding state so the button goes back to
    green and the user can tap again."""
    card = read_src("components/ApprovalCard.tsx")
    assert "if (ok === false) setDeciding(null)" in card
    assert ".catch(() => setDeciding(null))" in card
    assert "} catch {\n      setDeciding(null);\n    }" in card
    app = read_src("App.tsx")
    # handleApprove reports success/failure to the card.
    assert "async function handleApprove(" in app
    assert "): Promise<boolean> {" in app
    assert 'setError(res.error || "Could not approve.")' in app
    assert "return false;" in app
    assert "return true;" in app


def test_decided_card_vanishes_from_thread():
    """After a decision lands, the card must disappear from the chat
    thread: inThreadForRun only renders approvals still waiting
    (pending / awaiting_second) — a decided card is gone from the
    thread (it stays reachable in Approvals → History, where Undo
    lives)."""
    app = read_src("App.tsx")
    assert '(a.status === "pending" || a.status === "awaiting_second")' in app
    assert "a.run_id === runId" in app
    # The dock + ApprovalsPane waiting list already filter the same
    # way, so the card vanishes there too.
    assert 'a.status === "pending" || a.status === "awaiting_second"' in app


def test_approve_shows_success_note():
    """On a successful approve, a plain "Successfully done" note
    appears next to the error banner and clears itself after a few
    seconds; a delete's first confirmation gets no success note —
    nothing has run yet (it waits for the second confirmation)."""
    app = read_src("App.tsx")
    assert 'showSuccess(' in app
    assert '✓ Successfully done — ${displayApprovalWhat(next)}' in app
    assert 'if (next.status === "executed")' in app
    assert 'className="success"' in app
    assert 'role="status"' in app
    assert "window.setTimeout(() => setSuccessNote(\"\"), 6000)" in app
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".success" in css
    assert "var(--ok)" in css


def test_deny_shares_instant_feedback():
    """Deny shares the same path, so it gets the same instant
    treatment: Confirm deny turns amber with "Denying…" in the same
    tick, reverts on failure, and a landed denial shows a "Denied"
    confirmation while the card vanishes."""
    card = read_src("components/ApprovalCard.tsx")
    assert 'decide("denying", () => onReject(denyReason))' in card
    assert '"Denying…"' in card
    assert '"btn primary working"' in card
    assert "busy={deciding === \"denying\"}" in card
    assert "busy?: boolean" in card
    app = read_src("App.tsx")
    assert "async function handleReject(id: number, reason?: string): Promise<boolean> {" in app
    assert 'showSuccess(`Denied — ${displayApprovalWhat(res.approval!)}`)' in app


def test_approve_handlers_report_boolean():
    """Both decision handlers return a boolean the card can act on:
    handleApprove / handleReject resolve true only when the decision
    landed, false on every failure path (API error, Hello failure,
    thrown error) — never a bare return that leaves the card
    guessing."""
    app = read_src("App.tsx")
    assert app.count("return false;") >= 3
    assert app.count("return true;") >= 2
    # The card's decide() helper treats a false promise as failure.
    card = read_src("components/ApprovalCard.tsx")
    assert "onApprove: (credentialAuthorized: boolean, dontAskAgain?: boolean) => void | Promise<boolean>;" in card
    assert "onReject: (reason?: string) => void | Promise<boolean>;" in card


def test_panes_pass_approve_outcome_to_card():
    """The boolean must survive the panes between App and the card:
    ApprovalsPane + BrowserAgentPane declare Promise<boolean>
    handlers, and the Browser Agent pane's wrappers return the
    outcome (after resuming the run, as before) instead of swallowing
    it — otherwise a failed approve through those panes would leave
    the card stuck amber."""
    pane = read_src("components/ApprovalsPane.tsx")
    assert ") => Promise<boolean>;" in pane
    assert "onApprove: (" in pane
    assert "onReject: (id: number, reason?: string) => Promise<boolean>;" in pane
    agent_pane = read_src("components/BrowserAgentPane.tsx")
    assert "onApprove: (" in agent_pane
    assert ") => Promise<boolean>;" in agent_pane
    assert "onReject: (id: number, reason?: string) => Promise<boolean>;" in agent_pane
    assert "const ok = await onApprove(" in agent_pane
    assert "const ok = await onReject(" in agent_pane
    assert agent_pane.count("return ok;") >= 2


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
    # Uncited answers stay plain paper: no border card, just weaker.
    uncited = css.split(".answer.uncited", 1)[1].split("}", 1)[0]
    assert "border-left: 0" in uncited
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
        check=False,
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
    # in the SECTIONS list (15 on current main), only in the SectionId union.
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
# --- Part E Week 1 (static checks; the runtime behaviour is proven
# by the Playwright run in the lane dir) --------------------------

def test_part_e_failure_card_and_trace_present():
    """Spec 8/18/20: the failure card, the live trace lines and the
    collapsed receipt exist in the chat UI; the card is amber (not
    red) and offers Retry / Try another way / Details."""
    app = read_src("App.tsx")
    assert "FailureCard" in app
    # SPEC CHANGE (PR #157, Dec 15): the collapsed "Steps taken"
    # receipt was removed from the chat on purpose (plain replies; see
    # test_reply_routing_dec15::test_chat_dom_has_no_ran_timing_steps_blocks).
    # Old pin: "trace-receipt" and "Steps taken" present. New pin: absent.
    # The live trace lines stay.
    assert "trace-receipt" not in app
    assert "Steps taken" not in app
    assert "trace-live" in app
    card = read_src("components/FailureCard.tsx")
    assert "Open Ollama" in card
    assert "Try another way" in card
    assert "didn&apos;t work twice" in card
    assert "Details" in card
    assert "Retry" in card
    assert "failure-card" in read_src("styles.css")


def test_part_e_live_region_and_reduced_motion():
    """G46: the stream is a live region, the thread is a log, and
    prefers-reduced-motion stops the blinking cursor."""
    app = read_src("App.tsx")
    assert 'aria-live="polite"' in app
    assert 'role="log"' in app
    styles = read_src("styles.css")
    assert "@media (prefers-reduced-motion: reduce)" in styles
    assert ".live-cursor { animation: none; }" in styles


def test_part_e_error_boundary_keeps_sidebar():
    """Spec 21: the boundary wraps the main chat column only — the
    sidebar lives outside it — with the exact fallback copy."""
    app = read_src("App.tsx")
    assert "<ErrorBoundary>" in app
    assert "</ErrorBoundary>" in app
    # The sidebar is rendered before the boundary opens.
    assert app.index("<Sidebar") < app.index("<ErrorBoundary>")
    boundary = read_src("components/ErrorBoundary.tsx")
    assert "Dot&apos;s screen hit a snag. Your chats are safe." in boundary
    assert "Reload" in boundary
    assert "Copy error" in boundary


def test_part_e_meter_shows_exact_when_tokenizer_real():
    """G25: the meter shows a plain number when the count is exact
    and ≈ only for the estimate."""
    app = read_src("App.tsx")
    assert 'ctxUsage.exact ? "" : "≈ "' in app


def test_part_e_no_toast_for_errors():
    """Spec 8: never a toast for an error — no toast call anywhere
    in the chat UI, and the failure card is the error surface."""
    assert "toast(" not in all_src_text().lower()
    assert "Notification(" not in all_src_text()


def test_stop_does_not_clear_running_before_poll_sees_cancelled():
    """Lane A (1.15): Stop must not setRunning(null) itself. The
    poll loop owns the terminal transition — its next tick sees the
    run "cancelled" and appends the partial reply + marker to the
    thread. Clearing running in stop() tears the poll interval down
    first and the partial reply vanishes from the thread until a
    reload (caught by Playwright, 2026-11-27)."""
    app = read_src("App.tsx")
    start = app.index("async function stop()")
    end = app.index("\n  }\n", start)
    body = app[start:end]
    assert "streamCancelRef.current?.()" in body
    assert "api.chatStop" in body
    # The call form (with semicolon) — the explanatory comment
    # names setRunning(null) in prose, so assert the call, not
    # the bare name.
    assert "setRunning(null);" not in body
    assert "do NOT setRunning(null)" in body


def test_model_select_renders_below_the_boundary():
    """Spec 21: the model picker's .map must run in its own
    component's render (a descendant of the ErrorBoundary), never
    in App's render. A map in App's own function body throws
    ABOVE the boundary — no boundary can catch an error from the
    component that renders it — and the whole page whites out
    instead of the fallback (caught by Playwright, 2026-11-27)."""
    app = read_src("App.tsx")
    assert "installedModels.map" not in app
    assert "<ModelSelect" in app
    picker = read_src("components/ModelSelect.tsx")
    assert "models.map((m)" in picker
    assert 'className="model-select"' in picker


def test_section_backbar_returns_to_chat():
    """Back button in every sidebar-opened window (Teji, 2026-11-29):
    opening any section left no way back to the main chat screen.
    One shared bar above the section — outside the scrolling
    .section so it never scrolls away — returns to chat."""
    app = read_src("App.tsx")
    assert 'className="section-backbar"' in app
    assert 'section !== "chat"' in app
    assert 'aria-label="Back to chat"' in app
    assert 'setSection("chat")' in app
    assert "section-backbar-title" in app
    assert "{headerTitle}" in app
    styles = read_src("styles.css")
    assert ".section-backbar" in styles
    assert ".section-backbar-title" in styles
    # The bar must not scroll away with the pane content.
    assert "flex: none" in styles


def test_history_panel_has_back_button():
    """Past chats opens inside the chat view, so the section bar
    does not cover it: the panel gets its own Back button that
    closes it back to the thread."""
    panel = read_src("components/ChatHistoryPanel.tsx")
    assert "onClose" in panel
    assert 'className="btn btn-sm back-btn"' in panel
    assert 'aria-label="Back to chat"' in panel
    app = read_src("App.tsx")
    assert "onClose={() => setHistOpen(false)}" in app


def test_message_actions_are_icon_buttons():
    """Message actions (Teji, 2026-11-29): Copy / Edit / Regenerate /
    Branch under user input and assistant output are small icon-only
    toggles now — same actions, same handlers, words in title +
    aria-label. No text label remains on any of the buttons. Phase 6
    adds a seventh: Read aloud (the active bot's own Piper voice),
    same icon-only style."""
    app = read_src("App.tsx")
    assert app.count("msg-action-btn") == 7
    assert app.count("<svg viewBox=") == 7
    assert 'aria-label="Read aloud"' in app
    # No text-label children on the icon buttons.
    assert ">Copy<" not in app
    assert ">Edit<" not in app
    assert ">Regenerate<" not in app
    assert ">Branch from here<" not in app
    # The words stay discoverable via title + aria-label.
    assert 'aria-label="Regenerate"' in app
    assert 'aria-label="Branch from here"' in app
    assert 'aria-label="Edit"' in app
    assert '"Copied"' in app
    # Same handlers as the text buttons had.
    assert "copyMessage" in app
    assert "regenerateFrom" in app
    assert "handleBranch" in app
    assert "setEditingId" in app
    styles = read_src("styles.css")
    assert ".msg-action-btn" in styles
    assert ".msg-action-btn svg" in styles
    # Small toggles: 30px square.
    assert "width: 30px" in styles
    assert "height: 30px" in styles
