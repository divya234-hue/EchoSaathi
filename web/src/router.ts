import { useSyncExternalStore } from "react";

/**
 * Hash routes, so every page is one static file and the query string
 * (`?mode=talk`, `?lang=`, `?theme=`) survives moving between pages.
 */
export type Route =
  | { page: "call" }
  | { page: "dashboard"; id?: string }
  | { page: "settings" }
  | { page: "metrics" };

export function parseRoute(hash: string): Route {
  const [page, id] = hash.replace(/^#\/?/, "").split("/");
  // `history` was this page's first address.
  if (page === "dashboard" || page === "history")
    return id ? { page: "dashboard", id } : { page: "dashboard" };
  if (page === "settings" || page === "metrics") return { page };
  return { page: "call" };
}

function subscribe(changed: () => void) {
  window.addEventListener("hashchange", changed);
  return () => window.removeEventListener("hashchange", changed);
}

export function useRoute(): Route {
  return parseRoute(useSyncExternalStore(subscribe, () => location.hash));
}
