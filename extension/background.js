/* ORA Dot Companion — background service worker (Manifest v3).
 *
 * The extension talks to Dot on this PC only (http://127.0.0.1:8898).
 * Auth: it reads the od_desktop cookie Chrome already holds for Dot
 * (set when Dot opens in this browser) and sends it as the
 * x-ora-dot-token header. No token is ever stored by the extension.
 * Nothing runs on its own: every action goes through Dot's approval
 * gate — an action without approval opens a pending approval in Dot
 * instead of running. If Dot has never opened in this browser, the
 * cookie is missing and every call says so plainly.
 */

const DOT_ORIGIN = "http://127.0.0.1:8898";

async function getToken() {
  const cookie = await chrome.cookies.get({
    url: DOT_ORIGIN,
    name: "od_desktop",
  });
  return cookie ? cookie.value : null;
}

async function callDot(path, method = "GET", body = undefined) {
  const token = await getToken();
  if (!token) {
    return {
      ok: false,
      error:
        "Not connected — open ORA Dot in Chrome first (http://127.0.0.1:8898). The desktop cookie is set when Dot opens.",
    };
  }
  const res = await fetch(`${DOT_ORIGIN}${path}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      "x-ora-dot-token": token,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return res.json();
}

// Status for the popup: is Dot up, is the browser running, and how
// many approvals are waiting for the user.
async function dotStatus() {
  return callDot("/api/extension/status");
}

// One gated action: browser_open/read/click/fill/download/close and
// gui_move/click/double_click/scroll/type/key only. The server gates
// it — without an approval it becomes a pending approval in Dot.
async function dotAction(tool, args = {}) {
  return callDot("/api/extension/action", "POST", { tool, args });
}

// The active tab, for the popup ("Open this page in Dot" context).
async function activeTabInfo() {
  const [tab] = await chrome.tabs.query({
    active: true,
    currentWindow: true,
  });
  if (!tab) return { ok: false, error: "No active tab." };
  return { ok: true, url: tab.url || "", title: tab.title || "" };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "dot-status") {
    dotStatus().then(sendResponse);
    return true;
  }
  if (message?.type === "dot-action") {
    dotAction(message.tool, message.args || {}).then(sendResponse);
    return true;
  }
  if (message?.type === "active-tab") {
    activeTabInfo().then(sendResponse);
    return true;
  }
  return false;
});
