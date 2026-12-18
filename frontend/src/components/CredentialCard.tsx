import { useEffect, useRef, useState } from "react";
import { api, type CredentialTest, type ServiceInfo } from "../api/client";

const KIND_WORD: Record<string, string> = {
  pat: "personal access token (PAT)",
  token: "token",
  api_key: "API key",
};

const GITHUB_FALLBACK_HINT =
  "Make a fine-grained token on GitHub for the organisation, read-only: " +
  "Contents, Metadata and Pull requests set to Read, only the repositories " +
  "Dot needs.";

/** The hint for the service typed in the box: the catalog entry, else
 * the generic "custom" entry; with no catalog, the old GitHub hint. */
function hintFor(catalog: ServiceInfo[] | null, svc: string): string {
  const key = svc.trim().toLowerCase();
  if (catalog) {
    const hit = catalog.find((s) => s.id === key && s.id !== "custom");
    const entry = hit ?? catalog.find((s) => s.id === "custom");
    return key && entry && typeof entry.hint === "string" ? entry.hint : "";
  }
  return key === "github" ? GITHUB_FALLBACK_HINT : "";
}

/** One status line after a save. Server text is shown only when it is
 * a string, and always as text. A flagged token (expired / not enough
 * permission) is saved but NOT called usable. */
function testLine(
  test: CredentialTest | null,
  name: string,
  reloaded: boolean,
): string {
  // Reloaded card: the box is empty and stays empty — the secret is
  // never kept, only the fact that it was saved.
  const base = `Saved in your vault as ${name}.`;
  if (reloaded && !test) return `Token saved ✓ ${base}`;
  if (!test || typeof test.message !== "string" || !test.message) {
    return `${base} Dot can use it now.`;
  }
  if (test.status === "works") return `${base} ${test.message} Dot can use it now.`;
  return `${base} ${test.message}`;
}

/** A chat card where the user types a token, PAT or API key. The value
 * goes from this box straight to the vault (one call) and nowhere
 * else: not into the chat, not into the card's saved state, not into a
 * message to the model. The box is cleared as soon as it is saved, and
 * errors are plain words, never the server's raw text. Dot's reason
 * is shown as text only. Existing classes only. */
export default function CredentialCard({
  service = "",
  kind = "token",
  reason = "",
  saved = false,
  cancelled = 0,
  skipped = false,
  onSaved,
  onCancel,
}: {
  service?: string;
  kind?: string;
  reason?: string;
  saved?: boolean;
  cancelled?: number;
  skipped?: boolean;
  onSaved?: () => void;
  /** Cancel pressed. Resolves with the server's count, or null when
   * it could not be recorded. */
  onCancel?: () => Promise<{ cancels: number; skipped: boolean } | null>;
}) {
  const asked = service !== "";
  const [svc, setSvc] = useState(service);
  const [label, setLabel] = useState(kind === "pat" ? "org-pat" : "token");
  const [secret, setSecret] = useState("");
  const [done, setDone] = useState(saved);
  const [test, setTest] = useState<CredentialTest | null>(null);
  // CV-5: hints come from the service catalog (loaded once). If it
  // cannot be loaded the card falls back to the built-in GitHub hint.
  const [catalog, setCatalog] = useState<ServiceInfo[] | null>(null);
  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const r = await api.vault.services();
        if (live && Array.isArray(r?.services)) setCatalog(r.services);
        const h = await api.hello.status();
        if (live && h?.vault_locked) setLocked(true);
      } catch {
        // keep the fallback hint
      }
    })();
    return () => {
      live = false;
    };
  }, []);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [locked, setLocked] = useState(false);
  const [cancels, setCancels] = useState(cancelled);
  const [skip, setSkip] = useState(skipped);

  async function cancel() {
    if (busyRef.current || !onCancel) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const r = await onCancel();
      if (r) {
        setCancels(r.cancels);
        setSkip(r.skipped);
        setSecret("");
      } else {
        setError("Could not record the cancel. Try again.");
      }
    } catch {
      setError("Could not record the cancel. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function save() {
    await doSave();
  }

  async function doSave(): Promise<boolean> {
    if (busyRef.current) return false;
    const platform = svc.trim().toLowerCase();
    if (!platform) {
      setError("Type the service name first, for example github.");
      return false;
    }
    if (!secret.trim()) {
      setError("Type or paste the token or key first.");
      return false;
    }
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const r = await api.vault.cardCredential(platform, label.trim() || "token", secret, kind);
      if (!r.ok) {
        // Show the server's plain reason (e.g. corrupt vault key)
        // when it sent one — never a generic guess. The secret is
        // never echoed: a reason containing it is dropped.
        const reason =
          typeof r.error === "string" && r.error && !r.error.includes(secret)
            ? r.error
            : "";
        setError(reason ? `Could not save: ${reason}` : "Could not save. Check the service name and try again.");
        return false;
      }
      // Never show server text that contains what was just typed (a
      // sloppy service reply must not put the secret on the page).
      const echoed =
        typeof r.test?.message === "string" && r.test.message.includes(secret);
      setSecret("");
      setTest(r.test && !echoed ? r.test : null);
      setDone(true);
      setLocked(false);
      onSaved?.();
      return true;
    } catch (e) {
      // 423 = vault locked (Windows Hello). Not a dead end: keep the
      // typed token in the box and offer unlock right here.
      if (e instanceof Error && e.message.startsWith("HTTP 423")) {
        setLocked(true);
        setError("");
      } else if (e instanceof Error && e.message.startsWith("HTTP ")) {
        // Show the real reason (403/500/502 + the server's plain
        // line) — with a generic message Teji cannot tell what
        // happened. Never the secret: if the reason contains the
        // token, keep it generic.
        const detail = e.message.includes(secret) ? "" : e.message;
        setError(
          detail
            ? `Could not save — the Dot server refused it (${detail}). The token is still in the box.`
            : "Could not save — the Dot server refused it. The token is still in the box, please try again.",
        );
      } else {
        // The fetch never arrived: Dot is off or the PC is asleep.
        setError(
          "Could not save — could not reach the Dot server. " +
            "Check whether Dot is running on the PC, then press Save. " +
            "The token is still in the box.",
        );
      }
      return false;
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function unlockAndSave() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("Windows Hello check — use your fingerprint or PIN…");
    try {
      const verified = await api.hello.verify("vault");
      if (!verified.ok || !verified.token) {
        setError(verified.error || "Windows Hello check did not pass — vault stays locked.");
        return;
      }
      const r = await api.hello.unlockVault(verified.token);
      if (!r.ok) {
        setError(r.error || "Could not unlock the vault. Try again.");
        return;
      }
      setLocked(false);
      setError("");
    } catch {
      setError("Could not unlock the vault. Try again.");
      return;
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
    // Token is still in the box — save it now without re-typing.
    await doSave();
  }

  const word = KIND_WORD[kind] ?? "token";
  return (
    <article className="approval cred-card" aria-label="Credential card">
      <h4>Add a token or key</h4>
      <p className="note">
        {asked
          ? `Dot needs a ${word} for ${service}.`
          : "Add a token, personal access token (PAT) or API key."}{" "}
        It is saved in your vault on this PC. Dot never sees it.
      </p>
      {reason && <p className="note">Why: {reason}</p>}
      {!done && skip ? (
        <p className="note" role="status">
          Skipped — token missing. Dot will not use {svc || service || "this service"} in this chat.
          Type a token below any time to turn it back on.
        </p>
      ) : (
        !done &&
        cancels > 0 && (
          <p className="note" role="status">
            Cancelled. Dot is asking whether to go on without it or wait.
          </p>
        )
      )}
      {done ? (
        <p className="note" role="status">
          {testLine(test, svc || service, saved)}
        </p>
      ) : (
        <>
          {hintFor(catalog, svc) && (
            <p className="note">
              <small>{hintFor(catalog, svc)}</small>
            </p>
          )}
          <div className="cred-form">
            <label className="cred-field">
              <span>Service</span>
              <input
                type="text"
                value={svc}
                readOnly={asked}
                maxLength={40}
                placeholder="github"
                onChange={(e) => setSvc(e.target.value)}
              />
            </label>
            <label className="cred-field">
              <span>Name for this token</span>
              <input
                type="text"
                value={label}
                maxLength={80}
                onChange={(e) => setLabel(e.target.value)}
              />
            </label>
            <label className="cred-field">
              <span>Token or key</span>
              <input
                type="password"
                value={secret}
                autoComplete="off"
                spellCheck={false}
                placeholder="Paste the token here"
                onChange={(e) => setSecret(e.target.value)}
              />
            </label>
          </div>
          {locked && (
            <div className="cred-locked" role="status">
              <p className="note">
                🔒 The vault is locked. Unlock it — the token stays in
                this box, you will not have to type it again.
              </p>
              <button type="button" className="btn primary" disabled={busy} onClick={() => void unlockAndSave()}>
                Unlock vault &amp; save
              </button>
            </div>
          )}
          {error && (
            <p className="note" role="alert">
              {error}
            </p>
          )}
          <div className="cred-actions">
            <button type="button" className="btn primary" disabled={busy || locked} onClick={() => void save()}>
              {busy ? "Saving…" : "Save token"}
            </button>
            {onCancel && !skip && (
              <button type="button" className="btn" disabled={busy} onClick={() => void cancel()}>
                Cancel
              </button>
            )}
          </div>
        </>
      )}
      <p className="note" style={{ marginTop: 8 }}>
        <small>Source: Vault (this PC)</small>
      </p>
    </article>
  );
}
