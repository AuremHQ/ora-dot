import type { NeedsSetup } from "../api/client";

/** One button per service a turn found not connected. Clicking opens
 * the pane where it is connected (the chat names the problem and puts
 * the way out right under the answer, instead of "go find it in the
 * sidebar"). Renders nothing when the list is empty. */
export function NeedsSetupButtons({
  items,
  onOpen,
}: {
  items: NeedsSetup[] | undefined;
  onOpen: (section: string) => void;
}) {
  const list = (items ?? []).filter(
    (n) => n && typeof n.section === "string" && typeof n.label === "string",
  );
  if (list.length === 0) return null;
  return (
    <div className="actions" data-testid="needs-setup">
      {list.map((n) => (
        <button
          key={n.service}
          type="button"
          className="btn primary"
          onClick={() => onOpen(n.section)}
        >
          {n.label}
        </button>
      ))}
    </div>
  );
}
