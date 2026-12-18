/** Teji 02:06 (2026-12-18): sidebar teddy logo press = cache clear
 * + refresh. Only the browser cache is cleared — all Cache
 * Storage caches deleted, service worker unregistered (main.tsx
 * registers it again on the next load), then a hard reload.
 * Chat, data and localStorage settings are NEVER wiped: this
 * module does not touch them (test-pinned). There is no
 * cache-clear endpoint on the backend, so this is browser-side
 * only. */

type CacheStorageLike = {
  keys: () => Promise<string[]>;
  delete: (key: string) => Promise<boolean>;
};
type ServiceWorkerLike = {
  getRegistrations: () => Promise<
    { unregister: () => Promise<boolean> }[]
  >;
};

export type CacheClearDeps = {
  caches?: CacheStorageLike;
  serviceWorker?: ServiceWorkerLike;
  reload?: () => void;
};

export async function clearBrowserCacheAndReload(
  deps: CacheClearDeps = {},
): Promise<void> {
  const caches =
    deps.caches ??
    (typeof window !== "undefined" && "caches" in window
      ? window.caches
      : undefined);
  const serviceWorker =
    deps.serviceWorker ??
    (typeof navigator !== "undefined" && "serviceWorker" in navigator
      ? navigator.serviceWorker
      : undefined);
  const reload = deps.reload ?? (() => window.location.reload());

  // Best-effort: even if one cache fails, the rest still clear +
  // reload happens, it does not get stuck halfway.
  try {
    if (caches) {
      const keys = await caches.keys();
      await Promise.allSettled(keys.map((k) => caches.delete(k)));
    }
  } catch {
    /* reload even if the cache list cannot be read */
  }
  try {
    if (serviceWorker) {
      const regs = await serviceWorker.getRegistrations();
      await Promise.allSettled(regs.map((r) => r.unregister()));
    }
  } catch {
    /* reload even if no SW is found */
  }
  reload();
}
