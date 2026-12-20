import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AuthProvider } from "../auth";
import { I18nProvider } from "../i18n";
import { bn } from "../i18n/bn";
import { en } from "../i18n/en";
import { hi } from "../i18n/hi";
import { mr } from "../i18n/mr";
import { Root } from "../Root";
import { parseRoute } from "../router";
import { Talk, TalkError } from "../talk";
import { ThemeProvider } from "../theme";
import { FakeSocket, stubSocket } from "./socket";

const user = {
  id: "u1",
  email: "asha@example.com",
  role: "user",
  save_history: false,
  created_at: "2026-01-01T00:00:00Z",
};
const session = { access_token: "a", expires_in: 900, user };
type Answer = [status: number, body?: unknown];
let routes: Record<string, Answer>;
let requests: string[];

beforeEach(() => {
  stubSocket();
  requests = [];
  routes = {
    "GET /api/config": [200, { auth_required: true, registration_open: true }],
    "POST /api/auth/refresh": [200, session],
    "POST /api/ws-ticket": [200, { ticket: "t" }],
  };
  vi.stubGlobal("fetch", async (path: string, init: { method: string }) => {
    const key = `${init.method} ${path.split("?")[0]}`;
    requests.push(key);
    const [status, body] = routes[key] ?? [404, { error: { code: "not_found" } }];
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  });
  location.hash = "";
});
afterEach(cleanup);

function open() {
  render(
    <ThemeProvider>
      <I18nProvider>
        <AuthProvider>
          <Root />
        </AuthProvider>
      </I18nProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

const hello = { type: "hello", mic: true, mode: "server", voice: "default", phone_line: false };

async function openCall(extra: object = {}) {
  const actor = open();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  act(() => FakeSocket.last.open());
  act(() => FakeSocket.last.receive({ ...hello, ...extra }));
  return actor;
}

test("a visitor without a session signs in and reaches the call", async () => {
  routes["POST /api/auth/refresh"] = [401, { error: { code: "not_signed_in" } }];
  routes["POST /api/auth/login"] = [401, { error: { code: "invalid_credentials" } }];
  const actor = open();
  await actor.type(await screen.findByLabelText(en.account.email), "asha@example.com");
  await actor.type(screen.getByLabelText(en.account.password), "a long password");
  expect(FakeSocket.all).toHaveLength(0);

  await actor.click(screen.getByRole("button", { name: en.account.signIn }));
  expect((await screen.findByRole("alert")).textContent).toBe(en.errors.invalid_credentials);

  routes["POST /api/auth/login"] = [200, session];
  await actor.click(screen.getByRole("button", { name: en.account.signIn }));
  expect(await screen.findByLabelText(en.composer.aria)).toBeTruthy();
});

test("registration checks the form before asking the server", async () => {
  routes["POST /api/auth/refresh"] = [401, { error: { code: "not_signed_in" } }];
  const actor = open();
  await actor.click(await screen.findByRole("button", { name: en.account.needAccount }));
  await actor.type(screen.getByLabelText(en.account.email), "asha@example.com");
  await actor.type(screen.getByLabelText(en.account.password), "short");
  await actor.click(screen.getByRole("button", { name: en.account.register }));
  expect(screen.getByRole("alert").textContent).toBe(en.errors.short_password);
  expect(requests).not.toContain("POST /api/auth/register");
});

test("an unreachable server offers a retry", async () => {
  routes["GET /api/config"] = [503, {}];
  const actor = open();
  const retry = await screen.findByRole("button", { name: en.notices.tryAgain });
  routes["GET /api/config"] = [200, { auth_required: false, registration_open: false }];
  await actor.click(retry);
  expect(await screen.findByLabelText(en.composer.aria)).toBeTruthy();
  expect(requests).not.toContain("POST /api/ws-ticket");
});

test("a reply is shown at once, and kept as a draft when it cannot be sent", async () => {
  const actor = await openCall();
  const box = screen.getByLabelText<HTMLInputElement>(en.composer.aria);
  await actor.type(box, "On my way{Enter}");
  expect(screen.getByText("On my way")).toBeTruthy();
  expect(FakeSocket.last.sent.at(-1)).toMatchObject({ type: "reply", text: "On my way" });

  act(() => FakeSocket.last.close(1006));
  await actor.type(box, "Wait{Enter}");
  expect(box.value).toBe("Wait");
  expect(screen.getByRole("alert").textContent).toContain(en.notices.notSent);
});

test("an interrupted recogniser is announced, then cleared or retried", async () => {
  const actor = await openCall();
  act(() => FakeSocket.last.receive({ type: "stt", state: "reconnecting" }));
  expect(screen.getByRole("alert").textContent).toContain(en.notices.speechLost);
  act(() => FakeSocket.last.receive({ type: "stt", state: "ready" }));
  expect(screen.queryByRole("alert")).toBeNull();
  act(() => FakeSocket.last.receive({ type: "stt", state: "failed" }));
  await actor.click(screen.getByRole("button", { name: en.notices.tryAgain }));
  expect(FakeSocket.last.sent.at(-1)).toEqual({ type: "start_capture" });
});

test("the cloned voice is offered only when the server has one", async () => {
  await openCall();
  expect(screen.queryByRole("switch", { name: /voice/i })).toBeNull();
  act(() => FakeSocket.last.receive({ ...hello, cloned_voice_available: true }));
  expect(screen.getByRole("switch", { name: /voice/i })).toBeTruthy();
});

test("a blocked microphone is explained and can be retried", async () => {
  const start = vi.spyOn(Talk, "start").mockRejectedValue(new TalkError("denied"));
  vi.stubGlobal("isSecureContext", true);
  const actor = await openCall({ mode: "talk" });
  await actor.click(screen.getByRole("button", { name: en.talk.start }));
  expect((await screen.findByRole("alert")).textContent).toBe(en.talk.denied);

  const engine = { stop: vi.fn(), setMuted: vi.fn(), play: vi.fn(), playing: false };
  start.mockResolvedValue(engine as unknown as Talk);
  await actor.click(screen.getByRole("button", { name: en.notices.tryAgain }));
  await waitFor(() => expect(FakeSocket.last.sent).toContainEqual({ type: "start_capture" }));
  act(() => FakeSocket.last.receive({ type: "capture", state: "error" }));
  expect(engine.stop).toHaveBeenCalled();
  expect(screen.getByRole("alert").textContent).toBe(en.talk.failed);
});

test("a phone call can be answered from talk mode without this phone's microphone", async () => {
  await openCall({ mode: "talk" });
  expect(screen.queryByLabelText(en.composer.aria)).toBeNull();
  act(() => FakeSocket.last.receive({ type: "carrier", state: "live", from: "••••5678" }));
  expect(screen.getByLabelText(en.composer.aria)).toBeTruthy();
});

test("history opens over the call without hanging up", async () => {
  const talk = { id: "c1", channel: "talk", started_at: "2026-01-01T10:00:00Z", turns: 2 };
  const summary = { who: "Clinic", agreed: "Ten", next: "Yes" };
  routes["GET /api/conversations"] = [200, { items: [{ ...talk, summary }], total: 1 }];
  routes["GET /api/phone-calls"] = [200, { items: [], total: 0 }];
  const actor = await openCall();
  await actor.click(screen.getByRole("button", { name: /asha@example.com/ }));
  await actor.click(screen.getByRole("link", { name: en.history.title }));
  expect(await screen.findByText("Clinic")).toBeTruthy();
  expect(screen.getByText(en.history.off, { exact: false })).toBeTruthy();
  expect(FakeSocket.all).toHaveLength(1);
  expect(FakeSocket.last.readyState).toBe(FakeSocket.OPEN);
});

test("saving history is a setting, and signing out leaves the call", async () => {
  location.hash = "#/settings";
  routes["PATCH /api/me"] = [200, { ...user, save_history: true }];
  routes["POST /api/auth/logout-all"] = [204];
  const actor = await openCall();
  const toggle = screen.getByRole<HTMLInputElement>("switch", { name: en.settings.saveHistory });
  await actor.click(toggle);
  await waitFor(() => expect(toggle.checked).toBe(true));
  await actor.click(screen.getByRole("button", { name: en.settings.signOutAll }));
  expect(await screen.findByLabelText(en.account.email)).toBeTruthy();
  expect(FakeSocket.last.readyState).toBe(FakeSocket.CLOSED);
});

test("every language has every sentence", () => {
  const keys = (value: unknown, path = ""): string[] =>
    value !== null && typeof value === "object"
      ? Object.entries(value).flatMap(([key, inner]) => keys(inner, `${path}.${key}`))
      : [path];
  for (const locale of [hi, bn, mr]) expect(keys(locale).sort()).toEqual(keys(en).sort());
});

test("unknown addresses show the call", () => {
  expect(parseRoute("#/dashboard/abc")).toEqual({ page: "dashboard", id: "abc" });
  expect(parseRoute("#/history/abc")).toEqual({ page: "dashboard", id: "abc" });
  expect(parseRoute("#/anything")).toEqual({ page: "call" });
  expect(parseRoute("")).toEqual({ page: "call" });
});
