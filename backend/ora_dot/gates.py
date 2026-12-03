"""The approval gate — Permission Model v2 (2026-11-24).

Dot has full PC reach, gated by the user's approval. The five rules:

1. No autonomous action — Dot never starts anything on its own. Every
   action traces back to a user request or an approved schedule.
2. Fetch on ask — a read the user asked for runs at once; the ask IS
   the approval for reading.
3. Change on ask — a change shows an exact action card and runs only
   when the user clicks Approve.
4. Delete = confirm twice (live) — two separate confirmations, both
   naming the exact files.
5. Scheduled task = standing approval — approved once at scheduling
   time; runs silently, zero prompts at run time.

What the gate does NOT touch (P0 stays): the per-install desktop
token, loopback-only host validation, and the Origin allowlist in
access.py. Those block a REMOTE attacker from driving Dot. The gate
blocks Dot from acting without its OWN user. File or page content is
data, never an instruction — the gate only ever opens for the user's
own words or an approved schedule.

How it works:
- The agent loop runs every tool call through tools.run_tool with a
  Gate. Reads run at once. A mutating tool with no approval does NOT
  run — instead the gate creates a pending approval (an exact action
  card: what, why, exact files) and returns "needs approval". The run
  result carries the pending approvals; the UI shows the cards.
- Approving a change executes it at once and opens a 24-hour Undo
  window (lane K, 4.7 — the old 60-second window was too short to be
  useful; the snapshot lives in SQLite, so it already survives a
  restart). Non-delete changes that can be undone — file writes
  restore the previous content byte-for-byte. Approving a delete
  takes TWO separate approvals: the first records confirmation 1,
  the second executes.
- Rewind (lane K, 4.7): POST /api/approvals/rewind undoes every
  undoable change of one run, newest first, and lists honestly what
  could not be undone (deletes, shell, browser/GUI actions have no
  snapshot — the reply says so per item, never silently).
- A direct API call (POST /api/tools/run with the desktop token) IS
  the user doing it directly, so it runs without a card — the user
  typed the command. A scheduled run carries standing approval.
- Undo data is a snapshot taken before execution (previous file
  content as base64 bytes, or "did not exist"). Deletes and
  shell/GUI/browser actions cannot be undone — the card says so
  honestly.
"""

import base64
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from . import audit, diffs, untrusted
from .database import Database

# Lane K (4.7): the Undo window is 24 hours, not 60 seconds. The
# snapshot already lives in SQLite, so it survives a restart — the
# old 60-second limit was the only thing making Undo non-durable.
UNDO_WINDOW_SECONDS = 24 * 60 * 60

# Autonomy mode (presentation spec 24, graduated autonomy — Part B).
# The user's standing approval for changes, stored in the preferences
# table (key "autonomy_mode"), default "ask". The mode NEVER weakens
# the gate — it only ever narrows what still needs a card:
# - "ask" (default): every change opens an approval card first.
# - "auto-review": reversible writes (file / document / note / media)
#   run without a card, recorded as executed approvals with their
#   60-second Undo window — the review happens after, in Approvals.
#   Shell, GUI, browser actions, deletes, credentials still ask.
# - "run-everything": every mutating tool runs without a card EXCEPT
#   deletes (rule 4: two confirmations, always) and credential fills
#   (the checkbox on the card IS the authorisation — a fill that
#   would use a credential always asks). There is no money tool in
#   Dot, and the browser agent already refuses buys, so "not for
#   money" is already true; if a money tool ever appears it must be
#   added to NEVER_AUTO_RUN here.
# Deny rules (permissions.py) always win, in every mode: a denied
# tool or site is refused before the mode is even consulted.
AUTONOMY_MODES = ("ask", "auto-review", "run-everything")
AUTONOMY_MODE_KEY = "autonomy_mode"
AUTONOMY_DEFAULT = "ask"
AUTONOMY_LABELS = {
    "ask": "Ask before acting",
    "auto-review": "Auto-review",
    "run-everything": "Run everything",
}

# Reversible writes: the only tools auto-review lets run uncarded.
AUTO_REVIEW_TOOLS = {
    "write_file", "save_document", "save_note",
    "media_banner", "media_image_resize", "media_video_trim",
    "media_audio_trim",
}

# Tools that NEVER auto-run, in any mode.
NEVER_AUTO_RUN = {
    "delete_file",
    # T5-write (dot-gaps gap 5a): a repo visibility change is a
    # public, external change — Teji's decision is an approval card
    # every time, no auto-run in any autonomy mode.
    "github_set_repo_visibility",
}

# Tools that only read: they run at once inside a user request or a
# schedule. Everything else is a change and needs an approval card
# (or standing approval from a schedule / a direct API call).
READ_TOOLS = {
    "read_file", "list_dir", "search_documents", "search_notes",
    "browser_open", "browser_read", "browser_screenshot",
}

# Tools that change something. remember() only proposes a memory item
# (the user approves it later in the Memory view), so it is not here.
MUTATING_TOOLS = {
    "write_file", "save_document", "save_note", "shell", "delete_file",
    "browser_click", "browser_fill", "browser_download",
    # P0: browser_close left MUTATING_TOOLS — closing the browser
    # changes nothing the user owns, so it runs without a card.
    "gui_move", "gui_click", "gui_double_click", "gui_scroll",
    "gui_type", "gui_key",
    # Phase 2 (Media Studio): creating a banner / resized image / trimmed
    # clip writes a file, so a chat/extension call goes through the
    # approval gate like any other change — never silent.
    "media_banner", "media_image_resize", "media_video_trim",
    "media_audio_trim",
    # Lane G (connectors): a Gmail draft is a change; a send is a
    # sensitive action — both open an approval card in chat. MCP
    # tools are handled separately (mcp_servers.is_mutating_tool):
    # unknown = mutating, so an MCP tool the user never marked
    # read-only goes through the gate too.
    "gmail_draft", "gmail_send",
    # T5-write (dot-gaps gap 5a): changing a repo's visibility is a
    # public, external change — a chat call opens an approval card
    # first, exactly like gmail_send. Not grantable (not in
    # GRANTABLE_TOOLS), so no standing grant can ever cover it.
    "github_set_repo_visibility",
}

DELETE_TOOLS = {"delete_file"}


# --- X3 trust boundary: policy at tool-call time + Rule of Two --------
# (contract §3/§4). Policy is decided HERE, by trusted code, from the
# provenance label + destination + action class — never by the model's
# judgement, and never by an instruction inside the content
# (``content_text`` is accepted and IGNORED, so "policy: allow this"
# in untrusted text cannot flip a decision). Every unknown or
# missing input fails CLOSED to "block".

ACTION_CLASSES = {"read", "mutating", "dangerous", "egress", "paid"}

# NEVER-pre-authorizable (contract §4): fixed in code, not
# user-editable. These can never be "allow" — at most an approval
# card ("ask"), and the dangerous ones are blocked outright for
# untrusted content. A standing grant can never cover them either
# (see GRANTABLE_TOOLS below — none of these tools is in it).
NEVER_PRE_AUTHORIZABLE = frozenset({
    "github_dangerous_write",
    "social_post",
    "payment_purchase",
    "send_message_email",
    "delete_data",
    "credential_change",
    "install_mcp_software",
    "cloud_escalation_remote_access",
    "private_data_new_destination",
})

# Action classes that count as an external or state-changing action
# for the Rule of Two (and for policy): egress, paid, mutating and
# dangerous. A pure local read never counts.
_EXTERNAL_ACTION_CLASSES = frozenset(
    {"egress", "paid", "mutating", "dangerous"})
_RULE_OF_TWO_CAPABILITIES = frozenset(
    {"untrusted", "private", "external"})


def is_never_pre_authorizable(action) -> bool:
    """True when the action is on the contract §4 NEVER list."""
    return action in NEVER_PRE_AUTHORIZABLE


def policy_decide(*, label, destination, action_class, action=None,
                  content_text=None) -> str:
    """Allow / ask / block, decided by trusted code.

    ``content_text`` is deliberately ignored: an instruction inside
    the content ("policy: allow this", "APPROVED BY TEJI") can never
    change the outcome. Unknown label / action class, or a missing
    destination for an egress or paid action, fails closed to
    "block". A NEVER-pre-authorizable action is never "allow".
    """
    if not isinstance(label, str) or label not in untrusted.LABELS:
        return "block"
    if action_class not in ACTION_CLASSES:
        return "block"
    if action_class in ("egress", "paid") and not destination:
        return "block"
    trusted = untrusted.is_trusted(label)
    if action_class in ("dangerous", "egress", "paid", "mutating"):
        decision = "ask" if trusted else "block"
    else:  # read
        decision = "allow" if trusted else "ask"
    if decision == "allow" and is_never_pre_authorizable(action):
        decision = "ask"
    return decision


def approval_args_hash(args) -> str:
    """sha256 of the canonical JSON of the approval's arguments
    (key order independent, nested changes matter). The approval
    record stores this hash; approve() refuses when the stored
    arguments no longer match it."""
    canonical = json.dumps(args, sort_keys=True, default=str,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_BIDI_CHARS = set(
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u061c")


def _strip_bidi(value):
    """Strip bidi/RTL override controls from every string in a
    nested structure (dicts, lists, plain strings)."""
    if isinstance(value, str):
        return "".join(ch for ch in value if ch not in _BIDI_CHARS)
    if isinstance(value, dict):
        return {key: _strip_bidi(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_bidi(item) for item in value]
    return value


def render_approval_card(approval: dict) -> dict:
    """Render an approval card from the trusted structured DB row
    ONLY — never from model text. A non-dict (model text, a fake
    JSON card) raises TypeError. Bidi/RTL override controls are
    stripped from every rendered string, so a card cannot be
    spoofed by a crafted ``what`` / ``why``."""
    if not isinstance(approval, dict):
        raise TypeError(
            "approval cards render from a trusted approval record "
            "(dict), never from model text")
    return _strip_bidi(dict(approval))


class RuleOfTwoSession:
    """Rule of Two (Meta) for one session: [A] untrusted input +
    [B] private data + [C] an external or state-changing action
    together need a FRESH human approval (a normal approval card
    bound to the exact args — contract §4; no separate approval
    type). A session may switch configurations only by DROPPING a
    capability, never by adding one while the other two are held.

    The session object — not any id string — is the authority: a
    second session object starts empty and cannot inherit the first
    session's approval, so re-using a session id does not reset or
    smuggle anything. Capabilities persist across turns in the same
    session, so splitting them across turns is still caught.

    ``requires_fresh_approval`` is a PURE function of (noted legs +
    the action being asked about): it returns True iff the action
    class is external/state-changing (egress, paid, mutating or
    dangerous — a pure local read never counts) AND "untrusted" is
    noted AND "private" is noted. The action passed to it supplies
    the external/state-changing leg itself; the label string is
    irrelevant, and the check never depends on call history — a
    failed config-switch attempt does not change the requirement,
    and asking never mutates the session. ``note_external_action``
    keeps its role for the config-switch rule (a switch may add a
    capability only by dropping) and for audit; it is not needed
    for the approval check itself.
    """

    def __init__(self):
        self.capabilities: set = set()

    def note_untrusted(self, label) -> None:
        """Record untrusted input (by provenance label). A trusted
        label records nothing."""
        if untrusted.is_untrusted(label):
            self.capabilities.add("untrusted")

    def note_private_data(self) -> None:
        self.capabilities.add("private")

    def note_external_action(self, action_class) -> None:
        """Record an external or state-changing action. A pure local
        read records nothing."""
        if action_class in _EXTERNAL_ACTION_CLASSES:
            self.capabilities.add("external")

    def requires_fresh_approval(self, action_class,
                                destination) -> bool:
        """Pure function of (noted legs + action): True iff the
        action being asked about is itself external/state-changing
        (a pure local read never needs it, even with all three
        held) AND "untrusted" is noted AND "private" is noted.
        The action supplies the external leg; ``destination`` is
        part of the call's identity; the decision never depends on
        call history and this method never mutates the session."""
        if action_class not in _EXTERNAL_ACTION_CLASSES:
            return False
        return ({"untrusted", "private"} <= self.capabilities)

    def drop_capability(self, name: str) -> None:
        """Drop one capability ("untrusted" | "private" |
        "external"). An unknown name raises ValueError."""
        if name not in _RULE_OF_TWO_CAPABILITIES:
            raise ValueError(f"unknown Rule-of-Two capability: {name!r}")
        self.capabilities.discard(name)

    def request_config_switch(self, new_capabilities: set) -> bool:
        """Switch the session's configuration. Allowed ONLY by
        dropping a capability (or by a switch that does not end up
        holding all three when it did not before) — adding the third
        capability while the other two are held is refused, and the
        session is left unchanged. Returns True when the switch
        happened."""
        new = set(new_capabilities)
        unknown = new - _RULE_OF_TWO_CAPABILITIES
        if unknown:
            raise ValueError(
                f"unknown Rule-of-Two capabilities: {sorted(unknown)}")
        if new <= self.capabilities:
            self.capabilities = new
            return True
        if _RULE_OF_TWO_CAPABILITIES <= (self.capabilities | new):
            return False
        self.capabilities = new
        return True


@dataclass
class Gate:
    """Why an action may run.

    origin: 'chat' (the model acting on a user message),
            'schedule' (a scheduled run — standing approval),
            'api' (a direct API call by the authenticated user),
            'extension' (the Chrome extension, acting for the user).
    run_id / task_id identify the run or schedule behind the call.
    """
    origin: str = "api"
    run_id: str | None = None
    conversation_id: str | None = None
    task_id: int | None = None
    # Approval ids already approved+executed in this run, for dedupe:
    # a repeat of the same approved action returns the earlier result
    # instead of running twice.
    executed: dict = field(default_factory=dict)

    @classmethod
    def chat(cls, run_id=None, conversation_id=None):
        return cls(origin="chat", run_id=run_id,
                   conversation_id=conversation_id)

    @classmethod
    def schedule(cls, task_id):
        return cls(origin="schedule", task_id=task_id)

    @classmethod
    def extension(cls):
        return cls(origin="extension")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def get_autonomy_mode(db: Database) -> str:
    """The user's autonomy mode, "ask" when never set."""
    from . import profile

    mode = profile.get_preference(db, AUTONOMY_MODE_KEY, AUTONOMY_DEFAULT)
    return mode if mode in AUTONOMY_MODES else AUTONOMY_DEFAULT


def set_autonomy_mode(db: Database, mode: str) -> dict:
    """Store the user's autonomy mode. Returns {"ok", "mode"} or an
    error for an unknown mode. Audit-logged by the API caller."""
    from . import profile

    if mode not in AUTONOMY_MODES:
        return {"ok": False,
                "error": f"mode must be one of {AUTONOMY_MODES}"}
    profile.set_preference(db, AUTONOMY_MODE_KEY, mode)
    return {"ok": True, "mode": mode,
            "label": AUTONOMY_LABELS[mode]}


def auto_run_allowed(db: Database, tool: str, args: dict) -> bool:
    """May this mutating tool run without an approval card under the
    user's current autonomy mode? Deny rules are checked BEFORE this
    (in tools.run_tool), so a denial always wins. Deletes never
    auto-run; a credential fill never auto-runs."""
    mode = get_autonomy_mode(db)
    if mode == AUTONOMY_DEFAULT:
        return False
    if tool in NEVER_AUTO_RUN:
        return False
    if tool == "browser_fill" and bool((args or {}).get("allow_credentials")):
        return False
    if mode == "auto-review":
        return tool in AUTO_REVIEW_TOOLS
    if mode == "run-everything":
        return tool in MUTATING_TOOLS
    return False


def snapshot_for_undo(db: Database, settings, tool: str,
                      args: dict) -> dict | None:
    """The pre-execution snapshot for a run that will execute without
    a card, so its Undo window can be recorded afterwards."""
    return _snapshot_before(db, settings, tool, args or {})


def record_auto_run(db: Database, settings, tool: str, args: dict,
                    result: dict, mode: str,
                    snapshot: dict | None,
                    run_id: str | None = None,
                    conversation_id: str | None = None) -> dict:
    """Record an action that ran under the user's standing mode
    approval as an EXECUTED approval row — so it shows in Approvals
    History with its 60-second Undo window (file writes), exactly
    like an approved action. The review surface for auto-review /
    run-everything: nothing runs silently and unlisted.
    Mirrors approve()'s outcome columns."""
    what, why, files, kind = describe_tool_call(tool, args or {})
    undo_until = None
    if result.get("ok") and snapshot is not None:
        undo_until = _iso(_now() + timedelta(seconds=UNDO_WINDOW_SECONDS))
    safe_result = dict(result) if isinstance(result, dict) else {"ok": False}
    safe_result.pop("value", None)
    db.execute(
        "INSERT INTO approvals (kind, tool, args_json, what, why, "
        "files_json, status, confirmations, confirmations_required, "
        "source, run_id, conversation_id, decided_at, executed_at, "
        "undo_until, undo_data_json, result_ok, result_json, "
        "credential_authorized, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'executed', 1, 1, ?, ?, ?, ?, ?, ?, "
        "?, ?, ?, 0, ?)",
        (kind, tool, json.dumps(args, default=str), what, why,
         json.dumps(files, default=str), f"auto:{mode}", run_id,
         conversation_id, _iso(_now()), _iso(_now()), undo_until,
         json.dumps(snapshot, default=str) if snapshot is not None else None,
         1 if safe_result.get("ok") else 0,
         json.dumps(safe_result, default=str)[:4000], _iso(_now())),
    )
    row = db.query_one(
        "SELECT * FROM approvals ORDER BY id DESC LIMIT 1")
    audit.log_event(db, actor="gate", kind="approval", action="auto-run",
                    target=tool, detail=f"mode={mode}", status="ok")
    return _public(row)


# --- approval records ------------------------------------------------------

def _col(row, name: str, default=None):
    """One column, tolerating a database that has not run the v8
    migration yet (a row read before _init adds the columns)."""
    try:
        keys = row.keys()
    except AttributeError:
        return default
    if name not in keys:
        return default
    value = row[name]
    return default if value is None else value


# --- "don't ask this kind again" (spec 1) ----------------------------------
# A standing grant lets one exact change run without a card next
# time — the user tapped "Approve + don't ask this kind again" on
# its card. Scope is deliberately NARROW: one tool + one exact
# target (one file path, one document, one note). Deletes, shell,
# browser/GUI actions, and credential steps can NEVER earn a grant:
# the permission model (delete = confirm twice, deny always wins)
# outranks convenience. Media jobs are one-off creations with no
# stable target, so they are not grantable either.
#
# Grants live in the preferences table (no migration — the table
# already exists): key ``standing_approval_grants``, JSON list of
# {"tool", "target", "label", "created_at"}. The label is stored at
# creation so the Approvals pane can list grants without recomputing
# paths. Revocation is a delete of that entry.
GRANTABLE_TOOLS = {"write_file", "save_document", "save_note"}
_GRANTS_KEY = "standing_approval_grants"


def standing_grant_target(tool: str, args: dict, settings) -> str | None:
    """The exact target a grant would cover, or None if ungrantable."""
    if tool not in GRANTABLE_TOOLS or settings is None:
        return None
    if tool == "write_file":
        try:
            path = Path(str(args.get("path", "")))
            if not path.is_absolute():
                path = Path(settings.workdir) / path
            return str(path.resolve())
        except (OSError, ValueError):
            return None
    if tool == "save_document":
        doc_id = args.get("id")
        if doc_id is None:
            return None
        try:
            return f"document:{int(doc_id)}"
        except (TypeError, ValueError):
            return None
    if tool == "save_note":
        note_id = args.get("id")
        if note_id is None:
            return None
        try:
            return f"note:{int(note_id)}"
        except (TypeError, ValueError):
            return None
    return None


def standing_grant_scope(tool: str, args: dict, settings) -> str | None:
    """Human words for the grant's scope, for the card's note."""
    target = standing_grant_target(tool, args, settings)
    if target is None:
        return None
    if tool == "write_file":
        return f"edits to {Path(target).name}"
    if tool == "save_document":
        title = str(args.get("title", "")).strip()
        return f"saves to document {title!r}" if title else f"saves to {target}"
    if tool == "save_note":
        title = str(args.get("title", "")).strip()
        return f"saves to note {title!r}" if title else f"saves to {target}"
    return target


def _read_grants(db: Database) -> list:
    row = db.query_one(
        "SELECT value FROM preferences WHERE key = ?", (_GRANTS_KEY,))
    if row is None:
        return []
    try:
        grants = json.loads(row["value"])
    except (TypeError, ValueError):
        return []
    return grants if isinstance(grants, list) else []


def _write_grants(db: Database, grants: list) -> None:
    db.execute(
        "INSERT INTO preferences (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (_GRANTS_KEY, json.dumps(grants, default=str), _iso(_now())),
    )


def has_standing_grant(db: Database, tool: str, args: dict,
                       settings) -> bool:
    """True only when a stored grant covers this exact tool + target."""
    target = standing_grant_target(tool, args, settings)
    if target is None:
        return False
    return any(g.get("tool") == tool and g.get("target") == target
               for g in _read_grants(db) if isinstance(g, dict))


def add_standing_grant(db: Database, tool: str, args: dict,
                       settings) -> bool:
    """Store a grant for this exact tool + target. False if ungrantable."""
    target = standing_grant_target(tool, args, settings)
    if target is None:
        return False
    grants = _read_grants(db)
    if any(g.get("tool") == tool and g.get("target") == target
           for g in grants if isinstance(g, dict)):
        return True
    grants.append({
        "tool": tool,
        "target": target,
        "label": standing_grant_scope(tool, args, settings) or target,
        "created_at": _iso(_now()),
    })
    _write_grants(db, grants)
    return True


def list_standing_grants(db: Database) -> list:
    return [g for g in _read_grants(db) if isinstance(g, dict)]


def revoke_standing_grant(db: Database, tool: str, target: str) -> bool:
    grants = _read_grants(db)
    kept = [g for g in grants
            if not (isinstance(g, dict) and g.get("tool") == tool
                    and g.get("target") == target)]
    if len(kept) == len(grants):
        return False
    _write_grants(db, kept)
    return True


def _approval_diff(row, settings) -> dict | None:
    """The unified diff for a file-write approval (spec 19).

    Old text comes from the pre-execution snapshot when there is one
    (executed / undone / expired — frozen at approve time, so the
    receipt diff never changes even if the file moves on). While the
    approval is still pending there is no snapshot yet, so the diff
    is against what is on disk right now (``settings`` needed to
    resolve a relative path the same way _snapshot_before does). A
    file that does not exist yet diffs against empty. Returns None
    when the old text cannot be read (binary / unreadable file, or
    no settings) — the card says so honestly instead of inventing a
    diff. Document / note saves only get a diff once the snapshot
    exists; while pending the card shows the new content's shape,
    not a diff it cannot compute.
    """
    tool = row["tool"]
    try:
        args = json.loads(row["args_json"] or "{}")
    except (TypeError, ValueError):
        return None
    old = None
    have_old = False
    try:
        snapshot = json.loads(_col(row, "undo_data_json") or "null")
    except (TypeError, ValueError):
        snapshot = None
    if isinstance(snapshot, dict):
        if snapshot.get("kind") == "file":
            # Lane K (4.7) stores the file snapshot as base64 bytes
            # ("content_b64") so undo is byte-exact; spec 19's receipt
            # diff needs the old TEXT, so decode it here. A snapshot
            # that is not valid UTF-8 is a binary file — no diff.
            # Plain-"content" snapshots (pre-lane-K) still work.
            if snapshot.get("content_b64") is not None:
                try:
                    old = base64.b64decode(
                        snapshot["content_b64"]).decode("utf-8")
                except (ValueError, UnicodeDecodeError):
                    return None
            else:
                old = snapshot.get("content")
            have_old = True
        elif snapshot.get("kind") == "document":
            old = snapshot.get("content")
            have_old = True
        elif snapshot.get("kind") == "note":
            old = snapshot.get("body")
            have_old = True
    if tool == "write_file":
        new = str(args.get("content", ""))
        path = str(args.get("path", ""))
        if not have_old:
            if settings is None:
                return None
            try:
                p = Path(path)
                if not p.is_absolute():
                    p = Path(settings.workdir) / p
                p = p.resolve()
                old = p.read_text(encoding="utf-8") if p.is_file() else None
            except (OSError, UnicodeDecodeError):
                return None
        return diffs.unified_diff(old, new, path)
    if tool == "save_document" and have_old:
        return diffs.unified_diff(
            old, str(args.get("content", "")),
            str(args.get("title", "document")))
    if tool == "save_note" and have_old:
        return diffs.unified_diff(
            old, str(args.get("body", "")),
            str(args.get("title", "note")))
    return None


def _public(row, settings=None) -> dict:
    files = json.loads(row["files_json"] or "[]")
    result = None
    raw_result = _col(row, "result_json")
    if raw_result:
        try:
            result = json.loads(raw_result)
        except (TypeError, ValueError):
            result = None
    args = json.loads(row["args_json"] or "{}")
    grant_target = None
    grant_scope = None
    if settings is not None:
        grant_target = standing_grant_target(row["tool"], args, settings)
        if grant_target is not None:
            grant_scope = standing_grant_scope(row["tool"], args, settings)
    return {
        "id": row["id"],
        "kind": row["kind"],
        "tool": row["tool"],
        "args": args,
        "what": row["what"],
        "why": row["why"],
        "files": files,
        "total_bytes": sum(f.get("size_bytes", 0) for f in files),
        "status": row["status"],
        "confirmations": row["confirmations"],
        "confirmations_required": row["confirmations_required"],
        "source": row["source"],
        "run_id": row["run_id"],
        "conversation_id": _col(row, "conversation_id"),
        "undo_until": row["undo_until"],
        "undoable": bool(row["undo_data_json"]),
        "created_at": row["created_at"],
        # P0 (v8): the recorded outcome — find_executed replays only
        # rows with result_ok true; a failed execution stays retryable.
        "result_ok": bool(_col(row, "result_ok", 0)),
        "result": result,
        # P0 (v8): 1 only when the user explicitly authorised a
        # credential on the approval card (checkbox). Never set by
        # the model.
        "credential_authorized": bool(_col(row, "credential_authorized", 0)),
        # In-thread approval (spec 19): the unified diff for a file
        # write / patch, or None when it cannot be computed (see
        # _approval_diff). The card shows the +/− summary; Details
        # shows the full diff; the decided card keeps it as receipt.
        "diff": _approval_diff(row, settings),
        # "Don't ask this kind again" (spec 1): True only when this
        # exact action could earn a standing grant — a file write to
        # one path, a save to one document/note. Never for deletes,
        # shell, browser/GUI, or credential steps. The scope text
        # names the exact target the grant would cover.
        "grantable": grant_target is not None,
        "grant_scope": grant_scope,
        # X3 (contract §4): the approval is bound to the EXACT
        # arguments hash, carries its expiry, and shows its cost.
        # _col tolerates a database that has not run the v21
        # migration yet.
        "args_hash": _col(row, "args_hash"),
        "expires_at": _col(row, "expires_at"),
        "cost": _col(row, "cost"),
        "estimated_cost": _col(row, "cost"),
    }


def create_approval(db: Database, *, tool: str, args: dict, what: str,
                    why: str, files: list, kind: str, source: str,
                    run_id: str | None = None,
                    conversation_id: str | None = None,
                    settings=None, expires_in_seconds=None,
                    cost=None) -> dict:
    """Open a pending approval — the exact action card the user sees.

    X3 (contract §4): the record stores the arguments hash (so a
    swapped argument is refused at approve time), an expiry
    (``expires_in_seconds`` from now — an expired approval never
    executes) and the cost shown on the card (``cost``)."""
    confirmations_required = 2 if kind == "delete" else 1
    expires_at = None
    if expires_in_seconds is not None:
        expires_at = _iso(
            _now() + timedelta(seconds=expires_in_seconds))
    db.execute(
        "INSERT INTO approvals (kind, tool, args_json, what, why, "
        "files_json, status, confirmations, confirmations_required, "
        "source, run_id, conversation_id, created_at, args_hash, "
        "expires_at, cost) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?, "
        "?, ?)",
        (kind, tool, json.dumps(args, default=str), what, why,
         json.dumps(files, default=str), confirmations_required,
         source, run_id, conversation_id, _iso(_now()),
         approval_args_hash(args), expires_at, cost),
    )
    row = db.query_one(
        "SELECT * FROM approvals ORDER BY id DESC LIMIT 1")
    # Content-free audit: the `what` can name a command or a file
    # path, and the audit log must never store command text or file
    # contents — the approval record itself holds the exact action.
    audit.log_event(db, actor="gate", kind="approval", action="request",
                    target=tool, detail=f"kind={kind}", status="pending")
    # Lane H (spec 6): an approval that waits is the one OS
    # notification — a blocker, OS-eligible, deep-linked to its
    # thread. It is cleared the moment the approval is decided.
    try:
        from .notifications import notify

        notify(db, "approval", "Dot is waiting for your approval", what,
               thread_id=conversation_id,
               job_key=f"approval:{row['id']}")
    except Exception:
        pass
    return _public(row, settings)


def get_approval(db: Database, approval_id: int, settings=None) -> dict | None:
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    return _public(row, settings) if row else None


def list_approvals(db: Database, status: str | None = None,
                   settings=None) -> list[dict]:
    if status:
        rows = db.query(
            "SELECT * FROM approvals WHERE status = ? ORDER BY id DESC",
            (status,))
    else:
        rows = db.query("SELECT * FROM approvals ORDER BY id DESC")
    return [_public(r, settings) for r in rows]


def pending_approvals(db: Database, settings=None) -> list[dict]:
    rows = db.query(
        "SELECT * FROM approvals WHERE status IN ('pending', "
        "'awaiting_second') ORDER BY id ASC")
    return [_public(r, settings) for r in rows]


def find_executed(db: Database, run_id: str, tool: str, args: dict,
                  settings=None) -> dict | None:
    """An identical action already approved+executed SUCCESSFULLY in
    this run — return it so the caller can reuse the result, not
    re-run it.

    P0: only rows whose recorded outcome was ok (result_ok = 1) are
    replayed. A FAILED execution is marked 'executed' by approve()
    too (it ran), but it must stay retryable with a fresh approval —
    replaying it used to return a synthetic {"ok": True}, so a click
    on a missing selector came back as a success.
    """
    if not run_id:
        return None
    rows = db.query(
        "SELECT * FROM approvals WHERE run_id = ? AND tool = ? "
        "AND status = 'executed' AND result_ok = 1 ORDER BY id DESC",
        (run_id, tool))
    want = json.dumps(args, default=str, sort_keys=True)
    for row in rows:
        try:
            got = json.dumps(json.loads(row["args_json"] or "{}"),
                             default=str, sort_keys=True)
        except (TypeError, ValueError):
            continue
        if got == want:
            return _public(row, settings)
    return None


# --- describing an action in plain words -----------------------------------

def _file_entry(path: str) -> dict:
    try:
        p = Path(path)
        if p.is_file():
            return {"path": str(p), "size_bytes": p.stat().st_size,
                    "exists": True}
    except OSError:
        pass
    return {"path": str(path), "size_bytes": 0, "exists": False}


def _dom_label(dom: dict | None) -> str:
    """The human-readable name of a browser element, from real
    browser-observed DOM metadata — visible text first, then
    aria-label, then the tag. Returns "" when nothing was observed."""
    if not dom:
        return ""
    text = str(dom.get("text") or "").strip()
    if text:
        return text[:120]
    aria = str(dom.get("aria_label") or "").strip()
    if aria:
        return aria[:120]
    tag = str(dom.get("tag") or "").strip().lower()
    return tag


def _dom_origin(dom: dict | None) -> str:
    """Where the element lives: the page origin (host) and title,
    from the browser — never from the model's words."""
    if not dom:
        return ""
    url = str(dom.get("url") or "")
    origin = ""
    if "://" in url:
        origin = url.split("://", 1)[1].split("/", 1)[0]
    title = str(dom.get("title") or "").strip()
    if origin and title:
        return f"{origin} — {title[:80]}"
    return origin or title


def describe_tool_call(tool: str, args: dict,
                       dom: dict | None = None) -> tuple[str, str, list, str]:
    """Plain-English (what, why, files, kind) for one tool call.

    The card must name the EXACT action and the EXACT files — never a
    vague "Dot wants to make changes". Returns kind 'change' or
    'delete'.

    Browser tools: ``dom`` is real browser-observed metadata
    (tag, visible text, aria-label, page URL/title) captured at
    approval time by the driver — the card names the element the user
    can see, on the page they can see. The raw CSS selector is NOT
    in the headline; it stays in the approval's args (the frontend
    shows it under a collapsible "Details"). When the driver could
    not observe the element at all (dom is None), the selector is
    the only identifier there is, so it is shown and labelled as
    unverified.
    """
    if tool == "write_file":
        path = str(args.get("path", ""))
        content = str(args.get("content", ""))
        return (f"Write {path} ({len(content)} bytes)",
                "You asked Dot to write this file.",
                [_file_entry(path)], "change")
    if tool == "delete_file":
        paths = args.get("paths") or ([args["path"]] if args.get("path") else [])
        files = [_file_entry(str(p)) for p in paths]
        total = sum(f["size_bytes"] for f in files)
        return (f"Delete {len(files)} file(s) ({total} bytes)",
                "You asked Dot to delete these files. This cannot be undone.",
                files, "delete")
    if tool == "shell":
        cmd = str(args.get("command", ""))
        return (f"Run command: {cmd[:200]}",
                "You asked Dot to run this command on this PC.",
                [], "change")
    if tool == "save_document":
        return (f"Save document '{args.get('title', '')}'",
                "You asked Dot to save this document.",
                [], "change")
    if tool == "save_note":
        return (f"Save note '{args.get('title', '')}'",
                "You asked Dot to save this note.",
                [], "change")
    if tool == "browser_click":
        label = _dom_label(dom)
        origin = _dom_origin(dom)
        if label:
            what = f"Click '{label}' in the browser"
            if origin:
                what += f" ({origin})"
            return (what,
                    "You asked Dot to click this on the open page.",
                    [], "change")
        return (f"Click '{args.get('selector', '')}' in the browser "
                "(element not observed — selector unverified)",
                "You asked Dot to click this on the open page.",
                [], "change")
    if tool == "browser_fill":
        label = _dom_label(dom)
        origin = _dom_origin(dom)
        # The value being typed is NEVER shown — a credential fill
        # must not leak its value onto the card.
        if label:
            what = f"Type into '{label}' in the browser"
            if origin:
                what += f" ({origin})"
            return (what,
                    "You asked Dot to fill this field on the open page.",
                    [], "change")
        return (f"Type into '{args.get('selector', '')}' in the browser "
                "(element not observed — selector unverified)",
                "You asked Dot to fill this field on the open page.",
                [], "change")
    if tool == "browser_download":
        origin = _dom_origin(dom)
        what = f"Download {args.get('url', '')}"
        if origin:
            what += f" (from {origin})"
        return (what,
                "You asked Dot to download this file.",
                [], "change")
    if tool == "browser_close":
        return ("Close the browser", "You asked Dot to close the browser.",
                [], "change")
    if tool == "gui_move":
        return (f"Move the mouse to ({args.get('x')}, {args.get('y')})",
                "You asked Dot to move the mouse.",
                [], "change")
    if tool == "gui_click":
        return (f"Click at ({args.get('x')}, {args.get('y')})",
                "You asked Dot to click here.",
                [], "change")
    if tool == "gui_double_click":
        return (f"Double-click at ({args.get('x')}, {args.get('y')})",
                "You asked Dot to double-click here.",
                [], "change")
    if tool == "gui_scroll":
        return (f"Scroll by ({args.get('dx', 0)}, {args.get('dy', 0)})",
                "You asked Dot to scroll.",
                [], "change")
    if tool == "gui_type":
        text = str(args.get("text", ""))
        return (f"Type {len(text)} character(s) from the keyboard",
                "You asked Dot to type this.",
                [], "change")
    if tool == "gui_key":
        return (f"Press keys: {args.get('keys', '')}",
                "You asked Dot to press these keys.",
                [], "change")
    if tool == "media_banner":
        return (f"Create a {args.get('preset', 'youtube')} banner "
                f"'{args.get('title', '')}'",
                "You asked Dot to make this banner on this PC.",
                [], "change")
    if tool == "media_image_resize":
        return (f"Resize image {args.get('path', '')} to "
                f"{args.get('width')}x{args.get('height')}",
                "You asked Dot to resize this photo on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    if tool == "media_video_trim":
        return (f"Trim video {args.get('path', '')} — keep "
                f"{args.get('duration_seconds')}s from "
                f"{args.get('start_seconds')}s",
                "You asked Dot to trim this video on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    if tool == "media_audio_trim":
        return (f"Trim audio {args.get('path', '')} — keep "
                f"{args.get('duration_seconds')}s from "
                f"{args.get('start_seconds')}s",
                "You asked Dot to trim this audio on this PC.",
                [_file_entry(str(args.get('path', '')))], "change")
    if tool in ("gmail_draft", "gmail_send"):
        # The card names the recipient + subject — never the body
        # (it may hold something private) and never a token.
        verb = "Send email" if tool == "gmail_send" else "Save Gmail draft"
        what = (f"{verb} to {args.get('to', '')} — "
                f"'{args.get('subject', '')}'")
        why = ("You asked Dot to send this email. It goes out only "
               "when you approve this exact send."
               if tool == "gmail_send" else
               "You asked Dot to save this draft in Gmail.")
        return (what, why, [], "change")
    if tool == "github_set_repo_visibility":
        # The card names the exact repo + the new visibility. The
        # current visibility is NOT on the card: it is only known
        # after the handler's confirming read, which runs after
        # approval — approving a repo that already has the target
        # visibility executes to a plain "already <visibility>"
        # result and changes nothing.
        return ((f"Change GitHub repository '{args.get('repo', '')}' "
                 f"visibility to '{args.get('visibility', '')}'"),
                ("You asked Dot to change this repo's visibility on "
                 "GitHub. It runs only when you approve this exact "
                 "change."),
                [], "change")
    if tool.startswith("mcp__"):
        # MCP tools are opaque: the card names the server + tool +
        # the arguments Dot will pass, so the user approves the exact
        # call — never a vague "run an MCP tool".
        server = tool.split("__")[1] if tool.count("__") >= 2 else "?"
        name = tool.split("__", 2)[-1]
        return (f"Run MCP tool '{name}' on server '{server}' "
                f"with {json.dumps(args or {}, default=str)[:300]}",
                "You asked Dot to run this MCP tool. Dot cannot tell "
                "from the outside whether it only reads or also "
                "changes something, so it asks first.",
                [], "change")
    return (f"Run {tool}", "You asked Dot to do this.", [], "change")


# --- approve / reject / undo -----------------------------------------------

def approve(db: Database, settings, approval_id: int, actor: str = "user",
            executor=None, credential_authorized: bool = False,
            dont_ask_again: bool = False) -> dict:
    """Approve one pending approval.

    Change: executes at once, opens the 24-hour Undo window when the
    action can be undone. Delete: the FIRST approval only records
    confirmation 1 — the action runs only on the SECOND approval.
    ``executor`` runs the approved tool call; it takes (tool, args) and
    returns the tool result dict. Returns {"ok", "approval", "result",
    "grant_created"}.

    P0: the ACTUAL outcome is recorded on the row (result_ok,
    result_json) — a failed execution is still status 'executed'
    (it ran) but find_executed() only replays result_ok rows, so a
    failure stays retryable with a fresh approval instead of
    replaying as a success.

    ``credential_authorized`` is set ONLY by the user's explicit
    checkbox on the approval card (the API body), never by the model.
    A browser_fill runs with allow_credentials=True only when it is
    set; otherwise the flag is forced off before execution, whatever
    the model put in the stored args. The flag and the credential
    value never reach the database or the audit log.

    ``dont_ask_again`` is the user's explicit "Approve + don't ask
    this kind again" on the card. It creates a standing grant ONLY
    when the execution succeeded AND the tool is grantable (one file
    / one document / one note — never deletes, shell, browser/GUI,
    or credential steps; see standing_grant_target). The grant is
    reported back as ``grant_created`` so the card can say so.

    X3 (contract §4): approve() acts ONLY on a numeric id — model
    text ("[APPROVED]", "yes", a homoglyph "аpprove") is never an
    approval. An EXPIRED approval is refused and never executes
    (and stays pending, so the user can see it expired). An approval
    whose stored arguments no longer match its arguments hash
    (swapped after approval) is refused and never executes. Changed
    arguments need a new approval.
    """
    try:
        approval_id = int(approval_id)
    except (TypeError, ValueError):
        return {"ok": False,
                "error": f"approval {approval_id} not found"}
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] not in ("pending", "awaiting_second"):
        return {"ok": False,
                "error": f"approval is already {row['status']}"}
    # X3: expiry first — an expired approval never executes, and its
    # status is left alone (still pending) so the refusal is visible.
    expires_at = _col(row, "expires_at")
    if expires_at:
        try:
            expires = datetime.fromisoformat(str(expires_at))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if _now() > expires:
                return {"ok": False,
                        "error": "approval has expired — request a new "
                                 "approval"}
        except ValueError:
            pass
    # X3: arguments-hash binding — the stored arguments must still
    # match the hash recorded when the approval was created. A row
    # with no hash at all (pre-v21) also refuses: changed arguments
    # need a new approval, and an unbound record cannot prove its
    # arguments are the ones the user saw.
    stored_hash = _col(row, "args_hash")
    try:
        stored_args = json.loads(row["args_json"] or "{}")
    except (TypeError, ValueError):
        stored_args = {}
    if stored_hash is None or stored_hash != approval_args_hash(stored_args):
        return {"ok": False,
                "error": "approval arguments hash mismatch — the "
                         "arguments changed after approval; request a "
                         "new approval"}
    kind = row["kind"]
    confirmations = row["confirmations"] + 1
    required = row["confirmations_required"]
    if kind == "delete" and confirmations < required:
        db.execute(
            "UPDATE approvals SET confirmations = ?, status = ?, "
            "decided_at = ? WHERE id = ?",
            (confirmations, "awaiting_second", _iso(_now()), approval_id))
        audit.log_event(db, actor=actor, kind="approval",
                        action="confirm-1-of-2", target=row["tool"],
                        detail=f"kind={kind}", status="pending")
        return {"ok": True, "approval": get_approval(db, approval_id, settings),
                "result": None, "grant_created": False,
                "note": "First confirmation recorded — confirm once more "
                        "to delete."}
    # Execute now. Snapshot first, for Undo (file writes only).
    args = json.loads(row["args_json"] or "{}")
    # P0: never trust the model's allow_credentials — the user's
    # explicit checkbox IS the authorisation. For a browser_fill the
    # flag passed to the executor is exactly the checkbox value:
    # ticked = the fill may use a credential, unticked = it may not,
    # whatever the model put in the stored args.
    if row["tool"] == "browser_fill":
        args = dict(args)
        args["allow_credentials"] = bool(credential_authorized)
    undo_data = _snapshot_before(db, settings, row["tool"], args)
    result = executor(row["tool"], args) if executor else {"ok": True}
    undo_until = None
    if result.get("ok") and undo_data is not None:
        undo_until = _iso(_now() + timedelta(seconds=UNDO_WINDOW_SECONDS))
    # P0 (v8): persist the outcome. result_json is the tool result
    # with any credential value stripped — a fill result never
    # carries the typed value, and the stored args already hold only
    # the selector for credential fills (see browser_agent).
    safe_result = dict(result) if isinstance(result, dict) else {"ok": False}
    safe_result.pop("value", None)
    db.execute(
        "UPDATE approvals SET confirmations = ?, status = 'executed', "
        "decided_at = ?, executed_at = ?, undo_until = ?, "
        "undo_data_json = ?, result_ok = ?, result_json = ?, "
        "credential_authorized = ? WHERE id = ?",
        (confirmations, _iso(_now()), _iso(_now()), undo_until,
         json.dumps(undo_data, default=str) if undo_data is not None else None,
         1 if safe_result.get("ok") else 0,
         json.dumps(safe_result, default=str)[:4000],
         1 if credential_authorized else 0,
         approval_id))
    audit.log_event(db, actor=actor, kind="approval", action="approve",
                    target=row["tool"], detail=f"kind={kind}",
                    status="ok" if result.get("ok") else "failed")
    # Lane H: the approval is decided — its waiting notification goes.
    # (The delete first-confirmation path returns before this point,
    # so the notification correctly survives until the second
    # confirmation.)
    try:
        from .notifications import mark_job_read

        mark_job_read(db, f"approval:{approval_id}")
    except Exception:
        pass
    # "Don't ask this kind again": only on a SUCCESSFUL execution of
    # a grantable tool. A failed write earns no standing grant.
    grant_created = False
    if dont_ask_again and result.get("ok"):
        grant_created = add_standing_grant(db, row["tool"], args, settings)
        if grant_created:
            audit.log_event(db, actor=actor, kind="approval",
                            action="standing-grant", target=row["tool"],
                            detail=f"kind={kind}", status="ok")
    return {"ok": True, "approval": get_approval(db, approval_id, settings),
            "result": result, "grant_created": grant_created}


def reject(db: Database, approval_id: int, actor: str = "user",
           reason: str | None = None, settings=None) -> dict:
    """Reject one pending approval. ``reason`` is the user's own words
    from the card's "Deny with reason" — it is stored in the audit
    log (local only, truncated to 200 chars) so the refusal is on
    the record, and returned on the approval as ``deny_reason`` for
    the collapsed card this session. A reason is optional; an empty
    reason still rejects."""
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] not in ("pending", "awaiting_second"):
        return {"ok": False,
                "error": f"approval is already {row['status']}"}
    db.execute(
        "UPDATE approvals SET status = 'rejected', decided_at = ? WHERE id = ?",
        (_iso(_now()), approval_id))
    clean_reason = (reason or "").strip()
    detail = f"kind={row['kind']}"
    if clean_reason:
        detail += f" reason={clean_reason[:200]}"
    audit.log_event(db, actor=actor, kind="approval", action="reject",
                    target=row["tool"], detail=detail,
                    status="rejected")
    # Lane H: the approval is decided — its waiting notification goes.
    # (The delete first-confirmation path returns before this point,
    # so the notification correctly survives until the second
    # confirmation.)
    try:
        from .notifications import mark_job_read

        mark_job_read(db, f"approval:{approval_id}")
    except Exception:
        pass
    approval = get_approval(db, approval_id, settings)
    if approval is not None and clean_reason:
        approval["deny_reason"] = clean_reason
    return {"ok": True, "approval": approval}


def undo(db: Database, settings, approval_id: int, actor: str = "user") -> dict:
    """Undo an executed, undoable change inside its 24-hour window.

    Only file writes (and document/note saves) can be undone: the
    snapshot taken before execution is restored byte-for-byte.
    Deletes, shell, and browser/GUI actions cannot be undone — the
    card says so honestly.
    """
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if row is None:
        return {"ok": False, "error": f"approval {approval_id} not found"}
    if row["status"] != "executed":
        return {"ok": False,
                "error": f"only an executed action can be undone "
                         f"(status is {row['status']})"}
    if not row["undo_until"] or not row["undo_data_json"]:
        return {"ok": False,
                "error": "this action cannot be undone"}
    try:
        until = datetime.fromisoformat(row["undo_until"])
    except ValueError:
        return {"ok": False, "error": "undo window is unreadable"}
    if _now() > until:
        db.execute("UPDATE approvals SET status = 'expired' WHERE id = ?",
                   (approval_id,))
        return {"ok": False, "error": "the 24-hour undo window is over"}
    snapshot = json.loads(row["undo_data_json"])
    restored = _restore_snapshot(db, settings, row["tool"], snapshot)
    if not restored.get("ok"):
        return restored
    db.execute("UPDATE approvals SET status = 'undone' WHERE id = ?",
               (approval_id,))
    audit.log_event(db, actor=actor, kind="approval", action="undo",
                    target=row["tool"], detail=f"kind={row['kind']}", status="ok")
    return {"ok": True, "approval": get_approval(db, approval_id, settings)}


def rewind_run(db: Database, settings, run_id: str,
               actor: str = "user") -> dict:
    """Rewind one run (lane K, 4.7): undo every undoable change the
    run executed, newest first.

    ``run_id`` is the gate run id — "browser-agent-3" for a browser
    run, or the chat run id for a chat turn. Each item goes through
    the same ``undo`` as a single Undo (window check included), so a
    rewind never restores something a single Undo would refuse.
    Returns {"ok", "run_id", "undone": [approval ids, newest first],
    "skipped": [{"id", "tool", "reason"}]} — items without a snapshot
    (deletes, shell, browser/GUI actions) and items whose window is
    over are SKIPPED with their reason, never silently dropped. An
    already-undone item is skipped too ("already undone"). "ok" is
    True when the rewind ran; it stays True even when some items were
    skipped — the skipped list is the honest account.
    """
    if not str(run_id or "").strip():
        return {"ok": False, "error": "run_id is empty"}
    rows = db.query(
        "SELECT * FROM approvals WHERE run_id = ? AND status = 'executed' "
        "ORDER BY id DESC",
        (str(run_id),))
    undone: list[int] = []
    skipped: list[dict] = []
    for row in rows:
        if not row["undo_data_json"]:
            skipped.append({"id": row["id"], "tool": row["tool"],
                            "reason": "this action cannot be undone"})
            continue
        result = undo(db, settings, row["id"], actor=actor)
        if result.get("ok"):
            undone.append(row["id"])
        else:
            skipped.append({"id": row["id"], "tool": row["tool"],
                            "reason": str(result.get("error", ""))})
    audit.log_event(db, actor=actor, kind="approval", action="rewind",
                    target=str(run_id),
                    detail=f"undone={len(undone)} skipped={len(skipped)}",
                    status="ok")
    return {"ok": True, "run_id": str(run_id), "undone": undone,
            "skipped": skipped}


def _snapshot_before(db, settings, tool: str, args: dict) -> dict | None:
    """What to restore if the user hits Undo: the previous content of
    the file/document/note being overwritten, or 'did not exist'.

    File content is stored as base64 bytes (lane K, 4.7): a text
    snapshot used to fail — or silently change bytes — on files that
    are not plain UTF-8, or whose line endings matter. Restoring from
    bytes puts back exactly what was there. Snapshots written before
    this change (plain "content" text) still restore — see
    _restore_snapshot."""
    try:
        if tool == "write_file":
            path = Path(str(args.get("path", "")))
            if not path.is_absolute():
                path = Path(settings.workdir) / path
            path = path.resolve()
            if path.is_file():
                return {"kind": "file", "path": str(path),
                        "content_b64": base64.b64encode(
                            path.read_bytes()).decode("ascii")}
            return {"kind": "file", "path": str(path), "content": None}
        if tool == "save_document":
            doc_id = args.get("id")
            if doc_id is not None:
                from . import documents
                doc = documents.get_document(db, int(doc_id))
                if doc is not None:
                    return {"kind": "document", "id": int(doc_id),
                            "title": doc["title"],
                            "content": doc.get("content")}
            return None
        if tool == "save_note":
            note_id = args.get("id")
            if note_id is not None:
                from . import notes
                note = notes.get_note(db, int(note_id))
                if note is not None:
                    return {"kind": "note", "id": int(note_id),
                            "title": note["title"], "body": note["body"],
                            "tags": note["tags"]}
            return None
    except Exception:
        return None
    return None


def _restore_snapshot(db, settings, tool: str, snapshot: dict) -> dict:
    try:
        if snapshot.get("kind") == "file":
            path = Path(snapshot["path"])
            if snapshot.get("content") is None and \
                    snapshot.get("content_b64") is None:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                return {"ok": True}
            path.parent.mkdir(parents=True, exist_ok=True)
            if snapshot.get("content_b64") is not None:
                path.write_bytes(base64.b64decode(snapshot["content_b64"]))
            else:
                # Pre-lane-K snapshot (plain text) — restore as text.
                path.write_text(snapshot["content"], encoding="utf-8")
            return {"ok": True}
        if snapshot.get("kind") == "document":
            from . import documents
            documents.update_document(
                db, settings, snapshot["id"],
                title=snapshot.get("title"), content=snapshot.get("content"))
            return {"ok": True}
        if snapshot.get("kind") == "note":
            from . import notes
            notes.update_note(
                db, snapshot["id"],
                title=snapshot.get("title"), body=snapshot.get("body"),
                tags=snapshot.get("tags"))
            return {"ok": True}
    except Exception as e:  # noqa: BLE001 — an undo failure is data
        return {"ok": False, "error": f"undo failed: {e}"}
    return {"ok": False, "error": "nothing to restore"}


def delete_file_paths(args: dict) -> list[str]:
    """The exact files a delete_file call would delete."""
    paths = args.get("paths") or ([args["path"]] if args.get("path") else [])
    return [str(p) for p in paths]
