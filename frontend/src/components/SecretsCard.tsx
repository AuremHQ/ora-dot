import { useCallback, useEffect, useState } from "react";
import { api, type ServiceInfo } from "../api/client";
import CardShell from "./CardShell";

/** Secrets as a chat card: what is saved in the vault, by NAME only
 * (the site and the account name). A value, a mask or an id is never
 * shown or kept here. "Add a token or key" opens the credential card;
 * the platform names come from the service catalog. */
export default function SecretsCard({ onAddToken }: { onAddToken?: () => void }) {
  const [names, setNames] = useState<{ service: string; name: string }[]>([]);
  const [services, setServices] = useState<ServiceInfo[]>([]);
  const [locked, setLocked] = useState(false);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");

  const load = useCallback(() => {
    api.vault
      .names()
      .then((d) => {
        setNames(d.names ?? []);
        setServices(d.services ?? []);
        setLocked(d.locked === true);
        setState("ready");
      })
      .catch(() => setState("error"));
  }, []);
  useEffect(load, [load]);

  const empty = state === "ready" && !locked && names.length === 0;
  return (
    <CardShell
      title="Secrets"
      line="What is saved in your vault, by name. Values are never shown here."
      source="Vault (this PC)"
      state={empty ? "empty" : state}
      errorText="Could not load the vault names."
      emptyText="Nothing saved in your vault yet."
      onRetry={() => {
        setState("loading");
        load();
      }}
    >
      {locked && <p className="note">The vault is locked. Unlock it with Windows Hello, then open this card again.</p>}
      {names.length > 0 && (
        <ul>
          {names.map((n, i) => (
            <li key={`${n.service}-${n.name}-${i}`}>
              <strong>{n.service}</strong> <span>{n.name}</span>
            </li>
          ))}
        </ul>
      )}
      {services.length > 0 && (
        <p className="note">
          <small>Platforms: {services.map((s) => s.name).join(", ")}</small>
        </p>
      )}
      {onAddToken && (
        <button type="button" className="btn" onClick={onAddToken}>
          Add a token or key
        </button>
      )}
    </CardShell>
  );
}
