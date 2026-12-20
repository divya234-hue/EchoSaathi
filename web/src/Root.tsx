import { useEffect, useState } from "react";
import { api } from "./api";
import App from "./App";
import { useAuth } from "./auth";
import { useI18n } from "./i18n";
import { Dashboard } from "./pages/Dashboard";
import { Settings } from "./pages/Settings";
import { SignIn } from "./pages/SignIn";
import { useRoute } from "./router";

/**
 * Decides what this visitor may see. The call stays mounted underneath the
 * dashboard and settings, because looking something up must not hang up on anyone.
 */
export function Root() {
  const { state, retry } = useAuth();
  const { m } = useI18n();
  const route = useRoute();

  switch (state.status) {
    case "loading":
      return <Notice text={m.account.loading} />;
    case "unreachable":
      return <Notice text={m.account.unreachable} action={m.notices.tryAgain} onAction={retry} />;
    case "signedOut":
      return <SignIn registrationOpen={state.registrationOpen} expired={state.expired} />;
    case "local":
      return <App user={null} getTicket={null} />;
    case "signedIn": {
      const covered = route.page !== "call";
      return (
        // The key gives a different user a new screen, never the last one's call.
        <div key={state.user.id}>
          <div inert={covered}>
            <App user={state.user} getTicket={api.ticket} />
          </div>
          {route.page === "dashboard" && <Dashboard user={state.user} id={route.id} />}
          {route.page === "settings" && <Settings user={state.user} />}
        </div>
      );
    }
  }
}

function Notice({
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
    <div className="screen sheet items-center justify-center p-6" role="status">
      {(waited || action) && <p className="talk-note">{text}</p>}
      {action && (
        <button type="button" className="btn-primary" onClick={onAction}>
          {action}
        </button>
      )}
    </div>
  );
}
