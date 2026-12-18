import { describe, expect, it, vi } from "vitest";
import { clearBrowserCacheAndReload } from "./cacheClear";

/** Teji 02:06: sidebar teddy logo press = cache clear + refresh.
 * Sirf cache — chat/data/localStorage settings kabhi nahi udenge. */
describe("clearBrowserCacheAndReload", () => {
  it("deletes every Cache Storage cache, unregisters service workers, then reloads", async () => {
    const order: string[] = [];
    const caches = {
      keys: vi.fn(async () => ["ora-dot-pwa-v2", "old-cache"]),
      delete: vi.fn(async (k: string) => {
        order.push(`delete:${k}`);
        return true;
      }),
    };
    const serviceWorker = {
      getRegistrations: vi.fn(async () => [
        {
          unregister: vi.fn(async () => {
            order.push("unregister");
            return true;
          }),
        },
      ]),
    };
    const reload = vi.fn(() => order.push("reload"));
    await clearBrowserCacheAndReload({ caches, serviceWorker, reload });
    expect(caches.delete).toHaveBeenCalledWith("ora-dot-pwa-v2");
    expect(caches.delete).toHaveBeenCalledWith("old-cache");
    expect(order[order.length - 1]).toBe("reload");
    expect(order).toContain("unregister");
  });

  it("never touches localStorage / sessionStorage (settings + chat safe)", async () => {
    localStorage.setItem("dot-settings-probe", "keep-me");
    sessionStorage.setItem("dot-session-probe", "keep-me-too");
    await clearBrowserCacheAndReload({
      caches: { keys: async () => [], delete: async () => true },
      serviceWorker: { getRegistrations: async () => [] },
      reload: vi.fn(),
    });
    expect(localStorage.getItem("dot-settings-probe")).toBe("keep-me");
    expect(sessionStorage.getItem("dot-session-probe")).toBe("keep-me-too");
  });

  it("still reloads when Cache Storage / service worker are missing", async () => {
    const reload = vi.fn();
    await clearBrowserCacheAndReload({ reload });
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("still reloads when a cache delete fails (honest best-effort)", async () => {
    const reload = vi.fn();
    await clearBrowserCacheAndReload({
      caches: {
        keys: async () => ["x"],
        delete: async () => {
          throw new Error("boom");
        },
      },
      serviceWorker: {
        getRegistrations: async () => {
          throw new Error("boom");
        },
      },
      reload,
    });
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
