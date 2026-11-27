/** The clipboard engine (G8): the ONE write path for every copy
 * in Dot — copy message, copy last answer, copy code, copy table.
 *
 * navigator.clipboard first; the execCommand fallback when the
 * Clipboard API is unavailable (an older webview, a non-secure
 * context). Returns true only when the text actually landed, so
 * callers show "Copied" only on a real write — never on a hope. */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch {
      return false;
    }
  }
}
