import { useEffect, useState } from "react";
import {
  api,
  type ConversationRow,
  type Project,
} from "../api/client";

/** Projects bar (Dot v2 chat table-stakes): folders for chats.
 *
 * Above the thread: a project picker for the current conversation,
 * a list of that project's chats to jump between, and project
 * management (new / rename / delete). Deleting a project asks
 * twice — the chats themselves are never deleted, only unassigned
 * (the server unassigns first, then deletes the project row).
 *
 * This bar never touches the sidebar: it lives in the chat view
 * only, so the UI lane's sidebar work is untouched. */

export default function ProjectsBar({
  conversationId,
  onLoadConversation,
}: {
  conversationId: string | null;
  onLoadConversation: (id: string) => void;
}) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [currentProject, setCurrentProject] = useState<number | null>(null);
  const [chats, setChats] = useState<ConversationRow[]>([]);
  const [newName, setNewName] = useState("");
  const [renameName, setRenameName] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [deleteArmed, setDeleteArmed] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function refreshProjects() {
    api.projects
      .list()
      .then((r) => setProjects(r.projects))
      .catch((e) => setError(String(e)));
  }

  useEffect(refreshProjects, []);

  // Which project the open conversation belongs to (the list call
  // carries project_id per row).
  useEffect(() => {
    if (!conversationId) {
      setCurrentProject(null);
      return;
    }
    api.conversations
      .list()
      .then((r) => {
        const row = r.conversations.find((c) => c.id === conversationId);
        setCurrentProject(row?.project_id ?? null);
      })
      .catch(() => {});
  }, [conversationId]);

  // Chats inside the picked project, for jumping between them.
  useEffect(() => {
    if (currentProject === null) {
      setChats([]);
      return;
    }
    api.conversations
      .list(currentProject)
      .then((r) => setChats(r.conversations))
      .catch(() => {});
  }, [currentProject]);

  async function createProject() {
    const name = newName.trim();
    if (!name || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.projects.create(name);
      if (!r.ok || !r.project) {
        setError(r.error || "Could not create the project.");
        return;
      }
      setProjects((p) => [...p, r.project!]);
      setNewName("");
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function moveCurrent(projectId: number | null) {
    if (!conversationId || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.conversations.moveToProject(
        conversationId,
        projectId,
      );
      if (!r.ok) {
        setError(r.error || "Could not move the chat.");
        return;
      }
      setCurrentProject(projectId);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function renameCurrent() {
    if (currentProject === null || busy) return;
    const name = renameName.trim();
    if (!name) return;
    setBusy(true);
    setError("");
    try {
      const r = await api.projects.rename(currentProject, name);
      if (!r.ok || !r.project) {
        setError(r.error || "Could not rename the project.");
        return;
      }
      setProjects((p) =>
        p.map((x) => (x.id === currentProject ? r.project! : x)),
      );
      setRenaming(false);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteCurrent() {
    if (currentProject === null || busy) return;
    // Delete asks twice (house rule): first click arms, second
    // click deletes. The chats stay — they are only unassigned.
    if (!deleteArmed) {
      setDeleteArmed(true);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const r = await api.projects.remove(currentProject);
      if (!r.ok) {
        setError(r.error || "Could not delete the project.");
        return;
      }
      setProjects((p) => p.filter((x) => x.id !== currentProject));
      setChats([]);
      setCurrentProject(null);
      setDeleteArmed(false);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const currentName =
    projects.find((p) => p.id === currentProject)?.name ?? "";

  return (
    <div className="projects-bar">
      <label className="projects-pick">
        Project
        <select
          value={currentProject ?? ""}
          onChange={(e) => {
            const v = e.target.value;
            setDeleteArmed(false);
            setRenaming(false);
            void moveCurrent(v === "" ? null : Number(v));
          }}
          disabled={!conversationId || busy}
          aria-label="Project for this chat"
        >
          <option value="">No project</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      {currentProject !== null && (
        <>
          {renaming ? (
            <span className="projects-rename">
              <input
                value={renameName}
                onChange={(e) => setRenameName(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void renameCurrent()}
                placeholder="New project name"
                aria-label="New project name"
              />
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void renameCurrent()}
                disabled={busy || !renameName.trim()}
              >
                Save
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setRenaming(false)}
              >
                Cancel
              </button>
            </span>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setRenameName(currentName);
                setRenaming(true);
              }}
            >
              Rename
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm danger"
            onClick={() => void deleteCurrent()}
            disabled={busy}
          >
            {deleteArmed
              ? "Pakka delete kar dun? Chats stay, only the folder goes."
              : "Delete project"}
          </button>
          {deleteArmed && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setDeleteArmed(false)}
            >
              Cancel
            </button>
          )}
        </>
      )}
      <span className="projects-new">
        <input
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && void createProject()}
          placeholder="New project name"
          aria-label="New project name"
        />
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => void createProject()}
          disabled={busy || !newName.trim()}
        >
          New project
        </button>
      </span>
      {currentProject !== null && chats.length > 0 && (
        <select
          className="projects-chats"
          value={conversationId ?? ""}
          onChange={(e) => {
            if (e.target.value) onLoadConversation(e.target.value);
          }}
          aria-label="Chats in this project"
        >
          {chats.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title || "Untitled chat"} ({c.message_count})
            </option>
          ))}
        </select>
      )}
      {error && <span className="error projects-error">{error}</span>}
    </div>
  );
}
