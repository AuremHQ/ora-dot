import { useCallback, useEffect, useRef, useState } from "react";
import QRCode from "react-qr-code";
import {
  api,
  type PairedDevice,
  type PairingCode,
  type PairingStatus,
} from "../api/client";
import EmptyState from "./EmptyState";

/** Devices — pair the owner's phone with this computer.
 *
 * Pairing is OFF by default and the owner turns it on here, on the
 * desktop. Generating a code shows a QR: the phone scans it, opens
 * the pairing page, and claims the code with a device name. The code
 * works once and expires in 10 minutes. A paired phone is the same
 * app — it chats and acts, and its actions are audited as
 * "device:<name>". Revoking a device cuts its token off at once. */
export default function DevicesPane() {
  const [status, setStatus] = useState<PairingStatus | null>(null);
  const [devices, setDevices] = useState<PairedDevice[]>([]);
  const [code, setCode] = useState<PairingCode | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Empty-state kinds (spec 9b): never "No devices" while loading,
  // and a failed load gets the error kind with Retry.
  const [loaded, setLoaded] = useState(false);
  const loadedRef = useRef(false);
  const [loadError, setLoadError] = useState("");
  const [hadItems, setHadItems] = useState(false);

  const refresh = useCallback(() => {
    api.pairing
      .status()
      .then((s) => {
        setStatus(s);
        setLoadError("");
        loadedRef.current = true;
        setLoaded(true);
      })
      .catch((e) => {
        if (!loadedRef.current) setLoadError(String(e));
        setError(String(e));
      });
    api.pairing
      .devices()
      .then((d) => {
        setDevices(d.devices);
        if (d.devices.length > 0) setHadItems(true);
      })
      .catch((e) => {
        if (!loadedRef.current) setLoadError(String(e));
        setDevices([]);
      });
  }, []);

  useEffect(refresh, [refresh]);

  async function toggle(enabled: boolean) {
    setError("");
    setBusy(true);
    try {
      const r = await api.pairing.enable(enabled);
      if (!r.ok) setError(r.error || "Could not change pairing.");
      else {
        setCode(null);
        refresh();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function generate() {
    setError("");
    setBusy(true);
    try {
      const r = await api.pairing.code();
      if (!r.ok) setError(r.error || "Could not make a pairing code.");
      else setCode(r);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: number) {
    setError("");
    try {
      const r = await api.pairing.revoke(id);
      if (!r.ok) setError(r.error || "Could not revoke the device.");
      else refresh();
    } catch (e) {
      setError(String(e));
    }
  }

  return (
    <div className="pane">
      <h2>Devices — pair your phone</h2>
      <p className="hint">
        Pairing is off until you turn it on here. When it is on, make a
        code, show the QR to your phone, and the phone gets the same
        app. A code works once and expires in 10 minutes. The phone
        needs only a browser — the model never runs on the phone.
      </p>
      {error && <p className="error">{error}</p>}
      <div className="form">
        <label className="row">
          <input
            type="checkbox"
            checked={status?.pairing_enabled ?? false}
            disabled={busy}
            onChange={(e) => toggle(e.target.checked)}
          />
          Pairing on — this computer accepts new phones
        </label>
        <button
          onClick={generate}
          disabled={busy || !status?.pairing_enabled}
          title={
            status?.pairing_enabled
              ? "Make a one-time pairing code"
              : "Turn pairing on first"
          }
        >
          Make a pairing code
        </button>
      </div>
      {code?.ok && code.pairing_url && (
        <div className="card">
          <b>Scan with your phone</b>
          <div className="qr">
            <QRCode value={code.pairing_url} size={192} />
          </div>
          <p className="hint">
            Code: <b>{code.code}</b> — works once, expires{" "}
            {code.expires_at
              ? new Date(code.expires_at).toLocaleTimeString()
              : "in 10 minutes"}
            .
          </p>
          <pre>{code.pairing_url}</pre>
        </div>
      )}
      <h3>Paired devices</h3>
      {!loaded && !loadError && <p className="hint">Loading…</p>}
      {loadError && (
        <EmptyState
          kind="error"
          title="Couldn’t load devices."
          body={`The list failed to load (${loadError}). No device was unpaired — try again.`}
          onRetry={refresh}
        />
      )}
      {!loadError &&
        loaded &&
        devices.length === 0 &&
        (hadItems ? (
          <EmptyState
            kind="cleared"
            title="No devices paired."
            body="The last device was revoked. Turn pairing on above and make a new code to pair a phone again."
            actionLabel={
              status?.pairing_enabled
                ? "Make a pairing code"
                : "Turn pairing on"
            }
            onAction={() => {
              if (status?.pairing_enabled) generate();
              else toggle(true);
            }}
          />
        ) : (
          <EmptyState
            kind="first-use"
            title="No devices paired yet."
            body="Turn pairing on above, make a one-time code, and scan the QR with your phone — the phone gets the same app."
            actionLabel={
              status?.pairing_enabled
                ? "Make a pairing code"
                : "Turn pairing on"
            }
            onAction={() => {
              if (status?.pairing_enabled) generate();
              else toggle(true);
            }}
          />
        ))}
      {devices.map((d) => (
        <div key={d.id} className="card">
          <b>{d.name}</b>
          {d.revoked ? (
            <span className="badge failed">revoked</span>
          ) : (
            <span className="badge ok">paired</span>
          )}
          <pre>
            paired {new Date(d.created_at).toLocaleString()}
            {d.last_seen_at
              ? `\nlast seen ${new Date(d.last_seen_at).toLocaleString()}`
              : ""}
          </pre>
          {!d.revoked && (
            <div className="row">
              <button className="danger" onClick={() => revoke(d.id)}>
                Revoke
              </button>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
