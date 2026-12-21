import { useEffect, useRef, useState } from "react";
import App from "./App";
import { api, type User } from "./api";
import { useAuth } from "./auth";
import { Onboarding } from "./components/Onboarding";
import { TopBar } from "./components/TopBar";
import { useI18n } from "./i18n";
import { Dashboard } from "./pages/Dashboard";
import { Metrics } from "./pages/metrics/Metrics";
import { Settings } from "./pages/Settings";
import { SignIn } from "./pages/SignIn";
import { type Route, useRoute } from "./router";

/** Decides what this visitor may see. */
export function Root() {
  const { state, retry } = useAuth();
  const { m } = useI18n();
  const route = useRoute();

  switch (state.status) {
    case "loading":
      return <Waiting text={m.account.loading} />;
    case "unreachable":
      return <Waiting text={m.account.unreachable} action={m.notices.tryAgain} onAction={retry} />;
    case "signedOut":
      return <SignIn registrationOpen={state.registrationOpen} expired={state.expired} />;
    case "local":
      return <Shell user={null} route={{ page: "call" }} />;
    case "signedIn":
      // The key gives a different user a new screen, never the last one's call.
      return <Shell key={state.user.id} user={state.user} route={route} />;
  }
}

/**
 * The top bar with one page under it. The call stays mounted beneath the
 * dashboard and settings, because looking something up must not hang up on anyone.
 */
function Shell({ user, route }: { user: User | null; route: Route }) {
  const { m } = useI18n();
  const [live, setLive] = useState(false);
  const [tour, setTour] = useState(() => new URLSearchParams(location.search).has("tour"));
  const { page } = route;
  const id = route.page === "dashboard" ? route.id : undefined;

  const title = {
    call: m.nav.call,
    dashboard: m.history.title,
    settings: m.settings.title,
    metrics: m.nav.metrics,
  }[page];
  useEffect(() => {
    document.title = `${id ? m.history.conversation : title} – EchoSaathi`;
  }, [title, id, m]);

  // Dashboard and settings move focus to their own heading when they open.
  const before = useRef(page);
  useEffect(() => {
    if (page === "call" && before.current !== "call")
      document.querySelector<HTMLElement>("main:not([inert])")?.focus();
    before.current = page;
  }, [page]);

  return (
    <div className="shell" data-page={page} data-nav={user !== null}>
      <TopBar user={user} page={page} live={live} onHelp={() => setTour(true)} />
      <div className="page-area">
        <App getTicket={user ? api.ticket : null} covered={page !== "call"} onLive={setLive} />
        {user && page === "dashboard" && <Dashboard user={user} id={id} />}
        {user && page === "settings" && <Settings user={user} />}
        {user && page === "metrics" && <Metrics user={user} />}
      </div>
      {tour && <Onboarding onClose={() => setTour(false)} />}
    </div>
  );
}

function Waiting({
  text,
  action,
  onAction,
}: {
  text: string;
  action?: string;
  onAction?: () => void;
}) {
  // Most checks finish at once; do not flash a message for those.
  const [waited, setWaited] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setWaited(true), 400);
    return () => window.clearTimeout(timer);
  }, []);
  return (
    <main className="centered lattice">
      <p className="note" role="status">
        {(waited || action) && text}
      </p>
      {action && (
        <button type="button" className="btn btn-primary" onClick={onAction}>
          {action}
        </button>
      )}
    </main>
  );
}
