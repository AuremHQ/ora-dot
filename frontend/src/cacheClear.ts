/** Teji 02:06 (2026-12-18): sidebar teddy logo press = cache clear
 * + refresh. Sirf browser cache saaf hota hai — Cache Storage ke
 * saare caches delete, service worker unregister (agle load par
 * main.tsx use dobara register kar deta hai), phir hard reload.
 * Chat, data aur localStorage settings KABHI nahi udte: ye module
 * unhe chhuta hi nahi (test-pin hai). Backend par cache-clear
 * endpoint hai hi nahi, isliye ye sirf browser side hai. */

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

  // Best-effort: ek cache fail ho to bhi baaki saaf + reload hoga,
  // aadhe me atka nahi rahega.
  try {
    if (caches) {
      const keys = await caches.keys();
      await Promise.allSettled(keys.map((k) => caches.delete(k)));
    }
  } catch {
    /* cache list hi na mile to bhi reload */
  }
  try {
    if (serviceWorker) {
      const regs = await serviceWorker.getRegistrations();
      await Promise.allSettled(regs.map((r) => r.unregister()));
    }
  } catch {
    /* SW na mile to bhi reload */
  }
  reload();
}
