import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

/** What a screen reader adds after a field's name: its hint and error. */
const describedBy = (field: HTMLElement) =>
  (field.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .map((id) => document.getElementById(id)?.textContent)
    .join(" ");

const fakeEngine = () => ({
  stop: vi.fn(),
  setMuted: vi.fn(),
  setPaused: vi.fn(),
  play: vi.fn(),
  playing: false,
  level: 0,
});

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
  expect(describedBy(screen.getByLabelText(en.account.password))).toBe(en.errors.short_password);
  expect(document.activeElement).toBe(screen.getByLabelText(en.account.password));
  expect(requests).not.toContain("POST /api/auth/register");

  // An answer about one field belongs beside it; the password is not typed again.
  routes["POST /api/auth/register"] = [409, { error: { code: "email_taken" } }];
  await actor.type(screen.getByLabelText(en.account.password), " but longer");
  await actor.click(screen.getByRole("button", { name: en.account.register }));
  const email = screen.getByLabelText(en.account.email);
  await waitFor(() => expect(describedBy(email)).toBe(en.errors.email_taken));
  expect(email.getAttribute("aria-invalid")).toBe("true");
  await actor.type(email, "x");
  expect(email.getAttribute("aria-invalid")).toBeNull();
});

test("an empty sign-in form says what is missing, and the password can be shown", async () => {
  routes["POST /api/auth/refresh"] = [401, { error: { code: "not_signed_in" } }];
  const actor = open();
  await actor.click(await screen.findByRole("button", { name: en.account.signIn }));
  const email = screen.getByLabelText(en.account.email);
  const password = screen.getByLabelText<HTMLInputElement>(en.account.password);
  expect(describedBy(email)).toBe(en.errors.missing_email);
  expect(describedBy(password)).toBe(en.errors.missing_password);
  expect(document.activeElement).toBe(email);
  expect(requests).not.toContain("POST /api/auth/login");
  expect(document.title).toContain(en.account.signIn);

  expect(password.type).toBe("password");
  await actor.click(screen.getByRole("button", { name: en.account.reveal }));
  expect(password.type).toBe("text");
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
  const actor = await openCall();
  await actor.click(screen.getByRole("button", { name: en.call.options }));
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

  const engine = fakeEngine();
  start.mockResolvedValue(engine as unknown as Talk);
  await actor.click(screen.getByRole("button", { name: en.notices.tryAgain }));
  await waitFor(() => expect(FakeSocket.last.sent).toContainEqual({ type: "start_capture" }));
  act(() => FakeSocket.last.receive({ type: "capture", state: "error" }));
  expect(engine.stop).toHaveBeenCalled();
  expect(screen.getByRole("alert").textContent).toBe(en.talk.failed);
});

test("the microphone says what it is doing, and can be paused", async () => {
  const engine = fakeEngine();
  vi.spyOn(Talk, "start").mockResolvedValue(engine as unknown as Talk);
  vi.stubGlobal("isSecureContext", true);
  const actor = await openCall({ mode: "talk" });
  expect(screen.getByText(en.mic.off)).toBeTruthy();
  const button = screen.getByRole("button", { name: en.talk.start });
  await actor.click(button);
  await waitFor(() => expect(FakeSocket.last.sent).toContainEqual({ type: "start_capture" }));
  act(() => FakeSocket.last.receive({ type: "capture", state: "ready" }));
  expect(screen.getByText(en.mic.on)).toBeTruthy();
  expect(button.textContent).toBe(en.mic.pause);
  expect(document.activeElement).toBe(button); // one button, so focus is not lost

  await actor.click(button);
  expect(engine.setPaused).toHaveBeenLastCalledWith(true);
  expect(screen.getByText(en.mic.paused)).toBeTruthy();
  await actor.click(button);
  expect(engine.setPaused).toHaveBeenLastCalledWith(false);

  act(() => FakeSocket.last.receive({ type: "status", state: "speaking" }));
  expect(screen.getByText(en.mic.replying)).toBeTruthy();
  act(() => FakeSocket.last.receive({ type: "status", state: "listening" }));
  expect(screen.getByText(en.mic.on)).toBeTruthy();
});

test("each reply shows whether it was spoken, and a failed one can be said again", async () => {
  const actor = await openCall();
  act(() => FakeSocket.last.receive({ type: "suggest", chips: ["Yes", "Later"], lang: "en-IN" }));
  expect(screen.getByRole("heading", { name: en.call.suggested })).toBeTruthy();
  const box = screen.getByLabelText<HTMLInputElement>(en.composer.aria);
  await actor.type(box, "half a thou");
  await actor.click(screen.getByRole("button", { name: "Yes" }));
  expect(box.value).toBe("half a thou"); // a tapped reply keeps the draft
  await actor.click(screen.getByRole("button", { name: "Later" }));
  expect(screen.getAllByText(en.call.waiting)).toHaveLength(2);

  act(() => FakeSocket.last.receive({ type: "status", state: "speaking" }));
  expect(screen.getAllByText(en.call.waiting)).toHaveLength(1);
  act(() => FakeSocket.last.receive({ type: "speak", text: "Yes", ttfa_ms: 1, cached: false }));
  act(() => FakeSocket.last.receive({ type: "error", code: "tts_failed", message: "no" }));
  expect(screen.queryByText(en.call.waiting)).toBeNull();
  expect(screen.getAllByText(en.call.failed)).toHaveLength(1);
  act(() => FakeSocket.last.receive({ type: "status", state: "listening" }));

  await actor.click(screen.getByRole("button", { name: en.call.again }));
  expect(FakeSocket.last.sent.at(-1)).toMatchObject({ type: "reply", text: "Later" });
  expect(screen.queryByText(en.call.failed)).toBeNull();
  expect(screen.getByText(en.call.waiting)).toBeTruthy();
});

test("a lost connection is announced, and leaves a mark in the conversation", async () => {
  const actor = await openCall();
  const transcript = { type: "transcript", text: "Come at ten", lang: "en-IN", latency_ms: 300 };
  act(() => FakeSocket.last.receive(transcript));
  expect(screen.getByText(`${en.history.caller} – English`)).toBeTruthy();
  await actor.type(screen.getByLabelText(en.composer.aria), "Yes{Enter}");

  act(() => FakeSocket.last.close(1006));
  expect(screen.getByRole("alert").textContent).toBe(en.call.lost);
  expect(screen.getByText(en.status.reconnecting)).toBeTruthy();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(2), { timeout: 3000 });
  act(() => FakeSocket.last.open());
  act(() => FakeSocket.last.receive(hello));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText(en.call.gap)).toBeTruthy();
  expect(screen.getByText(en.call.unsure)).toBeTruthy(); // nobody can know
  expect(screen.getByText("Come at ten")).toBeTruthy();
});

test("the newest words stay in view until the reader scrolls up", async () => {
  const actor = await openCall();
  const say = (text: string) =>
    act(() => FakeSocket.last.receive({ type: "transcript", text, lang: "en", latency_ms: 1 }));
  say("one");
  const log = screen.getByRole("log");
  Object.defineProperties(log, {
    scrollHeight: { value: 1000, configurable: true },
    clientHeight: { value: 200 },
  });
  say("two");
  expect(log.scrollTop).toBe(1000);

  log.scrollTop = 100;
  fireEvent.scroll(log);
  say("three");
  expect(log.scrollTop).toBe(100);
  await actor.click(screen.getByRole("button", { name: en.call.latest }));
  expect(log.scrollTop).toBe(1000);
  expect(screen.queryByRole("button", { name: en.call.latest })).toBeNull();
});

test("ending a call moves to its summary, and a new call starts clean", async () => {
  const actor = await openCall();
  expect(screen.queryByRole("button", { name: en.call.end })).toBeNull(); // nothing to end yet
  act(() =>
    FakeSocket.last.receive({ type: "transcript", text: "Hello", lang: "en", latency_ms: 1 }),
  );
  await actor.click(screen.getByRole("button", { name: en.call.end }));
  expect(FakeSocket.last.sent.at(-1)).toEqual({ type: "end_call", lang: "en" });
  expect(document.activeElement?.textContent).toBe(en.summary.endedTitle);
  const summary = { who: "Clinic", agreed: "Ten", next: "Yes", turns: 1, duration_s: 94 };
  act(() => FakeSocket.last.receive({ type: "summary", ...summary }));
  expect(screen.getByRole("heading", { name: "Clinic" })).toBeTruthy();
  expect(screen.getByText("1 min 34 sec")).toBeTruthy();
  await actor.click(screen.getByRole("button", { name: en.call.new }));
  expect(screen.getByRole("heading", { name: en.empty.title })).toBeTruthy();
  expect(document.activeElement).toBe(screen.getByRole("main"));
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
  await actor.keyboard("{Escape}");
  expect(document.activeElement).toBe(screen.getByRole("button", { name: /asha@example.com/ }));
  await actor.click(screen.getByRole("link", { name: en.history.title }));
  expect(await screen.findByText("Clinic")).toBeTruthy();
  expect(screen.getByText(en.history.off, { exact: false })).toBeTruthy();
  expect(FakeSocket.all).toHaveLength(1);
  expect(FakeSocket.last.readyState).toBe(FakeSocket.OPEN);
  expect(document.title).toBe("Dashboard – EchoSaathi");
  expect(document.querySelectorAll("main:not([inert])")).toHaveLength(1);

  // A conversation that goes on behind the page is visible from it.
  const call = () => screen.getByRole("link", { name: new RegExp(en.nav.call) });
  expect(call().textContent).toBe(en.nav.call);
  act(() =>
    FakeSocket.last.receive({ type: "transcript", text: "Are you there?", lang: "en", latency_ms: 1 }),
  );
  expect(call().textContent).toContain(en.nav.live);
  await actor.click(call());
  await waitFor(() => expect(document.title).toContain(en.nav.call));
  expect(screen.getByText("Are you there?")).toBeTruthy();
});

test("the tour keeps focus inside and gives it back", async () => {
  routes["GET /api/config"] = [200, { auth_required: false, registration_open: false }];
  const actor = open();
  const help = await screen.findByRole("button", { name: en.header.help });
  expect(screen.queryByRole("navigation")).toBeNull(); // no accounts, so no other pages
  await actor.click(help);
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  await actor.click(screen.getByRole("button", { name: en.tour.next }));
  await actor.click(screen.getByRole("button", { name: en.tour.next }));
  expect(screen.getByRole("heading", { name: en.tour.steps[2].title })).toBeTruthy();
  await actor.click(screen.getByRole("button", { name: en.tour.start }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("language and theme can be changed in settings", async () => {
  location.hash = "#/settings";
  const actor = await openCall();
  const choose = async (name: string) => {
    const button = screen.getByRole("button", { name });
    await actor.click(button);
    expect(button.getAttribute("aria-pressed")).toBe("true");
  };
  await choose("Slate");
  expect(document.documentElement.dataset.theme).toBe("slate");
  await choose("हिंदी");
  expect(screen.getByRole("heading", { level: 1, name: hi.settings.title })).toBeTruthy();
  expect(document.documentElement.lang).toBe("hi");
  await choose("English");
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
