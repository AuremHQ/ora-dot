import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  api,
  DotServerDownError,
  formatBytes,
  friendlyError,
  type Approval,
  type AuditEvent,
  type Bot,
  type ChatMessage,
  type ChatRun,
  type ContextUsage,
  type DesktopStatus,
  type GpuStatus,
  type Health,
  type HelloStatus,
  type ModelInfo,
  type RunFailure,
  type ScheduledDraft,
  type ScheduledTask,
  type Skill,
  type TraceEntry,
  type TriggerEvent,
  type WindowsSchedulerStatus,
} from "./api/client";
import ApprovalCard, {
  approveOutcome,
  displayApprovalWhat,
} from "./components/ApprovalCard";
import ApprovalsPane from "./components/ApprovalsPane";
import TeddyWalk from "./components/TeddyWalk";
import BotRoster, { type BotDraft } from "./components/BotRoster";
import { botInitial } from "./components/BotSelector";
import OldChats from "./components/OldChats";
import { GO_TO_COMMANDS } from "./commandRegistry";
import { parseLegacyLocation } from "./sectionAlias";
import { routeSelect } from "./navRouting";
import ErrorBoundary from "./components/ErrorBoundary";
import FailureCard from "./components/FailureCard";
import ModelSelect from "./components/ModelSelect";
import BrowserAgentPane from "./components/BrowserAgentPane";
import BrowserChatCard from "./components/BrowserChatCard";
import MemoryCard from "./components/MemoryCard";
import NotesCard from "./components/NotesCard";
import SecretsCard from "./components/SecretsCard";
import TriggersCard from "./components/TriggersCard";
import PluginsCard from "./components/PluginsCard";
import MediaCard from "./components/MediaCard";
import ProactiveCard from "./components/ProactiveCard";
import DocumentsCard from "./components/DocumentsCard";
import InboxCard from "./components/InboxCard";
import { applyCards } from "./cards";
import ChatExportMenu from "./components/ChatExportMenu";
import ChatHistoryPanel from "./components/ChatHistoryPanel";
import CitedSourcesPane from "./components/CitedSourcesPane";
import CommandPalette, {
  type PaletteCommand,
} from "./components/CommandPalette";
import ComposerVoice from "./components/ComposerVoice";
import ConnectorsPane from "./components/ConnectorsPane";
import DevicesPane from "./components/DevicesPane";
import DocumentsPane from "./components/DocumentsPane";
import DropInboxPane from "./components/DropInboxPane";
import Inspector from "./components/Inspector";
import InstallPrompt from "./components/InstallPrompt";
import { copyTextToClipboard } from "./clipboard";
import MemoryPane from "./components/MemoryPane";
import NotesPane from "./components/NotesPane";
import Onboarding, { ONBOARDING_KEY } from "./components/Onboarding";
import PermissionsPane from "./components/PermissionsPane";
import ProfilePane from "./components/ProfilePane";
import PromptLibrary from "./components/PromptLibrary";
import ProjectsBar from "./components/ProjectsBar";
import ScheduledTasksPane from "./components/ScheduledTasksPane";
import SettingsPane from "./components/SettingsPane";
import SettingsHub from "./components/SettingsHub";
import ForgedSkillsPane from "./components/ForgedSkillsPane";
import CapabilitySummaryCard from "./components/CapabilitySummaryCard";
import { ForgedSkillApprovalCards } from "./components/ForgedSkillApprovalCard";
import GoalsPane from "./components/GoalsPane";
import Sidebar from "./components/Sidebar";
import SkillsPane from "./components/SkillsPane";
import StructuredAnswer, {
  messageExportText,
  sourcesFromActions,
} from "./components/StructuredAnswer";
import Markdown from "./components/Markdown";
import ForgeProgressPopup from "./components/ForgeProgressPopup";
import FixBotCard from "./components/FixBotCard";
import DayNightSwitch from "./components/DayNightSwitch";
import OnlineLight from "./components/OnlineLight";
import CameraPopup from "./components/CameraPopup";
import StudioPane from "./components/StudioPane";
import ToastCenter from "./components/ToastCenter";
import VaultPane from "./components/VaultPane";
import VoicePane from "./components/VoicePane";
import { SECTIONS, type SectionId } from "./sections";
import { NeedsSetupButtons } from "./components/NeedsSetupButtons";
import CredentialCard from "./components/CredentialCard";
import AuthGate from "./components/AuthGate";
import { useCompactSidebar } from "./hooks/useCompactSidebar";

/** ORA Dot — chat-first layout.
 *
 * Sidebar (15 sections) | centre (chat or a section) | Activity panel
 * (audit log, always open on desktop). Chat keeps the P1 run flow:
 * POST /api/chat returns at once, the reply arrives by polling, Stop
 * stops only that run. Answers show source cards built from what the
 * run actually read; an answer that read nothing is shown uncited.
 * Voice is live for read-aloud + push-to-talk (browser speech);
 * live conversation's loop is wired (WebSocket mic -> agent turn ->
 * TTS audio, barge-in live) but starts only when a local STT + TTS
 * engine is installed — until then Start stays disabled, honestly.
 * Approvals are real (Dot v2): a change shows an
 * exact action card and runs only on Approve; deletes need two
 * confirmations; approved changes get a 60-second Undo. */

/** One pending attachment (spec 23): a file or image dropped,
 * pasted, or picked into the chat, shown as a preview chip above
 * the composer before send. destination "message" sends the file
 * with this turn only; "documents" saves it as a Document at send
 * (.txt/.md only — the Documents store takes text). Image bytes
 * go with this turn to the backend vision route (OCR first, VLM
 * second; no base64 in the saved message), and the file is also
 * uploaded to the PC (/api/chat/image-attachment) so the saved
 * path marker is stored and the vision_read_image tool can OCR
 * that photo (Windows built-in, no download). */
interface Attachment {
  name: string;
  size: number;
  kind: "text" | "image";
  content: string;
  file?: File;
  thumbUrl?: string;
  dataBase64?: string;
  mimeType?: string;
  width?: number;
  height?: number;
  destination: "message" | "documents";
}

// Reply-quote preview (Teji, 2026-12-17 23:07): only ONE line in
// the quote box — the first non-empty line of the response, with
// markdown marks cleaned off and cut if long. The full output
// never goes into the input chip.
function replyPreview(text: string): string {
  const line = text
    .split("\n")
    .map((l) => l.replace(/^[#>*\-\s]+/, "").replace(/\*\*/g, "").trim())
    .find((l) => l.length > 0) ?? "";
  return line.length > 120 ? line.slice(0, 117).trimEnd() + "…" : line;
}

// G3: only AuthGate on /login, /invite, /reset — the rest of the
// app as before. The shell is served without login (access.py),
// the data is not.
export default function App() {
  if (["/login", "/invite", "/reset"].includes(window.location.pathname)) {
    return <AuthGate />;
  }
  return <AppMain />;
}

function AppMain() {
  const [health, setHealth] = useState<Health | null>(null);
  // Autonomy mode (spec 24): the pill in the status strip. Fetched
  // with health on mount and whenever the section changes (so a mode
  // changed in Permissions shows at once when coming back to chat).
  const [autonomy, setAutonomy] = useState<{
    mode: string;
    label: string;
  } | null>(null);
  const [ownerName, setOwnerName] = useState("");
  const [setupNeeded, setSetupNeeded] = useState<boolean | null>(null);
  const [setupName, setSetupName] = useState("");
  const [setupModel, setSetupModel] = useState("qwen3:8b");
  const [setupBusy, setSetupBusy] = useState(false);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [chat, setChat] = useState<ChatMessage[]>([]);
  // P2: excerpts opened from a citation card, keyed by passage ID.
  const [openExcerpts, setOpenExcerpts] = useState<Record<string, string>>({});
  const [excerptMissing, setExcerptMissing] = useState<Record<string, boolean>>({});
  const [input, setInput] = useState("");
  // Reply-quote (Teji, 2026-12-17 23:07): one quote at a time.
  // preview = the one line shown in the box; the snippet goes to
  // the backend, and with a messageId the server verifies the
  // real content.
  const [replyQuote, setReplyQuote] = useState<{
    messageId: number | null;
    preview: string;
    snippet: string;
  } | null>(null);
  // Live voice in the composer (lane I, spec 15): while a live
  // session runs, the text composer is disabled — the voice turn
  // owns the one-active-run slot.
  const [liveVoiceActive, setLiveVoiceActive] = useState(false);
  // Jarvis P2P talk toggle lives inside the input card, right next
  // to Send (Teji, 2026-12-14). ComposerVoice owns the live loop,
  // so it portals its toggle into this slot.
  const [jarvisSlot, setJarvisSlot] = useState<HTMLElement | null>(null);
  // Dictation mic also inside the input card, next to the + button
  // (Teji, 2026-12-14). ComposerVoice portals it into this slot.
  const [micSlot, setMicSlot] = useState<HTMLElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const [skillId, setSkillId] = useState("");
  // Skill picker hidden while Auto (Teji, 2026-12-14): a small
  // "Skill" button opens it; a picked skill keeps it visible.
  const [skillOpen, setSkillOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [running, setRunning] = useState<ChatRun | null>(null);
  // Teji 2026-12-18: on Done the bear stops at the end and flowers
  // rain down — the dock stays ~2.6s more, then closes. On fail/
  // cancel no celebration, the dock closes at once (old flow).
  const [celebrating, setCelebrating] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  // Second chat window (Teji 2026-12-18 11:45): window tabs above
  // the thread. Each window is its own conversation with its own
  // draft, model and running task; switching saves the current
  // window's state and restores the other exactly as it was. The
  // first window keeps the default (big) model; a new window
  // defaults to the fast CPU model so BOTH windows generate at
  // once — no queue (proven on Teji's PC: a GPU co-load evicts
  // the big model, a CPU-only fast model stays loaded next to it).
  type WindowSnap = {
    conversationId: string | null;
    chat: ChatMessage[];
    input: string;
    readOnly: boolean;
    running: ChatRun | null;
    runPrompt: string;
    model: string | null;
  };
  const [windowTabs, setWindowTabs] = useState<{ id: number }[]>([{ id: 1 }]);
  const [activeWindowId, setActiveWindowId] = useState(1);
  const [windowModel, setWindowModel] = useState<string | null>(null);
  const [windowStatus, setWindowStatus] = useState<
    Record<number, "working" | "done">
  >({});
  const windowSnapsRef = useRef(new Map<number, WindowSnap>());
  const nextWindowIdRef = useRef(2);
  // Phase 1 (bot roster): the named bots in the sidebar and which
  // one is active. The active id lives in localStorage (a pointer,
  // like the conversation id); the roster itself comes from the
  // server on mount and after every roster change. A bot switch
  // loads the bot's newest thread, or a blank chat when it has none.
  const [bots, setBots] = useState<Bot[]>([]);
  // Phase 6: downloaded local Piper voices (per-bot voice picker)
  // and which message is being read aloud in the active bot's voice.
  const [piperVoices, setPiperVoices] = useState<string[]>([]);
  const [speakingKey, setSpeakingKey] = useState<string | null>(null);
  const [activeBotId, setActiveBotId] = useState<string>(() => {
    try {
      return window.localStorage.getItem("ora-dot-bot-id") || "main";
    } catch {
      return "main";
    }
  });
  // Sidebar v3 chunk 1: an old per-bot thread is read-only.
  const [readOnly, setReadOnly] = useState(false);
  // Lane C — past chats / search / import panel (open from the
  // composer actions). Branching a chat runs through handleBranch
  // below; only messages loaded from the server carry an id.
  const [histOpen, setHistOpen] = useState(false);
  const [branchBusy, setBranchBusy] = useState(false);
  // Inline browser-task cards in the chat thread (Dec 13 2026):
  // run ids whose approval prompt is shown inside the thread card,
  // so the bottom dock never shows the same prompt twice. Cards
  // register on mount and unregister on unmount (dock fallback).
  const [inlineBrowserRunIds, setInlineBrowserRunIds] = useState<number[]>([]);
  const handleInlineBrowserRun = useCallback(
    (runId: number, active: boolean) => {
      setInlineBrowserRunIds((prev) =>
        active
          ? prev.includes(runId)
            ? prev
            : [...prev, runId]
          : prev.filter((id) => id !== runId),
      );
    },
    [],
  );
  // Lane A (streaming + context): the live streamed text for this
  // turn (from the SSE stream — faster than the 700 ms poll), the
  // context usage of the current conversation (the meter), the GPU
  // state (the top-bar pill), the installed models (the picker),
  // and the stored session summary ("pick up where you left off").
  const [liveText, setLiveText] = useState("");
  // Part E spec 18: the live tool-call trace for the running turn
  // (SSE first, polled run.tool_trace as fallback).
  const [liveTrace, setLiveTrace] = useState<TraceEntry[]>([]);
  // Part E G23: the SSE cancel, so Stop drops the browser's stream
  // at once instead of waiting for the stop round-trip.
  const streamCancelRef = useRef<(() => void) | null>(null);
  // Reply-once (Teji, 2026-12-16 phone screenshot): the run whose
  // terminal state already printed its reply. A poll slower than
  // the 700 ms interval overlaps the next one, and two in-flight
  // polls can both see "done" — only the first may append.
  const handledRunRef = useRef<Set<string>>(new Set());
  // Part E spec 8: the prompt of the running turn, so a failure
  // card can Retry it without retyping; and the failure count per
  // prompt, so the second failure changes the offer.
  const runPromptRef = useRef("");
  // AUTONOMY A2 yield wire: the goal was paused and the answer
  // given; as soon as the answer ends this goal resumes (once).
  const yieldGoalRef = useRef<string | null>(null);
  const retryCountRef = useRef(new Map<string, number>());
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  // Composer auto-expand (Teji, 2026-12-14): grow with the text
  // up to 4 lines, then scroll inside the box.
  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    const autoResizeComposer = () => {
      el.style.height = "auto";
      const cs = window.getComputedStyle(el);
      const line = parseFloat(cs.lineHeight) || 22;
      const pad =
        parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom) +
        parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth);
      const max = line * 4 + pad;
      el.style.height = `${Math.min(el.scrollHeight, max)}px`;
      el.style.overflowY = el.scrollHeight > max ? "auto" : "hidden";
    };
    autoResizeComposer();
  }, [input]);
  const [ctxUsage, setCtxUsage] = useState<ContextUsage | null>(null);
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [installedModels, setInstalledModels] = useState<ModelInfo[]>([]);
  const [resumeSummary, setResumeSummary] = useState<string | null>(null);
  const [resumeDismissed, setResumeDismissed] = useState(false);
  const [error, setError] = useState("");
  // Success confirmation (Approve button fix, Nov 2026): after a
  // decision lands, the card vanishes from the waiting list and this
  // note says plainly that it worked ("Successfully done — …").
  // Transient: it clears itself after a few seconds so it never
  // goes stale; setting a new note restarts the timer.
  const [successNote, setSuccessNote] = useState("");
  const successTimer = useRef<number | null>(null);
  function showSuccess(note: string) {
    setSuccessNote(note);
    if (successTimer.current !== null) {
      window.clearTimeout(successTimer.current);
    }
    successTimer.current = window.setTimeout(() => setSuccessNote(""), 6000);
  }
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [section, setSection] = useState<SectionId>("chat");
  const [settingsAnchor, setSettingsAnchor] = useState<string | null>(null);
  const [settingsNavKey, setSettingsNavKey] = useState(0);
  // Chunk 2b: non-finished browser runs, for the sidebar Browser entry.
  const [activeRunList, setActiveRunList] = useState<
    { id: number; status: string; conversation_id: string | null }[]
  >([]);
  const [focusRunId, setFocusRunId] = useState<number | null>(null);
  // Back button support (navigation audit 2026-12-14): every section
  // change adds a history entry, and Back/popstate restores the
  // previous section instead of leaving the app. The URL is unchanged.
  useEffect(() => {
    const st = window.history.state;
    if (st?.dotSection === section) return;
    if (st?.dotSection === undefined && section === "chat") {
      window.history.replaceState({ ...(st ?? {}), dotSection: "chat" }, "");
      return;
    }
    window.history.pushState({ ...(st ?? {}), dotSection: section }, "");
  }, [section]);
  useEffect(() => {
    const onPop = (e: PopStateEvent) => {
      const want = e.state?.dotSection;
      setSection(
        want === "settings" || SECTIONS.some((s) => s.id === want)
          ? (want as SectionId)
          : "chat",
      );
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  // Inspector: CLOSED by default (preview has no inspector column —
  // it only narrows the chat). Opened from the top-bar Activity
  // button; below 768px it is a fixed overlay.
  const [activityOpen, setActivityOpen] = useState<boolean>(false);
  const [sideOpen, setSideOpen] = useState(false);
  // Compact UI: sidebar rail state (localStorage pref + auto-collapse
  // below 1180px + Ctrl+B) and the dark/light theme (dark default,
  // remembered in localStorage).
  const { collapsed: sidebarCollapsed, toggle: toggleSidebar } =
    useCompactSidebar();
  // Teji 2026-12-16: the sidebar hides fully as soon as typing in
  // the chat starts; it comes back only on the top expand toggle
  // click (not on blur).
  const [sidebarHidden, setSidebarHidden] = useState(false);
  const handleSidebarToggle = () => {
    if (sidebarHidden) setSidebarHidden(false);
    else toggleSidebar();
  };
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    try {
      return window.localStorage.getItem("ora-dot-theme") === "light"
        ? "light"
        : "dark";
    } catch {
      return "dark";
    }
  });
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      window.localStorage.setItem("ora-dot-theme", theme);
    } catch {
      // Storage unavailable — the theme still applies this session.
    }
  }, [theme]);
  const [openDocId, setOpenDocId] = useState<number | null>(null);
  const [pendingFile, setPendingFile] = useState("");
  // Dot v2 chat table-stakes (lane B):
  // - editingId/editDraft: the user message being edited inline.
  // - copiedKey: which message's Copy button just said "Copied".
  // - temporary: the next turn is a temporary (incognito) chat.
  // - attachments: files/images dropped, pasted, or picked into the
  //   chat (spec 23): preview chips above the composer before send.
  //   destination is per file — "message" (just this turn) or
  //   "documents" (saved as a Document at send, .txt/.md only).
  //   Images carry a thumbnail object URL, revoked on remove/send.
  // - showOnboarding: the first-run tour, once.
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [temporary, setTemporary] = useState(false);
  // Plus menu (Teji, 2026-12-14): attach, Prompts, Past chats,
  // Temporary, Export, Copy last answer and Clear all live behind
  // the wide + toggle — no separate bottom tools box.
  const [plusOpen, setPlusOpen] = useState(false);
  // Camera (Teji 2026-12-16): live feed popup from the composer's
  // camera button; capture takes the same attachment preview route.
  const [cameraOpen, setCameraOpen] = useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [showOnboarding, setShowOnboarding] = useState(false);
  const [chatDragging, setChatDragging] = useState(false);
  const chatDragDepth = useRef(0);
  // Plain-paper chat scroll (Teji, 2026-12-16 phone screenshot):
  // the Generating dock sticks to the bottom card and the thread
  // above it scrolls free. The old rule — force scrollTop to the
  // bottom on every chat/running change — fired on every 700ms
  // run poll, so while Dot generated the user could not scroll up
  // at all; the thread kept snapping to the last reply. Now the
  // thread only follows the bottom while the user is pinned there
  // (within 120px); scrolling up unpins, scrolling back to the
  // bottom re-pins. Opening a conversation (session restart,
  // returning to the link, picking a chat) always lands on the
  // latest message at the bottom.
  const threadRef = useRef<HTMLDivElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const pinnedToBottomRef = useRef(true);
  const scrollThreadToBottom = useCallback(() => {
    const t = threadRef.current;
    if (t) t.scrollTop = t.scrollHeight;
  }, []);
  useEffect(() => {
    if (pinnedToBottomRef.current) scrollThreadToBottom();
    // liveText: streamed reply text grows the thread between polls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat, running, liveText]);
  const openedConversationRef = useRef<string | null>(null);
  useEffect(() => {
    if (!conversationId) {
      openedConversationRef.current = null;
      return;
    }
    if (openedConversationRef.current === conversationId) return;
    openedConversationRef.current = conversationId;
    pinnedToBottomRef.current = true;
    scrollThreadToBottom();
    // Once more after layout settles (cards/images sizing in), so a
    // restored chat really opens on its newest message.
    const raf = window.requestAnimationFrame?.(() => {
      if (pinnedToBottomRef.current) scrollThreadToBottom();
    });
    return () => {
      if (raf !== undefined) window.cancelAnimationFrame?.(raf);
    };
  }, [conversationId, chat, scrollThreadToBottom]);
  // Dot v2 approvals + scheduled tasks — real server state, polled
  // with the audit log. `remaining` is the client-side 24-hour Undo
  // countdown (lane K, 4.7 — seconds left), started at Approve and
  // ticked down here; the server's undo_until is the authority.
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [approvalsLoading, setApprovalsLoading] = useState(true);
  const [approvalsError, setApprovalsError] = useState("");
  const [tasks, setTasks] = useState<ScheduledTask[]>([]);
  const [tasksLoading, setTasksLoading] = useState(true);
  // v2 scheduler extras (lane J): reviewable drafts from scheduled
  // runs (7.10) + Windows wake status (7.3), polled with the tasks.
  const [drafts, setDrafts] = useState<ScheduledDraft[]>([]);
  // Phase 2 (triggers): the run-history event log, polled with the
  // tasks, and a webhook secret shown ONCE after creation.
  const [triggerEvents, setTriggerEvents] = useState<TriggerEvent[]>(
    [],
  );
  const [lastWebhookSecret, setLastWebhookSecret] = useState<{
    taskName: string;
    path: string;
    secret: string;
  } | null>(null);
  const [windowsStatus, setWindowsStatus] =
    useState<WindowsSchedulerStatus | null>(null);
  const [tasksError, setTasksError] = useState("");
  // Chat-empty starter chips (spec 9b): three real questions built
  // from the user's actual documents — first run only. A returning
  // user never sees them again (the flag is set on the first send).
  const [starters, setStarters] = useState<string[]>([]);
  // Windows Hello (lane F): whether approvals need the OS prompt.
  // Refreshed with the approvals poll, so flipping the switch in
  // Profile takes effect here without a reload.
  const [helloStatus, setHelloStatus] = useState<HelloStatus | null>(null);
  // Drop Inbox: new-arrival badge count, polled with the audit log.
  const [inboxNew, setInboxNew] = useState(0);
  // Desktop shell (v2 lane D): command palette, deep links
  // (?ask= / ?voice=1 / ?new=1), and the always-on-top pin. The pin
  // and the hotkeys live on the server (desktop-state.json); the
  // Windows tray companion polls them. `desktop` is null until the
  // first status answer — the pin button then says the companion is
  // not running instead of pretending it works.
  const [paletteOpen, setPaletteOpen] = useState(false);
  // Sidebar v3 chunk 6: true when the palette was opened by typing "/"
  // as the first character of an empty composer.
  const [paletteBySlash, setPaletteBySlash] = useState(false);
  const [desktop, setDesktop] = useState<DesktopStatus | null>(null);
  const [autoListen, setAutoListen] = useState(false);
  // (composerRef already exists on main — lane B/C; D's duplicate
  // declaration was dropped in the rebase, the deep-link focus below
  // uses main's ref.)

  // House rule 3: restore the last conversation on load — the chat
  // window must never start blank while older chats exist in the
  // database. The id lives in localStorage only (a pointer, never
  // the messages themselves).
  // House rule 3: restore the last conversation on load. loadConversation
  // is lane B's version (messages WITH ids, so Edit / Regenerate work
  // on a restored chat). It is a plain function, not a useCallback, so
  // it stays out of this effect's deps — the effect runs once on mount.
  useEffect(() => {
    let last: string | null = null;
    try {
      last = window.localStorage.getItem("ora-dot-conversation-id");
    } catch {
      last = null;
    }
    if (last) loadConversation(last);
  }, []);

  // Chunk 7: Dot speaks first. When a proactive message lands in
  // the open thread, reload it so the card shows without a refresh.
  // Never while a reply is running — that poll owns the thread then.
  useEffect(() => {
    if (!conversationId || readOnly) return;
    let seen = -1;
    const tick = () => {
      api.notifications
        .list(false)
        .then((r) => {
          const mine = r.notifications.filter(
            (n) => n.kind !== "approval" && n.job_state !== "working" &&
              (!n.thread_id || n.thread_id === conversationId),
          );
          const top = mine.length ? Math.max(...mine.map((n) => n.id)) : 0;
          if (seen >= 0 && top > seen && !running) {
            void loadConversation(conversationId);
          }
          seen = Math.max(seen, top);
        })
        .catch(() => undefined);
    };
    tick();
    const id = window.setInterval(tick, 15000);
    return () => window.clearInterval(id);
    // loadConversation is a plain function; conversationId is the key.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId, readOnly, running]);

  useEffect(() => {
    try {
      // An old read-only chat is a view, never the restored main
      // chat: keeping its id here trapped every reload in the
      // disabled "Old chat — read-only" input (2026-12-15).
      if (conversationId && !readOnly) {
        window.localStorage.setItem(
          "ora-dot-conversation-id",
          conversationId,
        );
      } else {
        window.localStorage.removeItem("ora-dot-conversation-id");
      }
    } catch {
      // Storage unavailable — the chat still works this session.
    }
  }, [conversationId, readOnly]);

  function newChat() {
    // Explicit user action only — nothing ever clears a chat on its own.
    setChat([]);
    setReplyQuote(null);
    setConversationId(null);
    setReadOnly(false);
  }

  // --- Second chat window helpers ---
  const FAST_WINDOW_MODELS = [
    "qwen3:4b-instruct",
    "qwen3:4b",
    "qwen3:1.7b",
    "qwen2.5-coder:3b",
  ];
  function fastWindowModel(): string | null {
    const names = installedModels.map((m) => m.name);
    return FAST_WINDOW_MODELS.find((n) => names.includes(n)) ?? null;
  }
  function snapshotWindow(): WindowSnap {
    return {
      conversationId,
      chat,
      input,
      readOnly,
      running,
      runPrompt: runPromptRef.current,
      model: windowModel,
    };
  }
  function applyWindow(snap: WindowSnap | null, model: string | null) {
    setConversationId(snap?.conversationId ?? null);
    setChat(snap?.chat ?? []);
    setInput(snap?.input ?? "");
    setReadOnly(snap?.readOnly ?? false);
    setRunning(snap?.running ?? null);
    runPromptRef.current = snap?.runPrompt ?? "";
    setWindowModel(snap ? snap.model : model);
    setReplyQuote(null);
    setLiveText("");
    setLiveTrace([]);
    setSection("chat");
  }
  function switchWindow(id: number) {
    if (id === activeWindowId) return;
    windowSnapsRef.current.set(activeWindowId, snapshotWindow());
    setWindowStatus((st) => ({
      ...st,
      [activeWindowId]: running ? "working" : st[activeWindowId],
      [id]: undefined as never,
    }));
    applyWindow(windowSnapsRef.current.get(id) ?? null, null);
    setActiveWindowId(id);
  }
  function openNewWindow() {
    const id = nextWindowIdRef.current++;
    windowSnapsRef.current.set(activeWindowId, snapshotWindow());
    if (running) {
      setWindowStatus((st) => ({ ...st, [activeWindowId]: "working" }));
    }
    setWindowTabs((t) => [...t, { id }]);
    applyWindow(null, fastWindowModel());
    setActiveWindowId(id);
  }
  function closeWindow(id: number) {
    if (id === activeWindowId || windowTabs.length <= 1) return;
    windowSnapsRef.current.delete(id);
    setWindowTabs((t) => t.filter((w) => w.id !== id));
  }
  // Inactive windows: light poll so the tab can say Working/Done
  // truthfully. The reply itself appends when the user returns
  // (the restored run poll owns the terminal transition).
  useEffect(() => {
    const t = setInterval(() => {
      for (const [wid, snap] of windowSnapsRef.current) {
        if (wid === activeWindowId || !snap.running) continue;
        const rid = snap.running.run_id;
        api
          .chatRun(rid)
          .then((s) => {
            const cur = windowSnapsRef.current.get(wid);
            if (!cur || cur.running?.run_id !== rid) return;
            cur.running = s;
            const terminal =
              s.status === "done" ||
              s.status === "error" ||
              s.status === "cancelled";
            setWindowStatus((st) =>
              st[wid] === (terminal ? "done" : "working")
                ? st
                : { ...st, [wid]: terminal ? "done" : "working" },
            );
          })
          .catch(() => undefined);
      }
    }, 2000);
    return () => clearInterval(t);
  }, [activeWindowId]);

  const loadAudit = useCallback(() => {
    api.audit(50).then((r) => setAudit(r.events)).catch(() => {});
  }, []);

  // Phase 1 (bot roster): fetch the roster; a stored active id that
  // no longer exists (bot deleted) falls back to the main bot. A
  // failed fetch leaves the roster empty and the main bot active —
  // chat still works, the roster just shows nothing to switch to.
  const loadBots = useCallback(() => {
    api.bots
      .list()
      .then((r) => {
        setBots(r.bots);
        setActiveBotId((current) =>
          r.bots.some((b) => b.id === current) ? current : "main",
        );
      })
      .catch(() => {});
  }, []);

  // Phase 6: the downloaded Piper voices the bot editor offers.
  const loadVoices = useCallback(() => {
    api.voice
      .voices()
      .then((r) => setPiperVoices(r.voices))
      .catch(() => {});
  }, []);

  // Sidebar v3 chunk 1: picking a bot only says WHO answers the next
  // message. The chat window and the thread never change.
  function switchBot(id: string) {
    if (id === activeBotId) return;
    setActiveBotId(id);
    try {
      window.localStorage.setItem("ora-dot-bot-id", id);
    } catch {
      // Storage unavailable — the bot still switches this session.
    }
  }

  async function createBot(
    draft: BotDraft,
  ): Promise<{ ok: boolean; error?: string }> {
    try {
      const r = await api.bots.create(draft);
      if (!r.ok || !r.bot) return { ok: false, error: r.error };
      await loadBots();
      switchBot(r.bot.id);
      return { ok: true };
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  async function updateBot(
    id: string,
    patch: Partial<BotDraft>,
  ): Promise<{ ok: boolean; error?: string }> {
    try {
      const r = await api.bots.update(id, patch);
      if (!r.ok) return { ok: false, error: r.error };
      await loadBots();
      return { ok: true };
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  async function removeBot(id: string): Promise<{ ok: boolean; error?: string }> {
    try {
      const r = await api.bots.remove(id, true, true);
      if (!r.ok) return { ok: false, error: r.error };
      if (id === activeBotId) {
        setActiveBotId("main");
        try {
          window.localStorage.setItem("ora-dot-bot-id", "main");
        } catch {
          // Storage unavailable — main is still active this session.
        }
      }
      await loadBots();
      return { ok: true };
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  // Phase 6 team playbooks: export downloads one Markdown file;
  // import previews first and applies only on the user's Apply
  // click with the previewed plan hash (server-enforced).
  async function exportPlaybook() {
    try {
      const r = await api.playbook.export();
      return { ok: true, filename: r.filename, markdown: r.markdown };
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  async function previewPlaybook(markdown: string) {
    try {
      return await api.playbook.preview(markdown);
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  async function applyPlaybook(markdown: string, planHash: string) {
    try {
      const r = await api.playbook.apply(markdown, planHash);
      if (r.ok) await loadBots();
      return r;
    } catch (e) {
      return { ok: false, error: friendlyError(e) };
    }
  }

  // Phase 6: read an assistant reply aloud in the ACTIVE bot's own
  // local Piper voice, right from the chat message.
  async function readAloud(key: string, text: string) {
    setSpeakingKey(key);
    try {
      const r = await api.voice.speakLocal(text, undefined, activeBotId);
      if (!r.ok) {
        setError(
          `Could not read aloud: ${r.error}. ${r.hint ?? ""}`.trim(),
        );
        return;
      }
      const audio = new Audio(r.url);
      audio.onended = () => {
        URL.revokeObjectURL(r.url);
        setSpeakingKey((k) => (k === key ? null : k));
      };
      await audio.play();
    } catch (e) {
      setError(friendlyError(e));
      setSpeakingKey((k) => (k === key ? null : k));
    }
  }

  const loadApprovals = useCallback(() => {
    api.approvals
      .list()
      .then((r) => {
        setApprovals((prev) =>
          r.approvals.map((a) => {
            const old = prev.find((p) => p.id === a.id);
            // Keep the client-side deny reason the user typed: the
            // server stores it in the audit log, not on the row.
            const deny_reason = old?.deny_reason;
            const withReason =
              deny_reason !== undefined ? { ...a, deny_reason } : a;
            // Keep the live countdown when the poll returns the same
            // executed approval; start it from undo_until otherwise.
            if (
              a.status === "executed" &&
              a.undoable &&
              a.undo_until
            ) {
              if (old?.remaining !== undefined && old.status === "executed") {
                return { ...withReason, remaining: old.remaining };
              }
              const left = Math.max(
                0,
                Math.ceil(
                  (new Date(a.undo_until).getTime() - Date.now()) / 1000,
                ),
              );
              return { ...withReason, remaining: left };
            }
            return withReason;
          }),
        );
        setApprovalsError("");
        setApprovalsLoading(false);
      })
      .catch((e) => {
        setApprovalsError(friendlyError(e));
        setApprovalsLoading(false);
      });
  }, []);

  const loadInboxNew = useCallback(() => {
    api.dropInbox
      .status()
      .then((r) => setInboxNew(r.new_count))
      .catch(() => {});
  }, []);

  // Ignore errors and keep the last value: a blip must not hide the entry.
  const loadActiveRuns = useCallback(() => {
    api.browserAgent
      .active()
      .then((r) => setActiveRunList(Array.isArray(r?.runs) ? r.runs : []))
      .catch(() => {});
  }, []);

  const loadHelloStatus = useCallback(() => {
    api.hello.status().then(setHelloStatus).catch(() => {});
  }, []);

  const loadDesktop = useCallback(() => {
    api.desktop
      .status()
      .then(setDesktop)
      .catch(() => {});

  }, []);

  const loadTasks = useCallback(() => {
    api.tasks
      .list()
      .then((r) => {
        setTasks(r.tasks);
        setTasksLoading(false);
        setTasksError("");
      })
      .catch((e) => {
        setTasksError(friendlyError(e));
        setTasksLoading(false);
      });
  }, []);

  const loadDrafts = useCallback(() => {
    api.drafts
      .list("pending")
      .then((r) => setDrafts(r.drafts))
      .catch(() => {});
  }, []);

  // Phase 2 (triggers): the run-history event log, polled with the
  // tasks so a firing shows up in the Triggers page.
  const loadTriggerEvents = useCallback(() => {
    api.triggers
      .events()
      .then((r) => setTriggerEvents(r.events))
      .catch(() => {});
  }, []);

  const loadWindowsStatus = useCallback(() => {
    api.windowsScheduler
      .status()
      .then(setWindowsStatus)
      .catch(() => {});
  }, []);

  useEffect(() => {
    // Connection fail par banner nahi — status pill (OnlineLight)
    // wahi baat ek jagah bolta hai. Banner sirf server-error par.
    api.health().then(setHealth).catch((e) => {
      if (!(e instanceof DotServerDownError)) setError(friendlyError(e));
    });
    api.autonomy.get().then(setAutonomy).catch(() => undefined);
    api.setup
      .status()
      .then((s) => {
        setSetupNeeded(!s.setup_done);
        if (s.owner) setOwnerName(s.owner.name);
      })
      .catch(() => setSetupNeeded(false));
    api.skills().then((r) => setSkills(r.skills)).catch(() => {});
    loadBots();
    loadVoices();
    loadAudit();
    loadApprovals();
    loadTasks();
    loadDrafts();
    loadTriggerEvents();
    loadWindowsStatus();
    loadInboxNew();
    loadHelloStatus();
    loadDesktop();
    loadActiveRuns();
    const refreshAll = () => {
      loadAudit();
      loadApprovals();
      loadTasks();
      loadDrafts();
      loadTriggerEvents();
      loadInboxNew();
      loadDesktop();
      loadHelloStatus();
      loadActiveRuns();
    };
    // A hidden tab has nobody to show the result to: skip the tick,
    // and catch up at once when the tab is visible again.
    const t = setInterval(() => {
      if (document.visibilityState === "hidden") return;
      refreshAll();
    }, 3000);
    const onVisible = () => {
      if (document.visibilityState !== "hidden") refreshAll();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [loadAudit, loadApprovals, loadTasks, loadDrafts, loadTriggerEvents, loadWindowsStatus, loadInboxNew, loadDesktop, loadHelloStatus, loadActiveRuns, loadBots]);

  // Deep links (tray companion, shell extension, dot://): consumed
  // once on load, then stripped from the URL so a reload does not
  // re-trigger them. ?ask= only PREFILLS the composer — nothing is
  // sent until the user presses Send. ?voice=1 opens the Voice pane
  // and starts push-to-talk through the existing browser speech
  // path; ?new=1 starts a fresh chat.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const ask = params.get("ask");
    const voice = params.get("voice");
    const fresh = params.get("new");
    if (!ask && !voice && !fresh) return;
    if (fresh) {
      setChat([]);
      setConversationId(null);
      setReadOnly(false);
    }
    if (voice) {
      setSection("voice");
      setAutoListen(true);
    }
    if (ask) {
      setSection("chat");
      setInput(ask);
      window.setTimeout(() => composerRef.current?.focus(), 0);
    }
    window.history.replaceState({}, "", window.location.pathname);
  }, []);

  // Sidebar v3 chunk 1 (Patch 5): old anchors / URLs (#vault,
  // ?section=memory, /studio) open their pane — never a 404. An
  // unknown one lands in the chat. The anchor is stripped after.
  useEffect(() => {
    const r = parseLegacyLocation(
      window.location.search,
      window.location.hash,
      window.location.pathname,
    );
    if (!r) return;
    setSection(r.openAs);
    if (r.inspectorTab) setActivityOpen(true);
    if (window.location.hash) {
      window.history.replaceState({}, "", window.location.pathname + window.location.search);
    }
  }, []);

  // First-run guided onboarding (lane B): once setup is done, show
  // the tour unless it was already finished or skipped. The flag is
  // localStorage only — the tour never appears again after that.
  useEffect(() => {
    if (setupNeeded !== false) return;
    try {
      if (!window.localStorage.getItem(ONBOARDING_KEY)) {
        setShowOnboarding(true);
      }
    } catch {
      // Storage unavailable — no tour this session, no error.
    }
  }, [setupNeeded]);

  // Lane A (10.1): measured reply timing as plain text, e.g.
  // "First token 0.8s · full reply 12.3s". ttft is null when the
  // adapter did not stream (no first token to measure) — then only
  // the full-reply time is shown, never an invented TTFT.
  function formatTiming(ttftMs: number | null | undefined,
                        totalMs: number | null | undefined): string {
    const secs = (ms: number) => `${(ms / 1000).toFixed(1)}s`;
    if (ttftMs != null && totalMs != null) {
      return `First token ${secs(ttftMs)} · full reply ${secs(totalMs)}`;
    }
    if (totalMs != null) return `Full reply ${secs(totalMs)}`;
    return "";
  }

  // Lane A (10.9/10.11): GPU state (10 s poll — the VRAM number
  // only changes while a model loads or generates) and the
  // installed-model list for the picker (once, plus whenever the
  // health model changes).
  useEffect(() => {
    api.gpu().then(setGpu).catch(() => {});
    api.models().then((r) => setInstalledModels(r.models ?? [])).catch(() => {});
    const t = setInterval(() => {
      api.gpu().then(setGpu).catch(() => {});
      // Part E spec 20: the Local / Ollama-down pill must turn
      // within seconds of Ollama dying — health was fetched once
      // on mount, so refresh it on the same tick.
      api.health().then(setHealth).catch(() => {});
    }, 10000);
    return () => clearInterval(t);
  }, []);

  async function switchModel(name: string): Promise<boolean> {
    if (!name || name === health?.model) return false;
    try {
      const r = await api.selectModel(name);
      if (r.ok) {
        setHealth((h) => (h ? { ...h, model: r.model } : h));
        setError("");
        return true;
      }
      setError(r.error || "Could not switch model.");
      return false;
    } catch (e) {
      setError(friendlyError(e));
      return false;
    }
  }

  async function handleModelChange(name: string) {
    await switchModel(name);
  }

  // Part E spec 8: failures of one prompt in a row. The second
  // failure changes the offer on the card.
  function recordFailure(prompt: string): number {
    const next = (retryCountRef.current.get(prompt) ?? 0) + 1;
    retryCountRef.current.set(prompt, next);
    return next;
  }

  // Autonomy pill: re-read the mode whenever the section changes, so
  // a mode changed in Permissions is visible at once.
  useEffect(() => {
    api.autonomy.get().then(setAutonomy).catch(() => undefined);
  }, [section]);

  // Starter chips (spec 9b): first run only — three real questions
  // built from the user's actual documents, never hardcoded
  // invoices. Fewer than three documents means fewer chips; no
  // documents means no chips at all. The fetch runs whenever the
  // chat is shown empty (not just on first mount): a user who adds
  // their first documents and comes back to Chat must see the chips.
  useEffect(() => {
    if (section !== "chat" || chat.length !== 0) return;
    try {
      if (window.localStorage.getItem("ora-dot-starters-done")) return;
    } catch {
      return;
    }
    api.documents
      .list()
      .then((d) => {
        const titles = d.documents.slice(0, 3).map((doc) => doc.title);
        const questions = [
          titles[0] ? `Summarise “${titles[0]}”` : "",
          titles[1] ? `What is in “${titles[1]}”?` : "",
          titles[2] ? `What are the key points in “${titles[2]}”?` : "",
        ].filter((q) => q !== "");
        setStarters(questions);
      })
      .catch(() => {});
  }, [chat.length, section]);

  // Poll a running chat run for its real stage; append the reply only
  // when the run reaches a terminal state. Keyed on the run id, not
  // the run object: setRunning(s) replaces the object every poll,
  // and keying on it rebuilt the interval (and the SSE stream below)
  // every 700 ms while in-flight polls kept running.
  const runningId = running?.run_id ?? null;
  useEffect(() => {
    if (!runningId) return;
    const t = setInterval(async () => {
      try {
        const s = await api.chatRun(runningId);
        if (handledRunRef.current.has(runningId)) return;
        setRunning(s);
        if (s.status === "done" || s.status === "error" || s.status === "cancelled") {
          // Exactly once: an overlapping poll that also sees the
          // terminal state returns above instead of appending again.
          handledRunRef.current.add(runningId);
          clearInterval(t);
          setLiveText("");
          setLiveTrace([]);
          const prompt = runPromptRef.current;
          const trace = s.tool_trace ?? [];
          if (s.status === "done" && s.result?.reply) {
            if (s.result.status === "failed") {
              // Part E spec 8/20: a failed turn keeps its plain reply
              // text AND gets a failure card with Retry under it —
              // never a dead end, never a bare code.
              const failure = {
                kind: "model_error",
                title: "The model could not answer",
                detail: s.result.reply,
                safe: "Nothing was changed. Your message and history are kept.",
                ...(s.result.failure ?? {}),
                prompt,
                attempts: recordFailure(prompt),
              } as RunFailure;
              setChat((c) => [
                ...c,
                {
                  role: "assistant",
                  content: s.result!.reply as string,
                  ran: s.result!.ran,
                  received_at: new Date().toISOString(),
                  run_id: s.run_id,
                  // Lane A (10.1): measured timing, from the run itself.
                  timing: formatTiming(s.result!.ttft_ms, s.result!.total_ms),
                  failure,
                  trace,
                },
              ]);
            } else {
              retryCountRef.current.delete(prompt);
              setChat((c) => [
                ...c,
                {
                  role: "assistant",
                  content: s.result!.reply as string,
                  ran: s.result!.ran,
                  skill: s.result!.skill,
                  structured: s.result!.structured,
                  actions: s.result!.actions,
                  citations: s.result!.citations ?? [],
                  citations_invalid: s.result!.citations_invalid ?? [],
                  missing_evidence: s.result!.missing_evidence ?? false,
                  browser_agent_offer: s.result!.browser_agent_offer ?? null,
                  needs_setup: s.result!.needs_setup ?? [],
                  credential_requests: (s.result!.credential_requests ?? []).map(
                    (r, i) => ({
                      ...r,
                      saved: false,
                      card_id: s.result!.cards?.filter(
                        (c) => c.kind === "credential",
                      )[i]?.id,
                    }),
                  ),
                  browser_agent_run_id: s.result!.browser_agent_run_id ?? null,
                  browser_agent_task: s.result!.browser_agent_task ?? null,
                  browser_card_id:
                    s.result!.cards?.find(
                      (c) => c.kind === "browser",
                    )?.id ?? null,
                  bot_id: s.result!.bot_id,
                  bot_name: s.result!.bot_name,
                  received_at: new Date().toISOString(),
                  run_id: s.run_id,
                  // Lane A (10.1): measured timing, from the run itself.
                  timing: formatTiming(s.result!.ttft_ms, s.result!.total_ms),
                  // Part E spec 18: the trace receipt for this turn.
                  trace,
                },
              ]);
            }
            // Approvals this run opened arrive with the result —
            // merge them now so the card renders under its turn
            // without waiting for the 3-second poll.
            if (s.result.pending_approvals?.length) {
              setApprovals((prev) => {
                const known = new Set(prev.map((a) => a.id));
                const fresh = (s.result!.pending_approvals as Approval[]).filter(
                  (a) => !known.has(a.id),
                );
                return fresh.length > 0 ? [...prev, ...fresh] : prev;
              });
            }
            if (s.result.conversation_id) {
              setConversationId(s.result.conversation_id);
              setReadOnly(false);
              // Lane B: the server now knows the message ids — merge
              // them into the local messages by position, so Edit /
              // Regenerate can target one exact message. Actions and
              // citations stay on the local messages; the merge only
              // adds ids. Temporary chats have no server rows.
              if (!s.result.conversation_id.startsWith("tmp-")) {
                void refreshMessageIds(s.result.conversation_id);
              }
              // Lane A (3.7): refresh the meter from the stored
              // history, which now includes this reply.
              api.conversations
                .get(s.result.conversation_id)
                .then((d) => {
                  setCtxUsage(d.context ?? null);
                  if (d.summary) setResumeSummary(d.summary);
                })
                .catch(() => {});
            }
          }
          if (
            s.status === "done" &&
            s.result?.reply &&
            s.result.status !== "failed"
          ) {
            setCelebrating(true);
            setTimeout(() => setCelebrating(false), 2600);
          }
          if (s.status === "cancelled") {
            // Lane A (1.15): Stop keeps the partial reply — the
            // streamed text so far, plus the marker. With no
            // streamed text, the marker alone (as before).
            const partial = (s.partial_reply || "").trim();
            setChat((c) => [
              ...c,
              {
                role: "assistant",
                content: partial
                  ? `${partial}\n\nCancelled — this answer was stopped before it finished.`
                  : "Cancelled — this answer was stopped before it finished.",
                received_at: new Date().toISOString(),
                timing: formatTiming(s.ttft_ms, s.total_ms),
                trace,
              },
            ]);
          } else if (s.status === "error") {
            // Part E spec 8: a run that died gets a failure card,
            // not a bare "Error: ..." line.
            setChat((c) => [
              ...c,
              { role: "assistant",
                content: "Something went wrong while Dot was working.",
                received_at: new Date().toISOString(),
                timing: formatTiming(s.ttft_ms, s.total_ms),
                failure: {
                  kind: "run_error",
                  title: "Something went wrong while Dot was working.",
                  detail: s.error || "chat run failed",
                  safe: "Nothing was changed. Your message and history are kept.",
                  prompt,
                  attempts: recordFailure(prompt),
                },
                trace },
            ]);
          }
          setRunning(null);
          loadAudit();
          // A2 yield: the answer is in — resume the paused goal now.
          void resumeYieldedGoal();
        }
      } catch (e) {
        if (handledRunRef.current.has(runningId)) return;
        clearInterval(t);
        setError(friendlyError(e));
        setRunning(null);
        // A2 yield: even if the poll fails, the goal must not stay paused.
        void resumeYieldedGoal();
      }
    }, 700);
    return () => clearInterval(t);
  }, [runningId, loadAudit]);

  // Lane A (1.1): live token stream for the running turn. The SSE
  // endpoint sends each new slice as it arrives; the poll loop above
  // stays the authority for the terminal state, so a dropped stream
  // loses nothing. The running box shows liveText first (fastest),
  // falling back to the polled partial_reply. Part E spec 18: the
  // tool-call trace rides the same stream.
  useEffect(() => {
    if (!runningId) return;
    setLiveText("");
    setLiveTrace([]);
    const cancel = api.chatStream(runningId, (e) => {
      if (e.type === "token" && typeof e.text === "string") {
        setLiveText((prev) => (e.reset ? e.text! : prev + e.text!));
      } else if (e.type === "tool" && Array.isArray(e.trace)) {
        setLiveTrace(e.trace);
      } else if (e.type === "done") {
        setLiveText("");
      }
    });
    // Part E G23: Stop drops the browser's stream at once — the
    // cancel lives in a ref so stop() can call it directly.
    streamCancelRef.current = cancel;
    return () => {
      streamCancelRef.current = null;
      cancel();
    };
  }, [runningId]);

  // Undo countdown: starts at Approve (60 seconds), ticks down once
  // a second. At zero the card shows the action as final.
  useEffect(() => {
    const t = setInterval(() => {
      setApprovals((prev) =>
        prev.map((a) => {
          if (
            a.status !== "executed" ||
            !a.undoable ||
            a.remaining === undefined ||
            a.remaining <= 0
          ) {
            return a;
          }
          if (a.remaining <= 1) {
            return { ...a, status: "expired", remaining: 0 };
          }
          return { ...a, remaining: a.remaining - 1 };
        }),
      );
    }, 1000);
    return () => clearInterval(t);
  }, []);

  // G47: Ctrl+Z (Cmd+Z on Mac) undoes Dot's last file write — the
  // most recently executed, still-undoable approval inside its
  // 60-second window. Never fires while the user is typing: an
  // input / textarea / select / contenteditable keeps its native
  // text undo. When nothing is undoable, the key does nothing.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey) return;
      if (e.key.toLowerCase() !== "z") return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      const last = [...approvals].reverse().find(
        (a) =>
          a.status === "executed" &&
          a.undoable &&
          (a.remaining ?? 0) > 0,
      );
      if (last) {
        e.preventDefault();
        handleUndo(last.id);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [approvals]);

  async function handleApprove(
    id: number,
    credentialAuthorized = false,
    dontAskAgain = false,
    autoResumeBrowserAgent = false,
  ): Promise<boolean> {
    try {
      // Windows Hello (lane F): when hello_approvals is on, a click
      // is not enough — the OS prompt runs first, and the one-time
      // token it issues is what authorises the approval. If the
      // prompt fails or is cancelled, nothing is approved and the
      // card stays exactly as it was.
      let helloToken: string | null = null;
      if (helloStatus?.hello_approvals) {
        setError("Windows Hello check — use your fingerprint or PIN…");
        const verified = await api.hello.verify("approval");
        if (!verified.ok || !verified.token) {
          setError(
            verified.error ||
              "Windows Hello check did not pass — nothing was approved.",
          );
          return false;
        }
        helloToken = verified.token;
        setError("");
      }
      const res = await api.approvals.approve(
        id,
        credentialAuthorized,
        dontAskAgain,
        helloToken,
      );
      if (!res.ok || !res.approval) {
        const o = approveOutcome(res);
        // A second click on a decided card: nothing ran again — say so
        // and refresh so the card shows its real final state.
        if (o.kind === "info") {
          loadApprovals();
          setError(o.text);
        } else {
          setError(res.error || "Could not approve.");
        }
        return false;
      }
      const next = res.approval;
      setApprovals((prev) =>
        prev.map((a) =>
          a.id === id
            ? next.status === "executed" && next.undoable && next.undo_until
              ? {
                  ...next,
                  remaining: Math.max(
                    0,
                    Math.ceil(
                      (new Date(next.undo_until).getTime() - Date.now()) /
                        1000,
                    ),
                  ),
                }
              : next
            : a,
        ),
      );
      if (res.note) setError(res.note);
      // The card has vanished from the waiting list — say plainly
      // that it worked. A delete's FIRST confirmation has not run
      // anything yet (it waits for the second), so it gets no
      // "Successfully done" — the "confirm once more" note above
      // already says what happens next.
      if (next.status === "executed") {
        // AR-5: "Successfully done" only when it really ran ok; a run
        // that failed is shown as an error with its reason.
        if (next.result_ok === false) {
          setError(approveOutcome(res).text);
        } else {
          showSuccess(
            `✓ Successfully done — ${displayApprovalWhat(next)}`,
          );
        }
      }
      // House rule 2 (cards in chat): approving a browser-agent step
      // from the chat card must continue the run — the user already
      // approved the step, so resume it here. The Browser Agent pane
      // does its own resume after its card, so this runs only for
      // the chat dock (autoResumeBrowserAgent).
      if (autoResumeBrowserAgent && next.run_id?.startsWith("browser-agent-")) {
        const runId = Number(next.run_id.replace("browser-agent-", ""));
        if (runId) {
          try {
            await api.browserAgent.resume(runId);
          } catch {
            // The run may already have moved on — the pane shows its
            // real state; a failed resume here is not an error to show.
          }
        }
      }
      // AR-1: the server saved the result in the chat and started the
      // agent's next turn by itself — show the note and follow that run.
      // Nothing to type. E (2026-12-17): the resume is followed even
      // if an old run is live — the !running condition lost replies.
      if (res.resume_run && res.resume_note) {
        setChat((c) => [...c, { role: "tool", content: res.resume_note as string }]);
        setLiveText("");
        setLiveTrace([]);
        setRunning(res.resume_run);
      }
      loadAudit();
      return true;
    } catch (e) {
      setError(friendlyError(e));
      return false;
    }
  }

  // House rule 2: save a credential for a browser-agent run, from
  // the card in chat. The secret goes to the existing run-only
  // endpoint (memory only, never stored, never logged) — the same
  // endpoint the Browser Agent pane's secret box uses. T11: when
  // the card also ticks "Save in Secrets" (with an account id), the
  // same call saves the credential into Secrets too.
  async function handleSaveSecret(
    runId: number,
    name: string,
    value: string,
    saveToSecrets?: boolean,
    accountId?: string,
  ): Promise<string> {
    try {
      const r = await api.browserAgent.secret(
        runId,
        name,
        value,
        saveToSecrets,
        accountId,
      );
      if (!r.ok) return r.error || "Could not give the secret.";
      if (r.saved_to_secrets)
        return `Secret '${name}' given — and saved in Secrets.`;
      return `Secret '${name}' given — for this run only.`;
    } catch (e) {
      return e instanceof Error ? e.message : "Could not give the secret.";
    }
  }

  // Deny reasons live on the approval objects themselves (see
  // handleReject + loadApprovals): the durable record is the audit
  // log; the card shows the session's display copy.
  async function handleReject(id: number, reason?: string): Promise<boolean> {
    try {
      const res = await api.approvals.reject(id, reason);
      if (!res.ok || !res.approval) {
        setError(res.error || "Could not reject.");
        return false;
      }
      const clean = (reason ?? "").trim();
      setApprovals((prev) =>
        prev.map((a) =>
          a.id === id
            ? { ...res.approval!, deny_reason: clean || undefined }
            : a,
        ),
      );
      // The card has vanished from the waiting list — say plainly
      // that the denial landed (same receipt as an approval).
      showSuccess(`Denied — ${displayApprovalWhat(res.approval!)}`);
      // E (2026-12-17): on reject too the server runs a resume turn
      // — show the note and follow that run, so the answer lands in
      // the chat (before, there was silence after a reject).
      if (res.resume_run && res.resume_note) {
        setChat((c) => [...c, { role: "tool", content: res.resume_note as string }]);
        setLiveText("");
        setLiveTrace([]);
        setRunning(res.resume_run);
      }
      loadAudit();
      return true;
    } catch (e) {
      setError(friendlyError(e));
      return false;
    }
  }

  async function handleUndo(id: number) {
    try {
      const res = await api.approvals.undo(id);
      if (!res.ok || !res.approval) {
        setError(res.error || "Could not undo.");
        return;
      }
      setApprovals((prev) =>
        prev.map((a) => (a.id === id ? res.approval! : a)),
      );
      loadAudit();
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleTaskCreate(
    name: string,
    instruction: string,
    schedule_kind: string,
    schedule_value: string,
    trigger?: {
      trigger_kind?: string;
      event_match?: Record<string, string>;
    },
  ) {
    try {
      const res = await api.tasks.create(
        name,
        instruction,
        schedule_kind,
        schedule_value,
        trigger,
      );
      if (!res.ok || !res.task) {
        setError(res.error || "Could not add the task.");
        return;
      }
      setTasks((prev) => [...prev, res.task!]);
      // Phase 2: a webhook trigger's secret is shown ONCE — keep
      // it in state until the user says they copied it.
      if (res.webhook_secret && res.task.trigger_kind === "webhook") {
        setLastWebhookSecret({
          taskName: res.task.name,
          path: res.task.event_match.path ?? "",
          secret: res.webhook_secret,
        });
      }
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleTaskToggle(id: number, enabled: boolean) {
    try {
      const res = await api.tasks.update(id, { enabled });
      if (!res.ok || !res.task) {
        setError(res.error || "Could not update the task.");
        return;
      }
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? res.task! : t)),
      );
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleTaskDelete(id: number) {
    try {
      const res = await api.tasks.remove(id);
      if (!res.ok) {
        setError(res.error || "Could not delete the task.");
        return;
      }
      setTasks((prev) => prev.filter((t) => t.id !== id));
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleTaskRunNow(id: number) {
    try {
      const res = await api.tasks.runNow(id);
      if (!res.ok || !res.task) {
        setError(res.error || "Could not run the task.");
        return;
      }
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? res.task! : t)),
      );
      loadDrafts();
      loadAudit();
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // v2 scheduler extras (lane J): plain-words reminders, the morning
  // briefing, draft review, and the Windows sync button.
  async function handleTaskFromText(text: string) {
    try {
      const res = await api.tasks.fromText(text);
      if (!res.ok || !res.task) {
        setError(res.error || "Could not add the task.");
        return;
      }
      setTasks((prev) => [...prev, res.task!]);
      // Phase 2: a webhook trigger made from words also returns its
      // secret once — show it the same way.
      if (res.webhook_secret && res.task.trigger_kind === "webhook") {
        setLastWebhookSecret({
          taskName: res.task.name,
          path: res.task.event_match.path ?? "",
          secret: res.webhook_secret,
        });
      }
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleCreateDigest(time: string, days: string) {
    try {
      const res = await api.tasks.createDigest(time, days);
      if (!res.ok || !res.task) {
        setError(res.error || "Could not set up the briefing.");
        return;
      }
      setTasks((prev) => {
        const exists = prev.some((t) => t.id === res.task!.id);
        return exists
          ? prev.map((t) => (t.id === res.task!.id ? res.task! : t))
          : [...prev, res.task!];
      });
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleReviewDraft(id: number) {
    try {
      const res = await api.drafts.review(id);
      if (!res.ok) {
        setError(res.error || "Could not review the draft.");
        return;
      }
      setDrafts((prev) => prev.filter((d) => d.id !== id));
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // Phase 2 (triggers): Undo — dismiss the trigger's latest
  // pending draft. Nothing was ever sent, so there is nothing to
  // unsend; the output just stops waiting.
  async function handleTaskUndo(id: number) {
    try {
      const res = await api.tasks.undo(id);
      if (!res.ok) {
        setError(res.error || "Nothing to undo.");
        return;
      }
      loadDrafts();
      setSuccessNote("Undone — the last run's draft was dismissed.");
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleDismissDraft(id: number) {
    try {
      const res = await api.drafts.dismiss(id);
      if (!res.ok) {
        setError(res.error || "Could not dismiss the draft.");
        return;
      }
      setDrafts((prev) => prev.filter((d) => d.id !== id));
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function handleSyncWindows() {
    try {
      const res = await api.windowsScheduler.sync();
      if (!res.ok) {
        setError(
          res.error || res.errors?.join("; ") || "Windows sync failed.",
        );
        return;
      }
      loadWindowsStatus();
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // P2: open the actual excerpt for one citation, from the server —
  // the passage is re-read from the store, so it works after a
  // restart too. A passage that no longer resolves says so plainly.
  async function openExcerpt(passageId: string) {
    try {
      const d = await api.citations.get(passageId);
      setOpenExcerpts((o) => ({ ...o, [passageId]: d.citation.excerpt }));
    } catch {
      setExcerptMissing((o) => ({ ...o, [passageId]: true }));
    }
  }

  function hideExcerpt(passageId: string) {
    setOpenExcerpts((o) => {
      const next = { ...o };
      delete next[passageId];
      return next;
    });
  }

  // Lane B: merge server message ids into the local chat, by
  // position. Only ids are added — the local messages keep their
  // actions, citations and structured answers. When the counts
  // differ (a run raced the refresh), local state is left alone.
  async function refreshMessageIds(cid: string) {
    try {
      const d = await api.conversations.get(cid);
      setChat((c) => {
        if (d.messages.length !== c.length) return c;
        return c.map((m, i) => ({ ...m, id: d.messages[i].id }));
      });
    } catch {
      // Ids stay unset; Edit / Regenerate wait for the next load.
    }
  }

  // Lane B: open an older chat (Projects bar). Server messages carry
  // role + content + id, plus P2 citations re-attached server-side
  // to the message that cited them — source cards survive reopen.
  async function loadConversation(cid: string) {
    if (running) return;
    try {
      const d = await api.conversations.get(cid);
      setChat(
        d.messages.map((m) =>
          applyCards({
            id: m.id,
            role: m.role,
            content: m.content,
            cards: m.cards,
            citations: m.citations,
            bot_id: m.bot_id,
            bot_name: m.bot_name,
          }),
        ),
      );
      setConversationId(d.id);
      // Sidebar v3 chunk 1: one thread, many bots — a reopened chat
      // does NOT change the selected bot; an old per-bot thread opens
      // read-only.
      setReadOnly(!!d.read_only);
      // Lane A (3.2): reopening a chat with a stored summary shows
      // the "picking up where you left off" note once.
      if (d.summary) setResumeSummary(d.summary);
      setResumeDismissed(false);
      setEditingId(null);
      setReplyQuote(null);
      setAttachments([]);
      setError("");
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // Lane B: copy one message. Copies the plain text (for an answer,
  // the clean export text with its sources line).
  async function copyMessage(key: string, text: string) {
    const ok = await copyTextToClipboard(text);
    if (!ok) {
      setError("Could not copy — the clipboard is not available.");
      return;
    }
    setCopiedKey(key);
    window.setTimeout(() => {
      setCopiedKey((c) => (c === key ? null : c));
    }, 1500);
  }

  // G8: copy the last assistant answer in one tap (same clipboard
  // engine as every other Copy in Dot — see clipboard.ts).
  const [lastCopied, setLastCopied] = useState(false);
  const lastAssistant = [...chat]
    .reverse()
    .find((m) => m.role === "assistant");

  async function copyLastAnswer() {
    if (!lastAssistant) return;
    const ok = await copyTextToClipboard(lastAssistant.content);
    if (!ok) {
      setError("Could not copy — the clipboard is not available.");
      return;
    }
    setLastCopied(true);
    window.setTimeout(() => setLastCopied(false), 1500);
  }

  // Lane B: re-run the turn from one user message (its reply is
  // replaced). The local thread is cut back to that message first;
  // the new reply arrives through the normal run poll.
  async function regenerateFrom(userIndex: number) {
    const userMsg = chat[userIndex];
    if (!conversationId || !userMsg || userMsg.id === undefined || running) {
      return;
    }
    try {
      const r = await api.conversations.regenerate(conversationId);
      setChat((c) => c.slice(0, userIndex + 1));
      setRunning(r);
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // Lane B: save an edited user message — the turn re-runs from the
  // edited text with the same earlier history.
  async function saveEdit(index: number) {
    const m = chat[index];
    const text = editDraft.trim();
    if (
      !conversationId ||
      !m ||
      m.id === undefined ||
      !text ||
      running
    ) {
      return;
    }
    try {
      const r = await api.conversations.editMessage(
        conversationId,
        m.id,
        text,
      );
      setChat((c) =>
        c
          .slice(0, index + 1)
          .map((x, i) => (i === index ? { ...x, content: text } : x)),
      );
      setEditingId(null);
      setRunning(r);
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // AUTONOMY A2: resume the goal paused by a yield + one note in
  // this chat. Clear the ref first — an overlapping poll cannot
  // resume again or send a duplicate note. If the resume fails,
  // write the truth in the note, never a dead end.
  async function resumeYieldedGoal() {
    const gid = yieldGoalRef.current;
    if (!gid) return;
    yieldGoalRef.current = null;
    try {
      const r = await api.goals.resume(gid);
      setChat((c) => [
        ...c,
        {
          role: "tool",
          content: r.ok
            ? "Goal is running again — it picked up where it left off after your answer."
            : `The goal could not be resumed (${r.error || "error"}). Say 'continue' and I will try again.`,
        },
      ]);
    } catch (e) {
      setChat((c) => [
        ...c,
        {
          role: "tool",
          content: `The goal could not be resumed (${friendlyError(e)}). Say 'continue' and I will try again.`,
        },
      ]);
    }
  }

  // Part E spec 8: start a run for a prompt. `appendUser` is false
  // for Retry — the user message is already in the thread, and
  // duplicating it would lie about what was asked. `force` is for
  // Retry only: it skips the Ollama-down guard, because retrying IS
  // the probe for whether Ollama is back — a still-down Ollama
  // fails fast with a new card, which is the correct outcome.
  async function startRun(text: string, appendUser: boolean,
                          force = false,
                          imageAttachments: {
                            name: string; mime_type: string;
                            data_base64: string; width?: number;
                            height?: number;
                          }[] = [],
                          replyTo: {
                            message_id: number | null;
                            snippet: string;
                          } | null = null) {
    if (!text || sending || running || (ollamaDown && !force)) return false;
    // Sending your own message re-pins to the bottom: you asked,
    // you watch the answer arrive.
    if (appendUser) {
      pinnedToBottomRef.current = true;
      setChat((c) => [...c, { role: "user", content: text }]);
    }
    setSending(true);
    setError("");
    runPromptRef.current = text;
    // Lane A: a new turn starts with a blank live bubble.
    setLiveText("");
    setLiveTrace([]);
    try {
      // Phase 1 (bot roster): the turn runs as the active bot — its
      // persona, skill subset and model. An existing conversation's
      // bot wins over it on the server, so a reopened Coder thread
      // never silently becomes a Dot turn.
      const r = await api.chatStart(
        text,
        temporary ? null : conversationId,
        skillId || null,
        temporary,
        null,
        activeBotId,
        imageAttachments,
        replyTo,
        // Picking the main model again means "main model" — no
        // CPU-only reload of the big model.
        windowModel && windowModel !== health?.model ? windowModel : null,
        windowModel && windowModel !== health?.model ? 0 : null,
      );
      // A temporary chat has no stored conversation — its throwaway
      // id is never kept.
      if (r.conversation_id && !temporary) {
        setConversationId(r.conversation_id);
        setReadOnly(false);
      }
      setRunning(r);
      return true;
    } catch (e) {
      // Part E spec 8: a turn that never started gets a failure
      // card in the thread, not a banner — the prompt is preserved.
      setChat((c) => [
        ...c,
        {
          role: "assistant",
          content: "Dot could not start that turn.",
          received_at: new Date().toISOString(),
          failure: {
            kind: "send_failed",
            title: "Dot could not start that turn.",
            detail: friendlyError(e),
            safe: "Nothing was sent. Your message is kept.",
            prompt: text,
            attempts: recordFailure(text),
          },
        },
      ]);
    } finally {
      setSending(false);
    }
    return false;
  }

  // Clear the thread (preview's Clear button): messages go away and
  // the empty state returns. Disabled while a run is in progress.
  function clearChat() {
    if (running || sending) return;
    setChat([]);
    setConversationId(null);
    // Clear returns to the main chat — its input is always writable.
    setReadOnly(false);
    setError("");
  }

  async function send(prefill?: string) {
    const text = (prefill ?? input).trim();
    if ((!text && attachments.length === 0) || sending || running || ollamaDown || liveVoiceActive || readOnly) return;  // lane I: voice turn owns the run slot
    // "Add to Documents" files are saved first, at send. A file
    // whose save fails falls back to riding with the turn instead
    // of blocking it — the error above says what happened.
    const docs = attachments.filter((a) => a.destination === "documents");
    const inline = attachments.filter((a) => a.destination === "message");
    const savedNames: string[] = [];
    for (const d of docs) {
      if (await saveAttachmentAsDocument(d)) {
        savedNames.push(d.name);
      } else {
        inline.push(d);
      }
    }
    if (savedNames.length > 0) {
      setPendingFile(
        savedNames.length === 1
          ? savedNames[0]
          : `${savedNames.length} files — added to Documents`,
      );
    }
    // Nothing to say and nothing riding along: only Documents were
    // saved, so there is no turn to run.
    if (!text && inline.length === 0) {
      attachments.forEach(revokeThumb);
      setAttachments([]);
      setInput("");
      return;
    }
    // "Just this message" files ride with this turn only: text
    // contents are appended; image bytes go in a separate field to
    // the vision route and are uploaded to the PC so the saved path
    // marker is stored, so the vision_read_image tool reads
    // the photo (OCR, no download). If the upload fails the marker
    // tells the truth — no guessing.
    let composed = text;
    if (inline.length > 0) {
      const parts: string[] = [];
      for (const a of inline) {
        if (a.kind !== "image") {
          parts.push(`--- attached file: ${a.name} ---\n${a.content}`);
          continue;
        }
        let savedPath = "";
        if (a.file) {
          try {
            const r = await api.chatImageUpload(a.file);
            if (r.ok && r.path) savedPath = r.path;
          } catch {
            savedPath = "";
          }
        }
        parts.push(
          savedPath
            ? `[Attached image: ${a.name}` +
              (a.width && a.height ? ` (${a.width}×${a.height}, ${formatBytes(a.size)})` : "") +
              ` — saved on this PC at ${savedPath}. It will be read via the OCR/VLM vision route; the vision_read_image tool can also read that exact path.]`
            : `[Attached image: ${a.name} — upload to this PC failed, so Dot cannot read this photo. Say so plainly; do not guess what it shows.]`,
        );
      }
      composed = [text, "[Attached files]", ...parts]
        .filter(Boolean)
        .join("\n\n");
    }
    attachments.forEach(revokeThumb);
    setInput("");
    setAttachments([]);
    // First run is over: the starter chips never come back (spec 9b).
    try {
      window.localStorage.setItem("ora-dot-starters-done", "1");
    } catch {
      // Storage unavailable — the chips just show again next load.
    }
    setStarters([]);
    // One run-starter (lane A startRun): appends the composed user
    // message, resets the live bubble, and shows a failure card in
    // the thread if the turn never starts.
    const imageAttachments = inline
      .filter((a) => a.kind === "image" && a.dataBase64)
      .map((a) => ({
        name: a.name,
        mime_type: a.mimeType || "image/png",
        data_base64: a.dataBase64 as string,
        width: a.width,
        height: a.height,
      }));
    // The reply-quote goes with this turn; the box clears on send —
    // the quote does not stay stuck to the next message.
    const quote = replyQuote;
    setReplyQuote(null);
    // AUTONOMY A2 yield wire: while a goal is running, a chat
    // message goes to the goal first — 'rok do'/'stop' halt+save,
    // 'aage chalao'/'continue' resume signal, any other message =
    // yield (goal pauses, answer in this chat, then goal resumes).
    // If the goal check fails, normal chat — a message never sticks.
    if (text && inline.length === 0) {
      const lower = text.toLowerCase();
      try {
        const act = await api.goals.active();
        if (act.active) {
          const m = await api.goals.message(text);
          if (m.ok && m.action === "kill") {
            pinnedToBottomRef.current = true;
            setChat((c) => [
              ...c,
              { role: "user", content: text },
              {
                role: "tool",
                content:
                  "Goal stopped — its state is saved. Say 'continue' to resume it from there.",
              },
            ]);
            return;
          }
          if (m.ok && m.action === "resume") {
            pinnedToBottomRef.current = true;
            setChat((c) => [
              ...c,
              { role: "user", content: text },
              { role: "tool", content: "The goal is already running." },
            ]);
            return;
          }
          if (m.ok && m.action === "yield") {
            yieldGoalRef.current = act.active;
            pinnedToBottomRef.current = true;
            setChat((c) => [
              ...c,
              { role: "user", content: composed },
              {
                role: "tool",
                content:
                  "Goal paused — your answer first, then the goal will continue from where it left off.",
              },
            ]);
            const started = await startRun(
              composed, false, false, imageAttachments,
              quote
                ? { message_id: quote.messageId, snippet: quote.snippet }
                : null,
            );
            // If the turn never starts, the goal must not stay paused.
            if (!started) await resumeYieldedGoal();
            return;
          }
        } else if (["aage chalao", "resume karo", "chalao", "continue", "resume"].includes(lower)) {
          // A paused goal is not live — resume the newest paused
          // goal from the list. No paused goal = normal chat.
          const list = await api.goals.list();
          const paused = list.goals.find((g) => g.status === "paused");
          if (paused) {
            const r = await api.goals.resume(paused.goal_id);
            pinnedToBottomRef.current = true;
            setChat((c) => [
              ...c,
              { role: "user", content: text },
              {
                role: "tool",
                content: r.ok
                  ? "Goal is running again — it picked up where it left off."
                  : `The goal could not be resumed (${r.error || "error"}). You can resume it from the Goals page.`,
              },
            ]);
            return;
          }
        }
      } catch {
        // Goal check failed — normal chat goes ahead, no dead end.
        yieldGoalRef.current = null;
      }
    }
    await startRun(
      composed, true, false, imageAttachments,
      quote
        ? { message_id: quote.messageId, snippet: quote.snippet }
        : null,
    );
  }

  // Part E spec 8: Retry resends the preserved prompt — no retype,
  // no duplicate user bubble.
  async function retryTurn(prompt: string) {
    await startRun(prompt, false, true);
  }

  // Part E spec 8: switch model, then retry with the same prompt.
  async function retryWithModel(prompt: string, model: string) {
    if (await switchModel(model)) await startRun(prompt, false, true);
  }

  // Part E spec 8: load the preserved prompt into the composer so
  // the user can edit it before resending.
  function editPrompt(prompt: string) {
    setInput(prompt);
    composerRef.current?.focus();
  }

  async function stop() {
    if (!running) return;
    // Part E G23: drop the browser's SSE stream at once, then tell
    // the server — the generate stops, it is not just hidden.
    streamCancelRef.current?.();
    try {
      await api.chatStop(running.run_id);
    } catch (e) {
      setError(friendlyError(e));
    }
    // Lane A (1.15): do NOT setRunning(null) here. The poll loop
    // above owns the terminal transition: its next tick sees the
    // run "cancelled" and appends the partial reply + marker to
    // the thread. Clearing running here would tear the interval
    // down first and the partial reply would vanish from the
    // thread until a reload (the bug this fixes).
  }

  // Spec 23 — attachment / file-drop preview chips. Files and
  // images dropped, pasted, or picked into the chat become preview
  // chips above the composer BEFORE send: name, size, × to remove,
  // a thumbnail for images, and — for .txt/.md — a per-file choice
  // of "just this message" vs "Add to Documents". Nothing uploads
  // until send (no separate upload popup). Caps keep one turn sane:
  // 5 files, 20 KB per text file, 5 MB per image. A file that is
  // not an accepted type, or is too big, is refused plainly.
  const TEXT_ATTACH_TYPES = /\.(txt|md|csv|json|log)$/i;
  const IMAGE_ATTACH_TYPES = /\.(png|jpg|jpeg|gif|webp)$/i;
  const MAX_TEXT_ATTACH_BYTES = 20 * 1024;
  const MAX_IMAGE_ATTACH_BYTES = 5 * 1024 * 1024;
  const MAX_ATTACHMENTS = 5;

  function readImageSize(url: string): Promise<
    { width: number; height: number } | undefined
  > {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () =>
        resolve({ width: img.naturalWidth, height: img.naturalHeight });
      img.onerror = () => resolve(undefined);
      img.src = url;
    });
  }

  // Lane C — open a past conversation: the server returns the
  // messages WITH their database ids, so each one can branch.
  async function openConversation(id: string) {
    try {
      const d = await api.conversations.get(id);
      setChat(
        d.messages.map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
        })),
      );
      setConversationId(d.id);
      // Read-only belongs to the opened chat only: a normal chat
      // opened after an old one must be writable again, and an old
      // one opened here must be read-only.
      setReadOnly(!!d.read_only);
      // Phase 1: same as loadConversation — the thread's bot wins.
      setActiveBotId(d.bot_id || "main");
      // Lane A (3.2): reopening a chat with a stored summary shows
      // the "picking up where you left off" note once — same as
      // loadConversation below.
      if (d.summary) setResumeSummary(d.summary);
      setResumeDismissed(false);
      setEditingId(null);
      setAttachments([]);
      setError("");
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  // Lane C — branch the open conversation from one message: the new
  // chat holds the messages up to and including that message, and
  // opens at once. The original is untouched.
  async function handleBranch(messageId: number) {
    if (!conversationId || branchBusy) return;
    setBranchBusy(true);
    try {
      const r = await api.conversations.branch(conversationId, messageId);
      if (!r.ok || !r.conversation) {
        setError(r.error || "Could not branch this chat.");
        return;
      }
      await openConversation(r.conversation.id);
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      setBranchBusy(false);
    }
  }

  function revokeThumb(a: Attachment) {
    if (a.thumbUrl) URL.revokeObjectURL(a.thumbUrl);
  }

  async function addAttachmentFiles(files: File[] | FileList) {
    const list = Array.from(files);
    for (const f of list) {
      const isImage = IMAGE_ATTACH_TYPES.test(f.name);
      const isText = TEXT_ATTACH_TYPES.test(f.name);
      if (!isImage && !isText) {
        setError(
          `"${f.name}" cannot be attached — only plain-text files (.txt, .md, .csv, .json, .log) and images (.png, .jpg, .gif, .webp).`,
        );
        continue;
      }
      const limit = isImage
        ? MAX_IMAGE_ATTACH_BYTES
        : MAX_TEXT_ATTACH_BYTES;
      if (f.size > limit) {
        setError(
          `"${f.name}" is over ${formatBytes(limit)} — attach a smaller file.`,
        );
        continue;
      }
      if (attachments.length >= MAX_ATTACHMENTS) {
        setError(
          `At most ${MAX_ATTACHMENTS} files can be attached to one message.`,
        );
        break;
      }
      try {
        if (isImage) {
          const thumbUrl = URL.createObjectURL(f);
          const dims = await readImageSize(thumbUrl);
          const bytes = new Uint8Array(await f.arrayBuffer());
          let binary = "";
          for (let i = 0; i < bytes.length; i += 32768) {
            binary += String.fromCharCode(
              ...bytes.subarray(i, i + 32768));
          }
          const dataBase64 = window.btoa(binary);
          setAttachments((a) => [
            ...a,
            {
              name: f.name,
              size: f.size,
              kind: "image",
              content: "",
              file: f,
              thumbUrl,
              dataBase64,
              mimeType: f.type || "image/png",
              width: dims?.width,
              height: dims?.height,
              destination: "message",
            },
          ]);
        } else {
          const content = await f.text();
          setAttachments((a) => [
            ...a,
            {
              name: f.name,
              size: f.size,
              kind: "text",
              content,
              destination: "message",
            },
          ]);
        }
      } catch (e) {
        setError(friendlyError(e));
      }
    }
  }

  function removeAttachment(index: number) {
    setAttachments((list) => {
      const removed = list[index];
      if (removed) revokeThumb(removed);
      return list.filter((_, j) => j !== index);
    });
  }

  function setAttachmentDestination(
    index: number,
    destination: "message" | "documents",
  ) {
    setAttachments((list) =>
      list.map((a, j) => (j === index ? { ...a, destination } : a)),
    );
  }

  // Save one pending attachment as a Document (the "Add to
  // Documents" choice). Returns true when saved; on failure the
  // caller falls back to sending the content with the turn.
  async function saveAttachmentAsDocument(a: Attachment): Promise<boolean> {
    try {
      const title = a.name.replace(/\.(txt|md)$/i, "") || a.name;
      const r = await api.documents.create(title, a.content);
      if (!r.ok) {
        setError(r.error || `Could not save “${a.name}” as a document.`);
        return false;
      }
      return true;
    } catch (e) {
      setError(friendlyError(e));
      return false;
    }
  }

  // Chunk 2b: one door for every section id. Moved sections open
  // their Settings home; Browser focuses its chat card; the rest
  // open as before. `anchor` lets a caller name an exact item.
  function handleSelect(id: SectionId, anchor?: string | null) {
    const r = routeSelect(id);
    setSideOpen(false);
    if (r.kind === "settings") {
      setSettingsAnchor(anchor ?? r.anchor);
      setSettingsNavKey((n) => n + 1);
      setSection("settings");
      return;
    }
    if (r.kind === "browser") {
      const run = activeRunList[0];
      if (!run) {
        setSection("browser-agent"); // nothing active: the old pane
        return;
      }
      setSection("chat");
      if (run.conversation_id && run.conversation_id !== conversationId) {
        void loadConversation(run.conversation_id);
      }
      setFocusRunId(run.id);
      return;
    }
    setSection(r.id);
  }

  // Focus the card once it is in the DOM (it may need a chat load).
  useEffect(() => {
    if (focusRunId === null || section !== "chat") return;
    const el = document.getElementById(`browser-card-${focusRunId}`);
    if (!el) return;
    el.scrollIntoView?.({ block: "center" });
    el.focus();
    setFocusRunId(null);
  }, [focusRunId, section, chat]);

  // Chunk 3: Ctrl+K "Open <X> card" puts a Memory / Documents / Drop
  // Inbox card in the chat. The server saves it as a message, so a
  // reload shows it again.
  async function openCard(
    kind: "memory" | "documents" | "inbox" | "credential" | "notes" | "vault" | "triggers" | "plugins" | "media",
  ) {
    setSideOpen(false);
    try {
      const r = await api.cards.open(kind, conversationId);
      if (!r.ok || !r.message || !r.conversation_id) {
        setError("Could not open that card.");
        return;
      }
      setSection("chat");
      setConversationId(r.conversation_id);
      const msg = applyCards(r.message);
      setChat((prev) => [...prev, msg]);
      setError("");
    } catch {
      setError("Could not open that card.");
    }
  }

  function startVoice() {
    setSection("voice");
    setAutoListen(true);
  }

  // Always-on-top pin (v2 item 11.2): the state lives on the server
  // and the Windows tray companion applies it to the Dot browser
  // window. Saving still works when the companion is not running —
  // it applies the pin when it next starts — but the user is told
  // plainly instead of seeing a pin that does nothing.
  async function togglePin() {
    try {
      const next = !(desktop?.pinned ?? false);
      const r = await api.desktop.setPin(next);
      setDesktop(r);
      if (!r.companion_alive) {
        setError(
          "Pin saved, but the Windows tray companion is not running — " +
            "it starts with the launcher on your PC and applies the " +
            "pin then.",
        );
      }
    } catch (e) {
      setError(friendlyError(e));
    }
  }

  async function saveSetup() {
    if (!setupName.trim() || setupBusy) return;
    setSetupBusy(true);
    setError("");
    try {
      const r = await api.setup.createOwner(setupName.trim(), setupModel);
      if (!r.ok) setError(r.error || "Could not finish setup.");
      else {
        setOwnerName(setupName.trim());
        setSetupNeeded(false);
        api.health().then(setHealth).catch(() => undefined);
      }
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      setSetupBusy(false);
    }
  }

  // Keyboard shortcuts (v2 items 1.18/1.19). Ctrl/Cmd+K works even
  // while typing; the rest are ignored inside a field so they never
  // steal text. Alt+N new chat, Alt+V voice, Ctrl/Cmd+. stops a run.
  // The listener re-binds every render on purpose, so it always
  // closes over the current run/chat state.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const t = e.target as HTMLElement | null;
      const typing =
        !!t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.tagName === "SELECT" ||
          t.isContentEditable);
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteBySlash(false);
        setPaletteOpen((v) => !v);
        return;
      }
      if (typing) return;
      if (e.altKey && !mod && e.key.toLowerCase() === "n") {
        e.preventDefault();
        clearChat();
        setSection("chat");
      } else if (e.altKey && !mod && e.key.toLowerCase() === "v") {
        e.preventDefault();
        startVoice();
      } else if (mod && e.key === ".") {
        e.preventDefault();
        stop();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // Command palette entries (v2 item 1.18). Only real commands are
  // listed — one that cannot run right now shows disabled with its
  // reason, never as a working entry.
  const paletteCommands: PaletteCommand[] = [
    {
      id: "new-chat",
      label: "New chat",
      hint: "Alt+N",
      group: "Chat",
      run: () => {
        clearChat();
        setSection("chat");
      },
    },
    {
      id: "clear-chat",
      label: "Clear this chat",
      group: "Chat",
      run: clearChat,
      disabled: chat.length === 0 || !!running || sending,
      disabledReason:
        chat.length === 0
          ? "Chat is already empty"
          : "Wait for the reply to finish",
    },
    {
      id: "stop",
      label: "Stop reply",
      hint: "Ctrl+.",
      group: "Chat",
      run: stop,
      disabled: !running,
      disabledReason: "No reply running",
    },
    {
      id: "voice-listen",
      label: "Voice — start listening",
      hint: "Alt+V",
      group: "Chat",
      run: startVoice,
    },
    // Sidebar v3 chunk 1: an explicit registry (commandRegistry.ts),
    // not built from the nav — a section can leave the nav and its
    // command stays.
    // Chunk 3: the chat-card home of each moved section.
    {
      id: "open-memory-card",
      label: "Open Memory card",
      group: "Cards",
      run: () => void openCard("memory"),
    },
    {
      id: "open-documents-card",
      label: "Open Documents card",
      group: "Cards",
      run: () => void openCard("documents"),
    },
    {
      id: "open-credential-card",
      label: "Add a token or key",
      group: "Cards",
      run: () => void openCard("credential"),
    },
    {
      id: "manage-tokens",
      label: "Manage tokens",
      group: "Cards",
      run: () => handleSelect("vault", null),
    },
    {
      id: "open-inbox-card",
      label: "Open Drop Inbox card",
      group: "Cards",
      run: () => void openCard("inbox"),
    },
    // Chunk 4: Notes, Secrets (names only) and Triggers.
    {
      id: "open-notes-card",
      label: "Open Notes card",
      group: "Cards",
      run: () => void openCard("notes"),
    },
    {
      id: "open-secrets-card",
      label: "Open Secrets card",
      group: "Cards",
      run: () => void openCard("vault"),
    },
    {
      id: "open-triggers-card",
      label: "Open Triggers card",
      group: "Cards",
      run: () => void openCard("triggers"),
    },
    // Chunk 5: Plugins (SkillSpector-gated) and Media.
    {
      id: "open-plugins-card",
      label: "Open Plugins card",
      group: "Cards",
      run: () => void openCard("plugins"),
    },
    {
      id: "open-media-card",
      label: "Open Media card",
      group: "Cards",
      run: () => void openCard("media"),
    },
    // Chunk 6: Settings itself (GO_TO_COMMANDS is a pinned registry).
    {
      id: "go-settings",
      label: "Go to Settings",
      group: "Go to",
      run: () => handleSelect("settings", null),
    },
    ...GO_TO_COMMANDS.map((c) => ({
      id: c.id,
      label: c.label,
      group: "Go to",
      run: () => {
        handleSelect(c.section, c.settingsAnchor ?? null);
      },
    })),
    {
      id: "toggle-theme",
      label:
        theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
      group: "View",
      run: () =>
        setTheme((t) => (t === "dark" ? "light" : "dark")),
    },
    {
      id: "toggle-sidebar",
      label: sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar",
      hint: "Ctrl+B",
      group: "View",
      run: handleSidebarToggle,
    },
    {
      id: "toggle-activity",
      label: activityOpen ? "Hide Activity" : "Show Activity",
      group: "View",
      run: () => setActivityOpen((v) => !v),
    },
    {
      id: "toggle-pin",
      label: desktop?.pinned
        ? "Unpin Dot window (always-on-top off)"
        : "Pin Dot window on top",
      group: "View",
      run: togglePin,
    },
  ];

  const approvalsPending = approvals.filter(
    (a) => a.status === "pending" || a.status === "awaiting_second",
  ).length;
  // Ollama gate: the Local pill and the chat composer trust only a
  // real /api/health answer. health === null means "not answered
  // yet" (still loading) — chat stays usable until a real answer
  // says Ollama is down, so a slow first load never locks the user
  // out. When Ollama IS down, chat is disabled and says so — no
  // invented reply, no wasted run.
  const ollamaDown = health !== null && !health.ollama_available;
  // Spec 1 — in-thread approvals. A card belongs to the turn whose
  // run id it carries: the assistant message App stamped with that
  // run id when the run finished, or the turn still running. A
  // pending chat approval with no matching turn (reloaded chat,
  // cancelled run) falls back to the end of the thread. Everything
  // else — scheduled runs, other conversations, and browser-agent
  // steps with no inline card in this thread — stays in the bottom
  // dock (firstWaiting below). Browser steps for a run shown in a
  // BrowserChatCard render inside that card instead.
  const turnRunIds = new Set(
    chat.map((m) => m.run_id).filter((id): id is string => Boolean(id)),
  );
  const inThreadForRun = (runId: string | undefined) =>
    runId
      ? approvals.filter(
          (a) =>
            a.run_id === runId &&
            (a.status === "pending" || a.status === "awaiting_second"),
        )
      : [];
  const fallbackInThread = approvals.filter(
    (a) =>
      (a.status === "pending" || a.status === "awaiting_second") &&
      a.source === "chat" &&
      (!a.run_id ||
        (!turnRunIds.has(a.run_id) && running?.run_id !== a.run_id)),
  );
  const inThreadIds = new Set([
    ...approvals
      .filter(
        (a) =>
          a.run_id &&
          (turnRunIds.has(a.run_id) || running?.run_id === a.run_id),
      )
      .map((a) => a.id),
    ...fallbackInThread.map((a) => a.id),
  ]);
  const inlineBrowserIds = new Set([
    ...inlineBrowserRunIds,
    ...chat
      .map((m) => m.browser_agent_run_id)
      .filter((id): id is number => typeof id === "number"),
  ]);
  const firstWaiting = approvals.find(
    (a) =>
      (a.status === "pending" || a.status === "awaiting_second") &&
      !inThreadIds.has(a.id) &&
      !(
        a.run_id?.startsWith("browser-agent-") &&
        inlineBrowserIds.has(Number(a.run_id.replace("browser-agent-", "")))
      ),
  );
  const headerTitle =
    SECTIONS.find((s) => s.id === section)?.label ??
    (section === "settings" ? "Settings" : "Chat");
  // Mic/Send merge (Teji, 2026-12-15, phone screenshot): one button
  // slot at the end of the composer row. Empty input shows the
  // dictation mic; typing (or attaching) converts it to Send.
  const showSend = input.trim().length > 0 || attachments.length > 0;

  if (setupNeeded === null) {
    return (
      <div className="setup">
        <h1>ORA Dot</h1>
        <p className="hint">Loading…</p>
      </div>
    );
  }

  // First launch: the owner sets up the app before anything else.
  // This screen only ever appears on the desktop itself — owner
  // setup is refused over the tunnel or the local network.
  if (setupNeeded) {
    return (
      <div className="app">
        <div className="setup">
          <h1>Welcome to ORA Dot</h1>
          <p className="hint">
            First launch — tell the app who its owner is. This stays on
            this computer and is never sent anywhere.
          </p>
          {error && <p className="error">{error}</p>}
          <div className="form">
            <input
              value={setupName}
              onChange={(e) => setSetupName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && saveSetup()}
              placeholder="Your name — e.g. Teji"
              autoFocus
            />
            <input
              value={setupModel}
              onChange={(e) => setSetupModel(e.target.value)}
              placeholder="Default model — e.g. qwen3:8b"
              title="The Ollama model ORA dot uses. It must be pulled in Ollama first."
            />
            <button onClick={saveSetup} disabled={setupBusy || !setupName.trim()}>
              {setupBusy ? "Setting up…" : "Set up ORA Dot"}
            </button>
          </div>
          <p className="hint">
            ORA Dot only acts when you ask — a change needs your approval
            on its action card, and a delete needs two confirmations.
            Everything it does is written in the audit log.
          </p>
        </div>
      </div>
    );
  }

  const paneFor = (id: SectionId): ReactNode => {
    switch (id) {
      case "documents":
        return (
          <DocumentsPane
            onError={setError}
            openDocId={openDocId}
            onOpenHandled={() => setOpenDocId(null)}
          />
        );
      case "memory":
        return (
          <MemoryPane />
        );
      case "notes":
        return (
          <NotesPane />
        );
      case "devices":
        return (
          <DevicesPane />
        );
      case "browser-agent":
        return (
          <BrowserAgentPane
            approvals={approvals}
            onApprove={handleApprove}
            onReject={handleReject}
            onUndo={handleUndo}
            helloRequired={helloStatus?.hello_approvals ?? false}
          />
        );
      case "approvals":
        return (
          <div className="section">
            <ApprovalsPane
              approvals={approvals}
              loading={approvalsLoading}
              loadError={approvalsError}
              onRetryApprovals={loadApprovals}
              onApprove={handleApprove}
              onReject={handleReject}
              onUndo={handleUndo}
              helloRequired={helloStatus?.hello_approvals ?? false}
              onSeeInChat={(cid) => {
                setSection("chat");
                void openConversation(cid);
              }}
            />
          </div>
        );
      case "tasks":
        return (
          <div className="section">
            <ScheduledTasksPane
              tasks={tasks}
              loading={tasksLoading}
              loadError={tasksError}
              onRetryTasks={loadTasks}
              onCreate={handleTaskCreate}
              onToggle={handleTaskToggle}
              onDelete={handleTaskDelete}
              onRunNow={handleTaskRunNow}
              onUndo={handleTaskUndo}
              drafts={drafts}
              events={triggerEvents}
              webhookSecret={lastWebhookSecret}
              onDismissWebhookSecret={() => setLastWebhookSecret(null)}
              onCreateFromText={handleTaskFromText}
              onCreateDigest={handleCreateDigest}
              onReviewDraft={handleReviewDraft}
              onDismissDraft={handleDismissDraft}
              windowsStatus={windowsStatus}
              onSyncWindows={handleSyncWindows}
            />
          </div>
        );
      case "studio":
        return (
          <div className="section">
            <StudioPane />
          </div>
        );
      case "skills":
        return (
          <div className="section">
            <SkillsPane />
          </div>
        );
      case "inbox":
        return (
          <div className="section">
            <DropInboxPane />
          </div>
        );
      case "vault":
        return (
          <div className="section">
            <VaultPane />
          </div>
        );
      case "voice":
        return (
          <div className="section">
            <VoicePane
              autoListen={autoListen}
              onAutoListenDone={() => setAutoListen(false)}
            />
          </div>
        );
      case "sources":
        return (
          <div className="section">
            <CitedSourcesPane />
          </div>
        );
      case "connectors":
        return (
          <div className="section">
            <ConnectorsPane />
          </div>
        );
      case "profile":
        return (
          <div className="section">
            <ProfilePane
              onSaved={(ownerName) => {
                setOwnerName(ownerName);
                api.health().then(setHealth).catch(() => undefined);
              }}
            />
          </div>
        );
      case "permissions":
        return (
          <div className="section">
            <PermissionsPane />
          </div>
        );
      default:
        return null;
    }
  };

  return (
    <div
      className={`app${sidebarHidden ? " nav-hidden" : ""}${sidebarCollapsed ? " nav-rail" : ""}${activityOpen ? "" : " inspector-closed"}${sideOpen ? " side-open" : ""}`}
    >
      <Sidebar
        section={section}
        onSelect={handleSelect}
        onOpenSettings={() => handleSelect("settings")}
        approvalsPending={approvalsPending}
        inboxNew={inboxNew}
        activeRuns={activeRunList.length}
        ownerName={ownerName}
        collapsed={sidebarCollapsed}
        roster={
          <BotRoster
            bots={bots}
            activeBotId={activeBotId}
            collapsed={sidebarCollapsed}
            models={installedModels}
            defaultModel={health?.model ?? "qwen3:8b"}
            skills={skills}
            onSelect={(id) => switchBot(id)}
            onCreate={createBot}
            onUpdate={updateBot}
            onRemove={removeBot}
            voices={piperVoices}
            onPlaybookExport={exportPlaybook}
            onPlaybookPreview={previewPlaybook}
            onPlaybookApply={applyPlaybook}
          />
        }
      />
      {sideOpen && (
        <div
          className="backdrop"
          onClick={() => setSideOpen(false)}
          aria-hidden="true"
        />
      )}
      {/* Part E spec 21: the crash boundary wraps the main chat
          column only — the sidebar lives outside it, so a crash in
          the chat never takes the navigation (or the thread) with it. */}
      <ErrorBoundary>
      <div className="main">
        <header className="top">
          <button
            type="button"
            className="icon-btn menu-btn"
            onClick={() => setSideOpen(true)}
            aria-label="Open navigation"
          >
            ☰ Menu
          </button>
          <button
            type="button"
            className="icon-btn sidebar-toggle"
            onClick={handleSidebarToggle}
            aria-label={
              sidebarHidden || sidebarCollapsed
                ? "Expand sidebar"
                : "Collapse sidebar"
            }
            title={
              sidebarHidden || sidebarCollapsed
                ? "Expand sidebar (Ctrl+B)"
                : "Collapse sidebar (Ctrl+B)"
            }
          >
            {sidebarHidden || sidebarCollapsed ? "»" : "«"}
          </button>
          {/* Teji 2026-12-17 22:48: the top-left corner teddy
              removed — Chat title as it was. The Generating
              teddy stays in the dock. */}
          <h1>{headerTitle}</h1>
          <div className="header-actions">
            {skillId !== "" || skillOpen ? (
              <select
                className="skill-select"
                value={skillId}
                onChange={(e) => {
                  setSkillId(e.target.value);
                  if (e.target.value === "") setSkillOpen(false);
                }}
                aria-label="Skill"
              >
                <option value="">Auto — Dot picks the skill</option>
                {skills.map((s) => (
                  <option key={s.name} value={s.name}>
                    {s.name} — {s.description}
                  </option>
                ))}
              </select>
            ) : (
              <button
                type="button"
                className="icon-btn skill-btn"
                onClick={() => setSkillOpen(true)}
                title="Skill: Auto — Dot picks. Tap to choose a skill."
                aria-label="Skill is Auto. Choose a skill"
              >
                Skill
              </button>
            )}
            {/* Connection status ek hi jagah dikhta hai — bottom
                OnlineLight pill (state machine api/connection.ts).
                Header pill hata diya (Teji 2026-12-18): insert/
                remove par header buttons shift hote the. */}
            <span className="model">
              {health ? (
                health.ollama_available ? (
                  <span className="pill-local">Local</span>
                ) : (
                  <span className="pill-offline">Ollama down</span>
                )
              ) : null}
              {installedModels.length > 0 ? (
                <ModelSelect
                  models={installedModels}
                  value={health?.model ?? ""}
                  onChange={handleModelChange}
                />
              ) : (
                <>{health ? `model ${health.model}` : "model …"}</>
              )}
            </span>
            {/* Lane A (10.9): GPU-busy / VRAM, from the live system.
                Hidden while Ollama is down (the pill above says so). */}
            {gpu && gpu.ollama_available && (
              <span
                className={`gpu-pill${gpu.busy ? " busy" : ""}`}
                title={
                  gpu.models_loaded.length > 0
                    ? `Loaded: ${gpu.models_loaded
                        .map((m) => m.name)
                        .join(", ")}`
                    : "No model loaded right now"
                }
              >
                {gpu.busy
                  ? "GPU busy"
                  : gpu.vram_bytes > 0
                    ? `GPU free · VRAM ${formatBytes(gpu.vram_bytes)}`
                    : "GPU free"}
              </span>
            )}
            {/* NOTE (rebase onto #45): no Scheduler pill here —
                #45's preview-match test forbids it in the top bar;
                scheduler state lives in ScheduledTasksPane. */}
            {/* Jarvis talk lives in the top header (Teji,
                2026-12-15) — ComposerVoice portals its toggle
                into this slot; it no longer crowds the composer. */}
            <span className="jarvis-slot" ref={setJarvisSlot} />
            <button
              type="button"
              className="icon-btn approvals-btn"
              onClick={() => setSection("approvals")}
              aria-label={
                approvalsPending > 0
                  ? `Approvals, ${approvalsPending} waiting`
                  : "Approvals"
              }
            >
              Approvals
              {approvalsPending > 0 && (
                <span className="tag count">{approvalsPending}</span>
              )}
            </button>
            <button
              type="button"
              className="pill-mode"
              onClick={() => setSection("permissions")}
              title="Autonomy mode — tap for trust settings. Deny rules always win; deletes always need two confirmations."
              aria-label={`Autonomy mode: ${autonomy?.label ?? "…"}. Open trust settings.`}
            >
              {autonomy?.label ?? "Mode …"}
            </button>
            <DayNightSwitch
              theme={theme}
              onToggle={() =>
                setTheme((t) => (t === "dark" ? "light" : "dark"))
              }
            />
            <button
              type="button"
              className="icon-btn cmd-btn"
              onClick={() => setPaletteOpen(true)}
              title="Commands (Ctrl+K)"
              aria-label="Open command palette"
            >
              Commands
            </button>
            <button
              type="button"
              className="icon-btn pin-btn"
              onClick={togglePin}
              title={
                desktop?.companion_alive
                  ? desktop.pinned
                    ? "Dot window is pinned on top — click to unpin"
                    : "Pin the Dot window on top"
                  : "Pin the Dot window on top (needs the Windows tray companion — it starts with the launcher on your PC)"
              }
              aria-label="Pin Dot window on top"
              aria-pressed={desktop?.pinned ?? false}
            >
              {desktop?.pinned ? "Pinned" : "Pin"}
            </button>
            <button
              type="button"
              className="icon-btn activity-btn"
              onClick={() => setActivityOpen((v) => !v)}
            >
              {activityOpen ? "Hide Activity" : "Activity"}
            </button>
          </div>
        </header>

        {error && section !== "documents" && (
          <p className="error" style={{ padding: "10px 28px 0" }}>
            {error}
          </p>
        )}
        {successNote && section !== "documents" && (
          <p
            className="success"
            role="status"
            style={{ padding: "10px 28px 0" }}
          >
            {successNote}
          </p>
        )}

        {section !== "chat" && (
          <div className="section-backbar">
            <button
              type="button"
              className="btn btn-sm back-btn"
              onClick={() => setSection("chat")}
              aria-label="Back to chat"
              title="Back to chat"
            >
              ← Back to chat
            </button>
            <span className="section-backbar-title">{headerTitle}</span>
          </div>
        )}

        {section === "chat" ? (
          <>
            {/* Project controls merged into the New chat row, left
                top (Teji, 2026-12-14): make a project right here
                next to New chat, no separate bar above the thread. */}
            <div
              className="actions"
              style={{
                padding: "8px 28px 0",
                gap: 8,
                display: "flex",
                alignItems: "center",
                flexWrap: "wrap",
              }}
            >
              <span
                role="tablist"
                aria-label="Chat windows"
                style={{ display: "flex", gap: 6, flexWrap: "wrap", maxWidth: "100%" }}
              >
                {windowTabs.map((w) => {
                  const st =
                    w.id === activeWindowId
                      ? running
                        ? "working"
                        : undefined
                      : windowStatus[w.id];
                  return (
                    <span key={w.id} style={{ display: "inline-flex", gap: 2 }}>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={w.id === activeWindowId}
                        className="btn btn-sm"
                        onClick={() => switchWindow(w.id)}
                        aria-label={`Window ${w.id}${st === "working" ? " — working" : st === "done" ? " — done" : ""}`}
                        title={
                          st === "working"
                            ? "This window is still working"
                            : st === "done"
                              ? "This window finished — tap to see the answer"
                              : `Window ${w.id}`
                        }
                      >
                        Window {w.id}
                        {st === "working" ? " ●" : st === "done" ? " ✓" : ""}
                      </button>
                      {w.id !== activeWindowId && windowTabs.length > 1 && st !== "working" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => closeWindow(w.id)}
                          aria-label={`Close window ${w.id}`}
                          title={`Close window ${w.id}`}
                        >
                          ✕
                        </button>
                      )}
                    </span>
                  );
                })}
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={openNewWindow}
                  title="Open a second chat window — the first window keeps working"
                >
                  + New window
                </button>
                {installedModels.length > 0 && (
                  <select
                    aria-label="Window model"
                    title="Model for this window. A different model than the other window runs at the same time, on CPU, so nothing queues."
                    value={windowModel ?? ""}
                    onChange={(e) => setWindowModel(e.target.value || null)}
                    style={{ maxWidth: "min(220px, 60vw)" }}
                  >
                    <option value="">
                      Main model{health?.model ? ` (${health.model})` : ""}
                    </option>
                    {installedModels.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                )}
              </span>
              <button
                type="button"
                className="btn"
                onClick={newChat}
                disabled={chat.length === 0 && !conversationId}
              >
                New chat
              </button>
              {/* Teji, 2026-12-16 (phone screenshot): once the chat
                  has started, the top Project / New project controls
                  hide automatically — they only show on a fresh
                  empty chat. New chat itself stays. */}
              {chat.length === 0 && !running && (
                <ProjectsBar
                  conversationId={conversationId}
                  onLoadConversation={(id) => void loadConversation(id)}
                />
              )}
            </div>
            {histOpen && (
              <ChatHistoryPanel
                openConversationId={conversationId}
                botId={activeBotId}
                onOpenConversation={openConversation}
                onNewChat={newChat}
                onClose={() => setHistOpen(false)}
              />
            )}
            <div
              ref={threadRef}
              className={`thread dropzone${chatDragging ? " dragging" : ""}`}
              role="log"
              aria-label="Chat history"
              onScroll={(e) => {
                const t = e.currentTarget;
                pinnedToBottomRef.current =
                  t.scrollHeight - t.scrollTop - t.clientHeight <= 120;
              }}
              onDragOver={(e) => {
                e.preventDefault();
                chatDragDepth.current += 1;
                setChatDragging(true);
              }}
              onDragLeave={() => {
                chatDragDepth.current = Math.max(0, chatDragDepth.current - 1);
                if (chatDragDepth.current === 0) setChatDragging(false);
              }}
              onDrop={(e) => {
                e.preventDefault();
                chatDragDepth.current = 0;
                setChatDragging(false);
                // Spec 23: every dropped file or image becomes a
                // preview chip above the composer — nothing uploads
                // until send, and the choice on the chip decides
                // "just this message" vs "Add to Documents".
                const files = Array.from(e.dataTransfer.files ?? []);
                void addAttachmentFiles(files);
              }}
            >
              <div className="col">
                {/* Lane A (3.2): pick up where you left off — the
                    stored summary of this conversation's earlier
                    turns, shown once when a chat with a summary is
                    reopened. Dismissible; Dot already has the
                    summary in context either way. */}
                {/* Sidebar v3 chunk 1: the home of the old per-bot chats,
                    right above the conversation. */}
                {/* Same rule as the project controls above: Old chats
                    hides once the chat has started. */}
                {chat.length === 0 && !running && (
                  <OldChats onOpen={(id) => void loadConversation(id)} />
                )}
                {readOnly && (
                  <p className="note" role="status" data-testid="read-only-note">
                    This is an old bot chat — you can read it, but new
                    messages go in the main chat.{" "}
                    <button type="button" className="btn btn-sm" onClick={newChat}>
                      Back to the main chat
                    </button>
                  </p>
                )}
                {resumeSummary && !resumeDismissed && chat.length > 0 && (
                  <div className="resume-note">
                    <span>
                      <b>Picking up where you left off: </b>
                      {resumeSummary}
                    </span>
                    <button
                      type="button"
                      onClick={() => setResumeDismissed(true)}
                      aria-label="Dismiss summary"
                    >
                      ✕
                    </button>
                  </div>
                )}
                {chat.length === 0 && !running && (
                  <div className="chat-welcome">
                    <b>Ask Dot anything about your documents.</b>
                    <p style={{ marginTop: 6 }}>
                      Start with a question — or add a document first, then
                      ask about it. Answers show the source they came from;
                      an answer without a source is marked clearly.
                    </p>
                    {starters.length > 0 && (
                      <div className="starter-chips">
                        {starters.map((q) => (
                          <button
                            key={q}
                            type="button"
                            className="starter-chip"
                            onClick={() => send(q)}
                          >
                            {q}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                {chat.map((m, i) => {
                  // Lane B: the user message this answer belongs to —
                  // Regenerate re-runs the turn from it.
                  let prevUser = -1;
                  for (let j = i - 1; j >= 0; j--) {
                    if (chat[j].role === "user") {
                      prevUser = j;
                      break;
                    }
                  }
                  if (m.role === "tool") {
                    // AR-1: an approved card's result, saved in the chat.
                    // A small note — never the user's words, never a Dot
                    // reply. The server label is not shown, and neither
                    // is the internal resume instruction old saved notes
                    // still carry (approval #133 leak).
                    return (
                      <p key={i} className="note" role="status">
                        {m.content
                          .replace(/^\[Tool result[^\]]*\]\s*/, "")
                          .replace(
                            /\s*(?:Ab chat me seedha jawab do|Now answer directly in chat):[\s\S]*$/,
                            "",
                          )}
                      </p>
                    );
                  }
                  return m.role === "user" ? (
                    <div key={i} className="msg-wrap">
                      {editingId !== null &&
                      editingId === m.id &&
                      m.id !== undefined ? (
                        <div className="msg-edit">
                          <textarea
                            value={editDraft}
                            onChange={(e) => setEditDraft(e.target.value)}
                            rows={3}
                            aria-label="Edit your message"
                          />
                          <div className="msg-actions">
                            <button
                              type="button"
                              className="btn btn-sm primary"
                              onClick={() => void saveEdit(i)}
                              disabled={!editDraft.trim() || !!running}
                            >
                              Save & re-run
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => setEditingId(null)}
                            >
                              Cancel
                            </button>
                          </div>
                        </div>
                      ) : (
                        <>
                          {m.bot_name && (
                            <p className="bot-tag" data-testid="bot-tag">
                              <span aria-hidden="true">{botInitial(m.bot_name)}</span>{" "}
                              {m.bot_name}
                            </p>
                          )}
                          <div className="msg-user">{m.content}</div>
                          <div className="msg-actions">
                            <button
                              type="button"
                              className="btn btn-sm msg-action-btn"
                              aria-label={
                                copiedKey === `copy-user-${i}`
                                  ? "Copied"
                                  : "Copy"
                              }
                              title={
                                copiedKey === `copy-user-${i}`
                                  ? "Copied"
                                  : "Copy"
                              }
                              onClick={() =>
                                void copyMessage(`copy-user-${i}`, m.content)
                              }
                            >
                              {copiedKey === `copy-user-${i}` ? (
                                <svg
                                  className="copy-done-tick"
                                  viewBox="0 0 24 24"
                                  aria-hidden="true"
                                >
                                  <path d="M20 6 9 17l-5-5" />
                                </svg>
                              ) : (
                                <svg viewBox="0 0 24 24" aria-hidden="true">
                                  <rect
                                    x="9"
                                    y="9"
                                    width="13"
                                    height="13"
                                    rx="2"
                                  />
                                  <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                                </svg>
                              )}
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm msg-action-btn"
                              aria-label="Edit"
                              disabled={m.id === undefined || !!running}
                              title={
                                m.id === undefined
                                  ? "Saving — try again in a moment"
                                  : "Edit this message and re-run the turn"
                              }
                              onClick={() => {
                                setEditingId(m.id ?? null);
                                setEditDraft(m.content);
                              }}
                            >
                              <svg viewBox="0 0 24 24" aria-hidden="true">
                                <path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" />
                              </svg>
                            </button>
                            {m.id != null && (
                              <button
                                type="button"
                                className="btn btn-sm msg-action-btn"
                                aria-label="Branch from here"
                                onClick={() => handleBranch(m.id as number)}
                                disabled={branchBusy}
                                title="Continue this chat separately from this message"
                              >
                                <svg viewBox="0 0 24 24" aria-hidden="true">
                                  <line x1="6" y1="3" x2="6" y2="15" />
                                  <circle cx="18" cy="6" r="3" />
                                  <circle cx="6" cy="18" r="3" />
                                  <path d="M18 9a9 9 0 0 1-9 9" />
                                </svg>
                              </button>
                            )}
                          </div>
                        </>
                      )}
                    </div>
                  ) : (
                    <Fragment key={i}>
                    {m.bot_name && (
                      <p className="bot-tag" data-testid="bot-tag">
                        <span aria-hidden="true">{botInitial(m.bot_name)}</span>{" "}
                        {m.bot_name}
                      </p>
                    )}
                    <div
                      className={`answer${
                        sourcesFromActions(m.actions).length === 0 &&
                        (m.citations?.length ?? 0) === 0
                          ? " uncited"
                          : ""
                      }`}
                    >
                      {sourcesFromActions(m.actions).length === 0 &&
                      (m.citations?.length ?? 0) === 0 ? (
                        /* P2: no source read in this run — say so
                           plainly; a guess must not look sourced. */
                        <span className="flag uncited-flag">No sources</span>
                      ) : (
                        <span className="flag cited">
                          {(m.citations?.length ?? 0) > 0
                            ? `Sourced — ${new Set(m.citations!.map((c) => c.doc_id)).size} document${
                                new Set(m.citations!.map((c) => c.doc_id))
                                  .size === 1
                                  ? ""
                                  : "s"
                              }`
                            : "Sourced"}
                          {m.skill ? ` · ${m.skill}` : ""}
                        </span>
                      )}
                      <StructuredAnswer
                        message={m}
                        onOpenDocument={(id) => {
                          setOpenDocId(id);
                          setSection("documents");
                        }}
                      />
                      <NeedsSetupButtons
                        items={m.needs_setup}
                        onOpen={(s) => setSection(s as SectionId)}
                      />
                      {(m.credential_requests ?? []).map((r, i) => (
                        <CredentialCard
                          key={r.card_id ?? `new-${i}`}
                          service={r.service}
                          kind={r.kind}
                          reason={r.reason}
                          saved={r.saved}
                          cancelled={r.cancelled}
                          skipped={r.skipped}
                          onCancel={
                            conversationId
                              ? async () => {
                                  const res = await api.credentials.cancel(
                                    conversationId,
                                    r.service,
                                    r.card_id,
                                  );
                                  if (!res.ok) return null;
                                  const note = res.message;
                                  if (note) {
                                    setChat((c) => [
                                      ...c,
                                      {
                                        id: note.id ?? undefined,
                                        role: "assistant",
                                        content: note.content,
                                        received_at: new Date().toISOString(),
                                      },
                                    ]);
                                  }
                                  return {
                                    cancels: res.cancels ?? 1,
                                    skipped: res.skipped === true,
                                  };
                                }
                              : undefined
                          }
                          onSaved={() => {
                            if (conversationId && r.card_id) {
                              void api.conversations
                                .cardState(conversationId, r.card_id, { saved: true })
                                .catch(() => undefined);
                            }
                          }}
                        />
                      ))}
                      {/* Dec 13 2026: browser tasks stay in THIS
                          chat window — one inline card with
                          start/stop/take-control/watch/screenshot/
                          status/progress/result/approval. No
                          navigation to the Browser Agent page, no
                          second Start press there. */}
                      {(m.cards ?? [])
                        .filter((c) =>
                          ["memory", "documents", "inbox", "notes", "vault", "triggers", "plugins", "media", "proactive"].includes(
                            c.kind,
                          ),
                        )
                        .map((c) => {
                          const save = conversationId
                            ? (patch: { q: string }) => {
                                void api.conversations
                                  .cardState(conversationId, c.id, patch)
                                  .catch(() => undefined);
                              }
                            : undefined;
                          return c.kind === "memory" ? (
                            <MemoryCard key={c.id} />
                          ) : c.kind === "documents" ? (
                            <DocumentsCard
                              key={c.id}
                              initialQuery={
                                typeof c.state?.q === "string" ? c.state.q : ""
                              }
                              onStateChange={save}
                            />
                          ) : c.kind === "notes" ? (
                            <NotesCard
                              key={c.id}
                              initialQuery={
                                typeof c.state?.q === "string" ? c.state.q : ""
                              }
                              onStateChange={save}
                            />
                          ) : c.kind === "vault" ? (
                            <SecretsCard
                              key={c.id}
                              onAddToken={() => void openCard("credential")}
                            />
                          ) : c.kind === "triggers" ? (
                            <TriggersCard key={c.id} />
                          ) : c.kind === "proactive" ? (
                            <ProactiveCard
                              key={c.id}
                              state={{
                                kind: typeof c.state?.kind === "string" ? c.state.kind : undefined,
                                title: typeof c.state?.title === "string" ? c.state.title : undefined,
                                body: typeof c.state?.body === "string" ? c.state.body : undefined,
                              }}
                            />
                          ) : c.kind === "plugins" ? (
                            <PluginsCard key={c.id} />
                          ) : c.kind === "media" ? (
                            <MediaCard
                              key={c.id}
                              conversationId={conversationId}
                              initialQuery={
                                typeof c.state?.q === "string" ? c.state.q : ""
                              }
                              onStateChange={save}
                              onUsed={(content) =>
                                setChat((prev) => [...prev, { role: "user", content }])
                              }
                            />
                          ) : (
                            <InboxCard key={c.id} />
                          );
                        })}
                      {(m.browser_agent_offer || m.browser_agent_run_id) && (
                        <BrowserChatCard
                          task={
                            m.browser_agent_offer?.task ??
                            m.browser_agent_task ??
                            null
                          }
                          initialRunId={m.browser_agent_run_id ?? null}
                          approvals={approvals}
                          onApprove={handleApprove}
                          onReject={handleReject}
                          onUndo={handleUndo}
                          helloRequired={helloStatus?.hello_approvals ?? false}
                          onSaveSecret={handleSaveSecret}
                          onRunActiveChange={handleInlineBrowserRun}
                          initialStale={m.browser_card_stale ?? false}
                          onStateChange={
                            conversationId && m.browser_card_id
                              ? (patch) => {
                                  void api.conversations
                                    .cardState(conversationId, m.browser_card_id as number, patch)
                                    .catch(() => undefined);
                                }
                              : undefined
                          }
                        />
                      )}
                      {/* Plain reply (Dec 15): no ran/timing/steps
                          blocks in chat — that data stays in the
                          audit log and diagnostics. */}
                      {/* Part E spec 8/20: the failure card — what
                          happened, what is safe, Retry. */}
                      {m.failure && (
                        <FailureCard
                          failure={m.failure}
                          ollamaUrl={
                            health?.ollama_url ?? "http://localhost:11434"
                          }
                          models={installedModels}
                          currentModel={health?.model ?? ""}
                          onRetry={retryTurn}
                          onRetryWithModel={retryWithModel}
                          onEditPrompt={editPrompt}
                        />
                      )}
                      {m.citations && m.citations.length > 0 && (
                        <div className="sources">
                          <div className="sources-title">
                            Sources — click a passage to open it
                          </div>
                          {m.citations.map((c) => (
                            <div key={c.passage_id} className="src-card">
                              {/* P2 claim-level: the claim first, its
                                  source card directly under it. */}
                              {c.claim ? (
                                <p className="src-claim">{c.claim}</p>
                              ) : null}
                              <div className="src-head">
                                <b>{c.title}</b>
                                <span className="src-id">{c.passage_id}</span>
                              </div>
                              {c.excerpt ? (
                                <pre className="src-excerpt">{c.excerpt}</pre>
                              ) : null}
                              {openExcerpts[c.passage_id] ? (
                                <>
                                  <pre className="src-excerpt">
                                    {openExcerpts[c.passage_id]}
                                  </pre>
                                  <button
                                    className="src-btn"
                                    onClick={() => hideExcerpt(c.passage_id)}
                                  >
                                    Hide excerpt
                                  </button>
                                </>
                              ) : excerptMissing[c.passage_id] ? (
                                <p className="src-gone">
                                  Passage no longer available.
                                </p>
                              ) : c.excerpt ? null : (
                                <button
                                  className="src-btn"
                                  onClick={() => openExcerpt(c.passage_id)}
                                >
                                  Show excerpt
                                </button>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                      {m.missing_evidence && (
                        <p className="missing-note">
                          Not found in the selected documents — no sources cited.
                        </p>
                      )}
                      {m.citations_invalid && m.citations_invalid.length > 0 && (
                        <p className="invalid-note">
                          {m.citations_invalid.length} reference(s) could not be
                          verified and were not attached.
                        </p>
                      )}
                      <div className="msg-actions">
                        <button
                          type="button"
                          className="btn btn-sm msg-action-btn"
                          aria-label={
                            copiedKey === `copy-assistant-${i}`
                              ? "Copied"
                              : "Copy"
                          }
                          title={
                            copiedKey === `copy-assistant-${i}`
                              ? "Copied"
                              : "Copy"
                          }
                          onClick={() =>
                            void copyMessage(
                              `copy-assistant-${i}`,
                              messageExportText(m),
                            )
                          }
                        >
                          {copiedKey === `copy-assistant-${i}` ? (
                            <svg
                              className="copy-done-tick"
                              viewBox="0 0 24 24"
                              aria-hidden="true"
                            >
                              <path d="M20 6 9 17l-5-5" />
                            </svg>
                          ) : (
                            <svg viewBox="0 0 24 24" aria-hidden="true">
                              <rect
                                x="9"
                                y="9"
                                width="13"
                                height="13"
                                rx="2"
                              />
                              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                            </svg>
                          )}
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm msg-action-btn"
                          aria-label="Read aloud"
                          disabled={speakingKey === `speak-${i}`}
                          title={
                            bots.find((b) => b.id === activeBotId)?.voice
                              ? `Read aloud in ${bots.find((b) => b.id === activeBotId)?.name}'s voice (${bots.find((b) => b.id === activeBotId)?.voice})`
                              : "Read aloud in this bot's voice (local Piper)"
                          }
                          onClick={() =>
                            void readAloud(
                              `speak-${i}`,
                              messageExportText(m),
                            )
                          }
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M11 5 6 9H3v6h3l5 4z" />
                            <path d="M15.5 8.5a5 5 0 0 1 0 7" />
                            <path d="M18.5 5.5a9 9 0 0 1 0 13" />
                          </svg>
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm msg-action-btn"
                          aria-label="Regenerate"
                          disabled={
                            prevUser === -1 ||
                            chat[prevUser]?.id === undefined ||
                            !!running
                          }
                          title="Regenerate — run this turn again with the same history"
                          onClick={() => void regenerateFrom(prevUser)}
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M23 4v6h-6" />
                            <path d="M1 20v-6h6" />
                            <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
                          </svg>
                        </button>
                        {/* Reply toggle (Teji, 2026-12-17 23:07):
                            the branch toggle at the end of the
                            output is gone, Reply in its place — on
                            click a one-line quote box above the
                            input, on send the quote reference goes
                            to the backend/agent context. */}
                        <button
                          type="button"
                          className="btn btn-sm msg-action-btn"
                          aria-label="Reply"
                          title="Reply to this response"
                          onClick={() => {
                            const text = messageExportText(m);
                            setReplyQuote({
                              messageId: m.id ?? null,
                              preview: replyPreview(text),
                              snippet: text.slice(0, 800),
                            });
                            composerRef.current?.focus();
                          }}
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <polyline points="9 17 4 12 9 7" />
                            <path d="M20 18v-2a4 4 0 0 0-4-4H4" />
                          </svg>
                        </button>
                      </div>
                    </div>
                    {inThreadForRun(m.run_id).map((a) => (
                      <div key={a.id} className="in-thread-approval">
                        <ApprovalCard
                          approval={a}
                          onApprove={(credentialAuthorized, dontAskAgain) =>
                            handleApprove(a.id, credentialAuthorized, dontAskAgain)
                          }
                          onReject={(reason) => handleReject(a.id, reason)}
                          onUndo={() => handleUndo(a.id)}
                          onEscape={() => composerRef.current?.focus()}
                        />
                      </div>
                    ))}
                    </Fragment>
                  );
                })}
                {running && (
                  <>
                  {/* Live reply text + trace stay in the thread;
                      the Generating status bar itself lives in the
                      dock stuck to the bottom card below, outside
                      this scrolling thread (Teji, 2026-12-16). */}
                  <div className="running">
                    <div className="step">
                      {/* Lane A (1.1): the live streamed text — the
                          SSE stream first (fastest), the polled
                          partial_reply as fallback. The cursor marks
                          text that is still arriving. Part E G46: the
                          stream is a live region, so screen readers
                          hear the reply as it arrives. */}
                      {/* Live text uses the same Markdown render as
                          the final message — streaming and final
                          look the same, no change. The teddy is now
                          in the dock above Generating
                          (Teji 2026-12-17 22:44). */}
                      <div
                        style={{ marginTop: 8 }}
                        aria-live="polite"
                        aria-atomic="false"
                        aria-label="Dot is replying"
                      >
                        {(liveText || running.partial_reply) && (
                          <>
                            <Markdown
                              text={liveText || running.partial_reply}
                            />
                            <span
                              className="live-cursor"
                              aria-hidden="true"
                            >
                              ▍
                            </span>
                          </>
                        )}
                      </div>
                      {/* Part E spec 18: the live tool-call trace —
                          one quiet line per call as it happens. The
                          polled run.tool_trace backs up the SSE. */}
                      {(liveTrace.length > 0 ||
                        (running.tool_trace?.length ?? 0) > 0) && (
                        <div
                          className="trace-live"
                          aria-label="Steps Dot is taking"
                        >
                          {(liveTrace.length > 0
                            ? liveTrace
                            : running.tool_trace ?? []
                          ).map((t, j) => (
                            <p key={j} className={`trace-line ${t.status}`}>
                              {t.status === "done"
                                ? "✓ "
                                : t.status === "failed"
                                  ? "✗ "
                                  : "… "}
                              {t.label}
                              {t.status === "failed" && t.error
                                ? ` — ${t.error}`
                                : ""}
                            </p>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                  {inThreadForRun(running.run_id).map((a) => (
                    <div key={a.id} className="in-thread-approval">
                      <ApprovalCard
                        approval={a}
                        onApprove={(credentialAuthorized, dontAskAgain) =>
                          handleApprove(a.id, credentialAuthorized, dontAskAgain)
                        }
                        onReject={(reason) => handleReject(a.id, reason)}
                        onUndo={() => handleUndo(a.id)}
                        onEscape={() => composerRef.current?.focus()}
                      />
                    </div>
                  ))}
                  </>
                )}
                {fallbackInThread.map((a) => (
                  <div key={a.id} className="in-thread-approval">
                    <ApprovalCard
                      approval={a}
                      onApprove={(credentialAuthorized, dontAskAgain) =>
                        handleApprove(a.id, credentialAuthorized, dontAskAgain)
                      }
                      onReject={(reason) => handleReject(a.id, reason)}
                      onUndo={() => handleUndo(a.id)}
                      onEscape={() => composerRef.current?.focus()}
                    />
                  </div>
                ))}
              </div>
            </div>
            {(running || celebrating) && (
              <div className="running-dock" data-testid="generating-dock">
                <div className="running running-dock-inner">
                  <div className="step">
                    {/* Teji 2026-12-18 01:10 (preview approved):
                        the real healthy bear walks slowly with a
                        real gait from left to right — no
                        line/dots/labels, no fake %, the real stage
                        floor + creep. On Done the bear stopped at
                        the end + a shower of flowers. Stop emoji
                        and Generating text as they were. */}
                    {/* Teji 01:28: teddy + stop back at the old
                        position (#319) — the line above Generating,
                        stop emoji small to the bear's right, both
                        bottoms on one line. Bear starts small,
                        grows ~3x as it walks slowly (01:14/01:15),
                        gait even slower (01:28). */}
                    <div className="generating-top">
                      <TeddyWalk
                        stage={celebrating ? "done" : running?.stage ?? "generating"}
                        done={celebrating}
                      />
                      {!celebrating && (
                        <button
                          type="button"
                          className="stop"
                          onClick={stop}
                          aria-label="Stop"
                          title="Stop"
                        >
                          <span aria-hidden="true">🛑</span>
                        </button>
                      )}
                    </div>
                    <div className="generating-head">
                      <b>
                        {celebrating
                          ? "Done"
                          : running?.stage_label || running?.stage}
                      </b>
                    </div>
                    <small>
                      {celebrating
                        ? "Done 🎉"
                        : running?.status === "queued"
                          ? "Queued"
                          : "Working — the first answer can take a minute."}
                    </small>
                  </div>
                </div>
              </div>
            )}
            <div className="composer-wrap">
              <InstallPrompt />
              <div className="composer">
                {pendingFile && (
                  <span className="chip">
                    {pendingFile} — added to Documents
                    <button
                      type="button"
                      onClick={() => setPendingFile("")}
                      aria-label="Dismiss uploaded file"
                    >
                      ✕
                    </button>
                  </span>
                )}
                {replyQuote && (
                  <div className="reply-quote" data-testid="reply-quote">
                    <span className="reply-quote-text">
                      <b>Replying to:</b> {replyQuote.preview}
                    </span>
                    <button
                      type="button"
                      onClick={() => setReplyQuote(null)}
                      aria-label="Cancel reply"
                      title="Cancel reply"
                    >
                      ✕
                    </button>
                  </div>
                )}
                {attachments.map((a, i) => (
                  <span key={`${a.name}-${i}`} className="chip attach-chip">
                    {a.kind === "image" && a.thumbUrl ? (
                      <img
                        className="attach-thumb"
                        src={a.thumbUrl}
                        alt={`Preview of ${a.name}`}
                      />
                    ) : null}
                    <span className="attach-meta">
                      <span className="attach-name">{a.name}</span>
                      <span className="attach-size">
                        {formatBytes(a.size)}
                        {a.width && a.height
                          ? ` · ${a.width}×${a.height}`
                          : ""}
                      </span>
                    </span>
                    {a.kind === "text" && /\.(txt|md)$/i.test(a.name) ? (
                      <select
                        className="attach-dest"
                        value={a.destination}
                        onChange={(e) =>
                          setAttachmentDestination(
                            i,
                            e.target.value as "message" | "documents",
                          )
                        }
                        aria-label={`Where to send ${a.name}`}
                      >
                        <option value="message">Just this message</option>
                        <option value="documents">Add to Documents</option>
                      </select>
                    ) : (
                      <span className="attach-dest-label">
                        Just this message
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={() => removeAttachment(i)}
                      aria-label={`Remove attached file ${a.name}`}
                    >
                      ✕
                    </button>
                  </span>
                ))}
                {ollamaDown && (
                  <p className="error" role="alert">
                    Ollama is not reachable — chat is off. Start
                    Ollama, then try again.
                  </p>
                )}
                {chat.length === 0 && !running && !ollamaDown && (
                  <p className="note" data-testid="palette-hint">
                    Type / or Ctrl+K for commands
                  </p>
                )}
                {chat.length === 0 && !running && !ollamaDown && (
                  <div className="chat-suggestions">
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("Check unpaid invoices")}
                    >
                      Check unpaid invoices
                    </button>
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("Summarise my documents")}
                    >
                      Summarise my documents
                    </button>
                    <button
                      type="button"
                      className="chat-chip"
                      onClick={() => send("What can you do?")}
                    >
                      What can you do?
                    </button>
                  </div>
                )}
                {readOnly && (
                  <p className="note" role="status">
                    Old chat — read-only. New messages go in the main
                    chat.{" "}
                    <button
                      type="button"
                      className="btn btn-sm"
                      data-testid="read-only-back"
                      onClick={() => {
                        newChat();
                        window.setTimeout(
                          () => composerRef.current?.focus(),
                          0,
                        );
                      }}
                    >
                      Back to the main chat
                    </button>
                  </p>
                )}
                <div className="input-row">
                  <span className="plus-wrap">
                    <button
                      type="button"
                      className={`plus${temporary ? " on" : ""}`}
                      onClick={() => setPlusOpen((v) => !v)}
                      aria-expanded={plusOpen}
                      aria-haspopup="menu"
                      title={
                        temporary
                          ? "More actions — Temporary chat is on (not saved)"
                          : "More actions: attach, prompts, past chats, export"
                      }
                      aria-label="More actions"
                    >
                      +
                    </button>
                    {plusOpen && (
                      <span className="plus-menu" role="menu">
                        <button
                          type="button"
                          className="plus-menu-item"
                          onClick={() => {
                            setPlusOpen(false);
                            fileRef.current?.click();
                          }}
                          title="Attach a file or image (.txt/.md/.csv/.json/.log, .png/.jpg/.gif/.webp)"
                        >
                          Attach a file or image
                        </button>
                        <button
                          type="button"
                          className="plus-menu-item"
                          onClick={() => {
                            setPlusOpen(false);
                            setCameraOpen(true);
                          }}
                          title="Open camera — live feed popup, the browser will ask for permission"
                        >
                          📷 Open camera
                        </button>
                        <PromptLibrary
                          input={input}
                          onInsert={(text) => {
                            setInput(text);
                            setPlusOpen(false);
                          }}
                        />
                        <button
                          type="button"
                          className="plus-menu-item"
                          onClick={() => {
                            setHistOpen((v) => !v);
                            setPlusOpen(false);
                          }}
                          aria-expanded={histOpen}
                        >
                          {histOpen ? "Hide past chats" : "Past chats"}
                        </button>
                        <button
                          type="button"
                          className={`plus-menu-item temp-toggle${temporary ? " on" : ""}`}
                          onClick={() => setTemporary((v) => !v)}
                          aria-pressed={temporary}
                          title={
                            temporary
                              ? "Temporary chat is on — this chat is not saved"
                              : "Temporary chat — this chat is not saved"
                          }
                        >
                          {temporary ? "Temporary: on" : "Temporary"}
                        </button>
                        <ChatExportMenu
                          chat={chat}
                          title={
                            chat.find((m) => m.role === "user")?.content.slice(0, 40) ??
                            "ORA Dot chat"
                          }
                          disabled={chat.length === 0}
                        />
                        <button
                          type="button"
                          className="plus-menu-item copy-last"
                          onClick={() => void copyLastAnswer()}
                          disabled={!lastAssistant}
                          title="Copy the last answer to the clipboard"
                        >
                          {lastCopied ? "✓ Copied" : "Copy last answer"}
                        </button>
                        <button
                          type="button"
                          className="plus-menu-item chat-clear"
                          onClick={() => {
                            clearChat();
                            setPlusOpen(false);
                          }}
                          disabled={
                            chat.length === 0 ||
                            !!running ||
                            sending ||
                            liveVoiceActive
                          }
                          title="Clear this chat"
                        >
                          Clear
                        </button>
                        <span className="plus-menu-hint">
                          Drop or paste a file or image — preview it
                          above, then choose “Just this message” or “Add
                          to Documents”.
                        </span>
                      </span>
                    )}
                  </span>
                  <button
                    type="button"
                    className="plus"
                    onClick={() => setCameraOpen(true)}
                    aria-label="Open camera"
                    title="Open camera — live feed popup, the browser will ask for permission"
                    style={{ alignSelf: "flex-end", flex: "none" }}
                  >
                    📷
                  </button>
                  <input
                    ref={fileRef}
                    type="file"
                    accept=".txt,.md,.csv,.json,.log,.png,.jpg,.jpeg,.gif,.webp"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      if (e.target.files) {
                        void addAttachmentFiles(e.target.files);
                      }
                      e.target.value = "";
                    }}
                  />
                  {/* Teji, 2026-12-16: no bot selector beside the
                      input — the bot is picked from the sidebar
                      roster, and the textarea (flex: 1) takes the
                      freed width. */}
                  <textarea
                    ref={(el) => {
                      composerRef.current = el;
                      inputRef.current = el;
                    }}
                    value={input}
                    onFocus={() => setSidebarHidden(true)}
                    onChange={(e) => {
                      setSidebarHidden(true);
                      setInput(e.target.value);
                    }}
                    onKeyDown={(e) => {
                      // Chunk 6: "/" opens the palette only as the first
                      // character of an empty box, and is not typed.
                      if (
                        e.key === "/" &&
                        input === "" &&
                        !e.ctrlKey &&
                        !e.metaKey &&
                        !e.altKey
                      ) {
                        e.preventDefault();
                        setPaletteBySlash(true);
                        setPaletteOpen(true);
                        return;
                      }
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        send();
                      }
                    }}
                    onPaste={(e) => {
                      // Spec 23: pasting a file or image shows the
                      // same preview chip as dropping it. Plain
                      // text paste is untouched.
                      const files = e.clipboardData?.files;
                      if (files && files.length > 0) {
                        e.preventDefault();
                        void addAttachmentFiles(files);
                      }
                    }}
                    placeholder={
                      ollamaDown
                        ? "Ollama is not reachable — chat is off"
                        : readOnly
                          ? "Old chat — read-only"
                          : "Ask Dot anything…"
                    }
                    rows={1}
                    aria-label="Ask Dot"
                    disabled={ollamaDown || liveVoiceActive || readOnly}
                  />
                  {showSend ? (
                    <button
                      type="button"
                      className="send"
                      onClick={() => send()}
                      disabled={
                        sending ||
                        !!running ||
                        ollamaDown ||
                        liveVoiceActive
                      }
                    >
                      Send
                    </button>
                  ) : (
                    <span className="mic-slot" ref={setMicSlot} />
                  )}
                </div>
                {/* Lane A (3.7): context meter — real usage of this
                    conversation against the window, from the server.
                    Part E G25: exact counts (real Qwen tokenizer)
                    show as a plain number; estimates show ≈. Over 85%
                    the bar turns amber: older turns are being
                    summarised, so the chat never hits a hard
                    "memory full". */}
                {ctxUsage && conversationId && (
                  <div
                    className="ctx-meter"
                    title={
                      ctxUsage.truncated
                        ? `${ctxUsage.dropped_messages} older message(s) summarised to fit the window`
                        : "Everything in this chat fits the window"
                    }
                  >
                    <div className="ctx-bar" aria-hidden="true">
                      <span
                        className={ctxUsage.percent > 85 ? "warn" : ""}
                        style={{ width: `${Math.min(100, ctxUsage.percent)}%` }}
                      />
                    </div>
                    <span className="ctx-text">
                      {ctxUsage.exact ? "" : "≈ "}
                      {ctxUsage.used_tokens_est.toLocaleString()} /{" "}
                      {ctxUsage.limit_tokens.toLocaleString()} tokens
                      {ctxUsage.truncated &&
                        ` · ${ctxUsage.dropped_messages} older summarised`}
                    </span>
                  </div>
                )}
                <ComposerVoice
                  conversationId={conversationId}
                  onConversationId={(id: string) => {
                    setConversationId(id);
                    setReadOnly(false);
                  }}
                  onVoiceUser={(text) =>
                    setChat((c) => [...c, { role: "user", content: text }])
                  }
                  onVoiceReply={(text) =>
                    setChat((c) => [
                      ...c,
                      {
                        role: "assistant",
                        content: text,
                        received_at: new Date().toISOString(),
                      },
                    ])
                  }
                  onDictated={(text) =>
                    setInput((prev) =>
                      prev ? `${prev} ${text}` : text,
                    )
                  }
                  onTypeInstead={() => inputRef.current?.focus()}
                  onLiveActiveChange={setLiveVoiceActive}
                  jarvisSlot={jarvisSlot}
                  micSlot={micSlot}
                  micVisible={!showSend}
                  disabled={sending || !!running || ollamaDown}
                />
              </div>
            </div>
          </>
        ) : section === "settings" ? (
          <div className="section">
            <SettingsHub
              initialAnchor={settingsAnchor}
              navKey={settingsNavKey}
              render={(item) => {
                if (item.what.kind === "settings-pages")
                  return (
                    <SettingsPane
                      theme={theme}
                      onToggleTheme={() =>
                        setTheme((t) => (t === "dark" ? "light" : "dark"))
                      }
                      health={health}
                      onOpenSection={handleSelect}
                      onProfileSaved={(ownerName) => {
                        setOwnerName(ownerName);
                        api.health().then(setHealth).catch(() => undefined);
                      }}
                    />
                  );
                if (item.what.kind === "goals") return <GoalsPane />;
                if (item.what.kind === "forged-skills")
                  return (
                    <>
                      <ForgedSkillApprovalCards />
                      <CapabilitySummaryCard />
                      <ForgedSkillsPane />
                    </>
                  );
                if (item.what.kind === "bots")
                  return (
                    <BotRoster
                      bots={bots}
                      activeBotId={activeBotId}
                      collapsed={false}
                      models={installedModels}
                      defaultModel={health?.model ?? "qwen3:8b"}
                      skills={skills}
                      onSelect={(id) => switchBot(id)}
                      onCreate={createBot}
                      onUpdate={updateBot}
                      onRemove={removeBot}
                      voices={piperVoices}
                      onPlaybookExport={exportPlaybook}
                      onPlaybookPreview={previewPlaybook}
                      onPlaybookApply={applyPlaybook}
                    />
                  );
                return paneFor(item.what.section);
              }}
            />
          </div>
        ) : (
          paneFor(section)
        )}

        {firstWaiting && section === "chat" && (
          <div className="approval-dock">
            <ApprovalCard
              approval={firstWaiting}
              onApprove={(credentialAuthorized, dontAskAgain) =>
                handleApprove(
                  firstWaiting.id,
                  credentialAuthorized,
                  dontAskAgain,
                  true,
                )
              }
              onReject={(reason) => handleReject(firstWaiting.id, reason)}
              onUndo={() => handleUndo(firstWaiting.id)}
              helloRequired={helloStatus?.hello_approvals ?? false}
              onEscape={() => composerRef.current?.focus()}
              browserAgentRunId={
                firstWaiting.run_id?.startsWith("browser-agent-")
                  ? Number(firstWaiting.run_id.replace("browser-agent-", "")) || null
                  : null
              }
              onSaveSecret={handleSaveSecret}
            />
          </div>
        )}
      </div>
      </ErrorBoundary>
      {activityOpen && (
        <Inspector
          audit={audit}
          approvalsPending={approvalsPending}
          onClose={() => setActivityOpen(false)}
        />
      )}
      {/* Dot v2 lane H — in-app toasts (item 7.8): the delivery that
          always works, on every OS. Mounted once, at the app root. */}
      <ToastCenter />
      {/* Forge progress (Teji 2026-12-16): compact top-middle
          popup while a gap is being filled, vanishes on finish. */}
      <ForgeProgressPopup />
      <FixBotCard
        onOpenApprovals={() => {
          setSection("approvals");
          loadApprovals();
        }}
      />
      {/* Corner online light (Teji 2026-12-17): real /api/health
          heartbeat, green/yellow/red, always in the corner. */}
      <OnlineLight />
      {/* Camera (Teji 2026-12-16): live feed only in the browser;
          Take photo turns the capture into an attachment preview. */}
      <CameraPopup
        open={cameraOpen}
        onClose={() => setCameraOpen(false)}
        onCapture={(file) => {
          setCameraOpen(false);
          void addAttachmentFiles([file]);
        }}
      />
      <CommandPalette
        open={paletteOpen}
        commands={paletteCommands}
        closeOnEmptyBackspace={paletteBySlash}
        onClose={() => {
          setPaletteOpen(false);
          // Give the keyboard back to the composer.
          if (paletteBySlash) {
            setPaletteBySlash(false);
            window.setTimeout(() => composerRef.current?.focus(), 0);
          }
        }}
        footerNote={
          desktop
            ? `Global hotkey ${desktop.hotkey} summons Dot from anywhere on your PC`
            : undefined
        }
      />
      {showOnboarding && (
        <Onboarding onDone={() => setShowOnboarding(false)} />
      )}
    </div>
  );
}
