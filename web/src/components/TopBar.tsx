import { useState } from "react";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";
import type { Route } from "../router";
import { Brand } from "./Brand";
import { LanguageMenu, ThemeMenu } from "./Preferences";
import { Icon, type IconName } from "./ui/Icon";
import { Notice } from "./ui/Notice";
import { Popover } from "./ui/Popover";

type PageName = Route["page"];

/** Brand, pages and menus. It stays in place while the page below it changes. */
export function TopBar({
  user,
  page,
  live,
  onHelp,
}: {
  /** Null when the server runs without accounts, where the call is the only page. */
  user: User | null;
  page: PageName;
  /** A call is in progress, perhaps behind another page. */
  live: boolean;
  onHelp: () => void;
}) {
  const { m } = useI18n();
  const links: { page: PageName; href: string; icon: IconName; text: string }[] = [
    { page: "call", href: "#/", icon: "mic", text: m.nav.call },
    { page: "dashboard", href: "#/dashboard", icon: "list", text: m.history.title },
    { page: "settings", href: "#/settings", icon: "sliders", text: m.settings.title },
  ];
  // Only a convenience: the server refuses metrics to everyone but administrators.
  if (user?.role === "admin")
    links.push({ page: "metrics", href: "#/metrics", icon: "chart", text: m.nav.metrics });
  return (
    <header className="shell-header">
      <button
        type="button"
        className="btn skip"
        onClick={() => document.querySelector<HTMLElement>("main:not([inert])")?.focus()}
      >
        {m.actions.skip}
      </button>
      <Brand />
      {user && (
        <nav className="nav" aria-label={m.nav.label}>
          {links.map((link) => (
            <a
              key={link.page}
              className="nav-link"
              href={link.href}
              aria-current={page === link.page ? "page" : undefined}
            >
              <Icon name={link.icon} />
              <span>
                {link.text}
                {link.page === "call" && live && page !== "call" && (
                  <>
                    <i className="nav-live" aria-hidden="true" />
                    <span className="sr-only"> ({m.nav.live})</span>
                  </>
                )}
              </span>
            </a>
          ))}
        </nav>
      )}
      <div className="tools">
        <LanguageMenu />
        <ThemeMenu />
        {user ? (
          <AccountMenu user={user} page={page} onHelp={onHelp} />
        ) : (
          <button
            type="button"
            className="btn-icon"
            aria-label={m.header.help}
            title={m.header.help}
            onClick={onHelp}
          >
            <Icon name="help" />
          </button>
        )}
      </div>
    </header>
  );
}

function AccountMenu({
  user,
  page,
  onHelp,
}: {
  user: User;
  page: PageName;
  onHelp: () => void;
}) {
  const { m } = useI18n();
  const { signedOut } = useAuth();
  const [failed, setFailed] = useState(false);

  const signOut = async () => {
    setFailed(false);
    try {
      await api.signOut();
      signedOut();
    } catch {
      // Still signed in on the server, so the page must not claim otherwise.
      setFailed(true);
    }
  };

  return (
    <Popover
      label={`${m.account.menu}: ${user.email}`}
      trigger={
        <span className="avatar" aria-hidden="true">
          {user.email[0]}
        </span>
      }
    >
      {(close) => (
        <>
          <p className="account-who">{user.email}</p>
          <a
            className="option"
            href="#/dashboard"
            aria-current={page === "dashboard" ? "page" : undefined}
            onClick={close}
          >
            <Icon name="list" />
            {m.history.title}
          </a>
          <a
            className="option"
            href="#/settings"
            aria-current={page === "settings" ? "page" : undefined}
            onClick={close}
          >
            <Icon name="sliders" />
            {m.settings.title}
          </a>
          {user.role === "admin" && (
            <a
              className="option"
              href="#/metrics"
              aria-current={page === "metrics" ? "page" : undefined}
              onClick={close}
            >
              <Icon name="chart" />
              {m.nav.metrics}
            </a>
          )}
          <button
            type="button"
            className="option"
            onClick={() => {
              close();
              onHelp();
            }}
          >
            <Icon name="help" />
            {m.header.help}
          </button>
          <button type="button" className="option" onClick={signOut}>
            <Icon name="signOut" />
            {m.account.signOut}
          </button>
          {failed && <Notice tone="problem">{m.errors.unknown}</Notice>}
        </>
      )}
    </Popover>
  );
}
