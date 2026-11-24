/* ORA Dot Companion — popup.
 *
 * Shows whether Dot is up and how many approvals are waiting. The
 * popup never runs a tool itself — it only opens Dot, where approvals
 * live as cards. Every action still goes through Dot's approval gate.
 */

const statusEl = document.getElementById("status");
const detailEl = document.getElementById("detail");

function showStatus() {
  statusEl.textContent = "Checking Dot…";
  detailEl.textContent = "";
  chrome.runtime.sendMessage({ type: "dot-status" }, (res) => {
    if (chrome.runtime.lastError || !res) {
      statusEl.textContent = "Dot is not answering.";
      detailEl.textContent =
        "Is Dot running on this PC? Open it once in Chrome first.";
      return;
    }
    if (!res.ok) {
      statusEl.textContent = "Not connected.";
      detailEl.textContent = res.error || "Open Dot in Chrome first.";
      return;
    }
    const pending = res.pending_approvals || 0;
    statusEl.textContent = "Connected to Dot on this PC.";
    detailEl.textContent =
      (res.browser_running ? "Browser is running. " : "Browser is not running. ") +
      (pending > 0
        ? `${pending} approval(s) waiting in Dot.`
        : "No approvals waiting.");
  });
}

document.getElementById("open-dot").addEventListener("click", () => {
  chrome.tabs.create({ url: "http://127.0.0.1:8898" });
});

document.getElementById("refresh").addEventListener("click", showStatus);

showStatus();
