import { useSyncExternalStore } from "react";

/**
 * Hash routes, so every page is one static file and the query string
 * (`?mode=talk`, `?lang=`, `?theme=`) survives moving between pages.
 */
export type Route =
  | { page: "call" }
  | { page: "history"; id?: string }
  | { page: "settings" };

export function parseRoute(hash: string): Route {
  const [page, id] = hash.replace(/^#\/?/, "").split("/");
  if (page === "history") return id ? { page, id } : { page };
  if (page === "settings") return { page };
  return { page: "call" };
}

function subscribe(changed: () => void) {
  window.addEventListener("hashchange", changed);
  return () => window.removeEventListener("hashchange", changed);
}

export function useRoute(): Route {
  return parseRoute(useSyncExternalStore(subscribe, () => location.hash));
}
