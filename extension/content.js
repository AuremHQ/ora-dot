/* ORA Dot Companion — content script.
 *
 * Runs only on Dot's own page (http://127.0.0.1:8898). It answers
 * one question from the background worker: what page is this, and
 * what does it say — so the extension can tell Dot what the user is
 * looking at. It never clicks, types, or changes anything. It never
 * runs on other sites: browser actions on other pages go through the
 * extension's gated API calls, not through injected scripts.
 */

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "ora-dot-read") {
    const text = (document.body?.innerText || "").slice(0, 2000);
    sendResponse({
      ok: true,
      url: location.href,
      title: document.title,
      text,
    });
    return true;
  }
  return false;
});
