import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AuthProvider } from "../auth";
import { I18nProvider } from "../i18n";
import { en } from "../i18n/en";
import { hi } from "../i18n/hi";
import { Root } from "../Root";
import { ThemeProvider } from "../theme";
import { FakeSocket, stubSocket } from "./socket";

/** Transcript translation in the live call (phase 5), against a fake server. */

const user = {
  id: "u1",
  email: "asha@example.com",
  role: "user",
  save_history: false,
  created_at: "2026-01-01T00:00:00Z",
};
const session = { access_token: "a", expires_in: 900, user };
let routes: Record<string, [number, unknown?]>;

beforeEach(() => {
  stubSocket();
  localStorage.clear();
  routes = {
    "GET /api/config": [200, { auth_required: true, registration_open: true }],
    "POST /api/auth/refresh": [200, session],
    "POST /api/ws-ticket": [200, { ticket: "t" }],
  };
  vi.stubGlobal("fetch", async (path: string, init: { method: string }) => {
    const [status, body] = routes[`${init.method} ${path.split("?")[0]}`] ?? [404, {}];
    return new Response(JSON.stringify(body), { status });
  });
  location.hash = "";
});
afterEach(cleanup);

const HI = "कल 10 बजे आइए";
const EN = "Come tomorrow at 10";
const offered = { available: true, enabled: false, target: null, languages: ["en", "hi"] };
const hello = {
  type: "hello",
  mic: true,
  mode: "server",
  voice: "default",
  phone_line: false,
  translation: offered,
};

async function openCall(greeting: object = hello) {
  render(
    <ThemeProvider>
      <I18nProvider>
        <AuthProvider>
          <Root />
        </AuthProvider>
      </I18nProvider>
    </ThemeProvider>,
  );
  const actor = userEvent.setup();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  act(() => FakeSocket.last.open());
  act(() => FakeSocket.last.receive(greeting));
  return actor;
}

const server = (message: object) => act(() => FakeSocket.last.receive(message));
const sentTranslation = () =>
  FakeSocket.all.flatMap((s) => s.sent).filter((m) => (m as { type?: string }).type === "set_translation");
const said = (id: number, text = HI, lang = "hi-IN") =>
  server({ type: "transcript", id, text, lang, latency_ms: 90 });
const result = (line_id: number, extra: object = {}) =>
  server({
    type: "translation",
    line_id,
    status: "ok",
    text: EN,
    source_lang: "hi",
    target_lang: "en",
    cached: false,
    reason: null,
    ...extra,
  });

/** Opens the call options and turns translation on; the server agrees. */
async function turnOn(actor: ReturnType<typeof userEvent.setup>, target = "en") {
  await actor.click(screen.getByRole("button", { name: en.call.options }));
  await actor.click(screen.getByRole("switch", { name: new RegExp(en.translation.toggle) }));
  server({ type: "translation_state", enabled: true, target });
}

// --- language selection -------------------------------------------------------

test("nothing is offered when the server does not offer translation", async () => {
  const actor = await openCall({ ...hello, translation: undefined });
  await actor.click(screen.getByRole("button", { name: en.call.options }));
  expect(screen.queryByRole("switch", { name: new RegExp(en.translation.toggle) })).toBeNull();
  server({ ...hello, translation: { ...offered, available: false, languages: [] } });
  expect(screen.queryByRole("switch", { name: new RegExp(en.translation.toggle) })).toBeNull();
});

test("it is off until the user turns it on, and only reviewed languages are shown", async () => {
  const actor = await openCall({ ...hello, translation: { ...offered, languages: ["en", "hi", "bn"] } });
  await actor.click(screen.getByRole("button", { name: en.call.options }));
  const toggle = screen.getByRole("switch", { name: new RegExp(en.translation.toggle) });
  expect((toggle as HTMLInputElement).checked).toBe(false);
  expect(sentTranslation()).toEqual([]);

  await actor.click(toggle);
  expect(sentTranslation()).toEqual([{ type: "set_translation", enabled: true, target: "en" }]);
  expect(screen.getByText(en.translation.waiting)).toBeTruthy();
  // Not on until the server says so.
  expect((toggle as HTMLInputElement).checked).toBe(false);

  server({ type: "translation_state", enabled: true, target: "en" });
  expect((toggle as HTMLInputElement).checked).toBe(true);
  const group = screen.getByRole("group", { name: en.translation.into });
  const options = within(group).getAllByRole("radio");
  expect(options.map((o) => (o as HTMLInputElement).value)).toEqual(["en", "hi"]); // no "bn"
  expect((within(group).getByRole("radio", { name: /English/ }) as HTMLInputElement).checked).toBe(
    true,
  );
  // The chosen language is shown in the call bar too.
  expect(screen.getAllByText(en.translation.on("English")).length).toBeGreaterThan(0);
});

test("choosing the same language again sends nothing; another one is sent once", async () => {
  const actor = await openCall();
  await turnOn(actor);
  const group = screen.getByRole("group", { name: en.translation.into });
  await actor.click(within(group).getByRole("radio", { name: /English/ }));
  expect(sentTranslation()).toHaveLength(1);
  await actor.click(within(group).getByRole("radio", { name: /हिंदी/ }));
  expect(sentTranslation().at(-1)).toEqual({ type: "set_translation", enabled: true, target: "hi" });
  expect(sentTranslation()).toHaveLength(2);
  expect(localStorage.getItem("divya.translationTarget")).toBe("hi"); // the language only
});

test("the interface language is the first choice of target", async () => {
  localStorage.setItem("divya.lang", "hi");
  const actor = await openCall();
  await actor.click(screen.getByRole("button", { name: hi.call.options }));
  await actor.click(screen.getByRole("switch", { name: new RegExp(hi.translation.toggle) }));
  expect(sentTranslation().at(-1)).toEqual({ type: "set_translation", enabled: true, target: "hi" });
});

test("turning it off is sent, and later results are not shown", async () => {
  const actor = await openCall();
  await turnOn(actor);
  said(1);
  await actor.click(screen.getByRole("switch", { name: new RegExp(en.translation.toggle) }));
  expect(sentTranslation().at(-1)).toEqual({ type: "set_translation", enabled: false, target: "en" });
  server({ type: "translation_state", enabled: false, target: null });
  result(1); // already under way when it was turned off
  expect(screen.queryByText(EN)).toBeNull();
  expect(screen.queryByText(en.translation.translating)).toBeNull();
  expect(screen.getByText(HI)).toBeTruthy();
});

// --- rendering --------------------------------------------------------------

test("the translation appears below the original, labelled, in order, without replacing it", async () => {
  const actor = await openCall();
  await turnOn(actor);
  await actor.keyboard("{Escape}");
  said(1);
  said(2, "आप कहाँ हैं");
  const pending = screen.getAllByText(en.translation.translating);
  expect(pending).toHaveLength(2);
  // Not announced while it waits: the log announces each line once, with its result.
  for (const element of pending) expect(element.closest("[aria-hidden='true']")).toBeTruthy();

  result(2, { text: "Where are you" });
  result(1);
  const log = screen.getByRole("log");
  const items = within(log).getAllByRole("listitem");
  expect(items[0].textContent).toContain(HI);
  expect(items[0].textContent).toContain(EN);
  expect(items[1].textContent).toContain("Where are you");
  // Original first, translation after it, both labelled.
  const text = items[0].textContent ?? "";
  expect(text.indexOf(en.translation.original)).toBeLessThan(text.indexOf(HI));
  expect(text.indexOf(HI)).toBeLessThan(text.indexOf(en.translation.label("English")));
  expect(screen.getByText(EN).getAttribute("lang")).toBe("en");
  expect(screen.getByText(HI).getAttribute("lang")).toBe("hi-IN");
  expect(screen.queryByText(en.translation.translating)).toBeNull();
});

test("each state has its own words, and no provider detail reaches the page", async () => {
  const actor = await openCall();
  await turnOn(actor);
  await actor.keyboard("{Escape}");
  const cases: [object, string | null][] = [
    [{ status: "skipped", text: null, reason: "busy" }, en.translation.busy],
    [{ status: "failed", text: null, reason: "timeout" }, en.translation.failed],
    [{ status: "failed", text: null, reason: "breaker_open" }, en.translation.failed],
    [{ status: "failed", text: null, reason: "provider" }, en.translation.failed],
    [{ status: "failed", text: null, reason: "invalid" }, en.translation.failed],
    [{ status: "skipped", text: null, reason: "unsupported" }, en.translation.unsupported],
    [{ status: "skipped", text: null, reason: "too_long" }, en.translation.skipped],
    [{ status: "skipped", text: null, reason: "unavailable" }, en.translation.skipped],
  ];
  cases.forEach(([extra], i) => {
    said(i + 1, `${HI} ${i}`);
    result(i + 1, extra);
  });
  const log = screen.getByRole("log");
  const items = within(log).getAllByRole("listitem");
  cases.forEach(([, words], i) => {
    expect(items[i].textContent).toContain(words);
  });
  for (const word of ["timeout", "breaker", "provider", "invalid", "too_long"])
    expect(log.textContent).not.toContain(word);
});

test("a line already in the chosen language shows nothing extra", async () => {
  const actor = await openCall();
  await turnOn(actor);
  await actor.keyboard("{Escape}");
  said(1, EN, "en-IN");
  result(1, { status: "skipped", text: null, reason: "same_language", source_lang: "en" });
  const item = within(screen.getByRole("log")).getAllByRole("listitem")[0];
  expect(item.textContent).not.toContain(en.translation.original);
  expect(item.textContent).not.toContain(en.translation.skipped);
  expect(item.textContent).not.toContain(en.translation.translating);
});

// --- late and mismatched results -------------------------------------------

test("a result for another language, line or call is never attached", async () => {
  const actor = await openCall();
  await turnOn(actor);
  said(1);
  // The user switches to Hindi while line 1 is being translated into English.
  const group = screen.getByRole("group", { name: en.translation.into });
  await actor.click(within(group).getByRole("radio", { name: /हिंदी/ }));
  expect(screen.queryByText(en.translation.translating)).toBeNull(); // cancelled here too
  server({ type: "translation_state", enabled: true, target: "hi" });
  result(1); // the old English result, late
  expect(screen.queryByText(EN)).toBeNull();

  said(2, EN, "en-IN");
  result(2, { text: HI, target_lang: "en" }); // wrong language for this line
  expect(within(screen.getByRole("log")).getAllByRole("listitem")[1].textContent).not.toContain(
    en.translation.label("English"),
  );
  result(2, { text: "कल 10 बजे", source_lang: "en", target_lang: "hi" });
  expect(screen.getByText("कल 10 बजे").getAttribute("lang")).toBe("hi");

  result(99); // no such line
  await actor.keyboard("{Escape}");
  await actor.click(screen.getByRole("button", { name: en.call.end }));
  server({ type: "summary", who: "", agreed: "", next: "", turns: 2, duration_s: 5 });
  await actor.click(screen.getByRole("button", { name: en.call.new }));
  said(3);
  result(2, { text: "Late", source_lang: "en", target_lang: "hi" }); // from the old call
  expect(screen.queryByText("Late")).toBeNull();
});

test("after a reconnect the choice is asked for again once, and old ids do not collide", async () => {
  const actor = await openCall();
  await turnOn(actor);
  await actor.keyboard("{Escape}");
  said(1);
  act(() => FakeSocket.last.close(1006));
  await waitFor(() => expect(FakeSocket.all).toHaveLength(2), { timeout: 3000 });
  act(() => FakeSocket.last.open());
  server(hello);
  // The page asks again; the server has forgotten.
  expect(FakeSocket.last.sent).toContainEqual({
    type: "set_translation",
    enabled: true,
    target: "en",
  });
  expect(FakeSocket.last.sent.filter((m) => (m as { type: string }).type === "set_translation")).toHaveLength(1);
  // Line 1's result can never come now.
  expect(within(screen.getByRole("log")).getAllByRole("listitem")[0].textContent).toContain(
    en.translation.failed,
  );
  server({ type: "translation_state", enabled: true, target: "en" });
  said(1, "नई बात"); // the new connection's line 1
  result(1, { text: "Something new" });
  const items = within(screen.getByRole("log")).getAllByRole("listitem");
  expect(items[0].textContent).not.toContain("Something new");
  expect(items.at(-1)?.textContent).toContain("Something new");
});

test("a refusal turns the switch off with a plain sentence, and the call goes on", async () => {
  const actor = await openCall();
  await actor.click(screen.getByRole("button", { name: en.call.options }));
  await actor.click(screen.getByRole("switch", { name: new RegExp(en.translation.toggle) }));
  server({ type: "error", code: "translation_unavailable", message: "internal detail" });
  server({ type: "translation_state", enabled: false, target: null });
  expect(screen.getByRole("alert").textContent).toBe(en.notices.translationOff);
  expect(document.body.textContent).not.toContain("internal detail");
  expect(
    (screen.getByRole("switch", { name: new RegExp(en.translation.toggle) }) as HTMLInputElement)
      .checked,
  ).toBe(false);
  expect(screen.getByText(en.status.ready)).toBeTruthy(); // not an error state
  // A reconnect does not ask again for something the server refused.
  act(() => FakeSocket.last.close(1006));
  await waitFor(() => expect(FakeSocket.all).toHaveLength(2), { timeout: 3000 });
  act(() => FakeSocket.last.open());
  server(hello);
  expect(FakeSocket.last.sent.some((m) => (m as { type: string }).type === "set_translation")).toBe(
    false,
  );
});

// --- the call is unchanged ----------------------------------------------------

test("an older server: transcripts without ids, no translation field, nothing changes", async () => {
  await openCall({ ...hello, translation: undefined });
  server({ type: "transcript", text: HI, lang: "hi-IN", latency_ms: 80 });
  expect(screen.getByText(HI)).toBeTruthy();
  expect(screen.queryByText(en.translation.original)).toBeNull();
  expect(screen.queryByText(en.translation.translating)).toBeNull();
  expect(sentTranslation()).toEqual([]);
});

test("suggestions and replies work while a translation waits", async () => {
  const actor = await openCall();
  await turnOn(actor);
  await actor.keyboard("{Escape}");
  said(1);
  server({ type: "suggest", chips: ["हाँ, आऊँगा", "दोहराइए", "धीरे बोलिए"], lang: "hi-IN" });
  await actor.click(screen.getByRole("button", { name: "हाँ, आऊँगा" }));
  expect(FakeSocket.last.sent).toContainEqual(
    expect.objectContaining({ type: "reply", text: "हाँ, आऊँगा" }),
  );
  expect(screen.getByText(en.translation.translating)).toBeTruthy();
  result(1);
  expect(screen.getByText(EN)).toBeTruthy();
});

test("nothing said is written to the browser console", async () => {
  const spies = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
    vi.spyOn(console, level).mockImplementation(() => {}),
  );
  const actor = await openCall();
  await turnOn(actor);
  said(1);
  result(1);
  server({ type: "error", code: "unsupported_language", message: "x" });
  const written = JSON.stringify(spies.flatMap((spy) => spy.mock.calls));
  expect(written).not.toContain(HI);
  expect(written).not.toContain(EN);
  for (const spy of spies) spy.mockRestore();
});

test("the switch and choices work from the keyboard alone", async () => {
  const actor = await openCall();
  const options = screen.getByRole("button", { name: en.call.options });
  options.focus();
  await actor.keyboard("{Enter}");
  const toggle = screen.getByRole("switch", { name: new RegExp(en.translation.toggle) });
  toggle.focus();
  await actor.keyboard(" ");
  expect(sentTranslation()).toHaveLength(1);
  server({ type: "translation_state", enabled: true, target: "en" });
  const english = screen.getByRole("radio", { name: /English/ });
  english.focus();
  await actor.keyboard("{ArrowDown}");
  expect(sentTranslation().at(-1)).toEqual({ type: "set_translation", enabled: true, target: "hi" });
  // The machine-translation warning is part of the switch's name.
  expect(toggle.closest("label")?.textContent).toContain(en.translation.caption);
});

test("a saved conversation shows a kept translation below its original", async () => {
  routes["GET /api/conversations/c1"] = [
    200,
    {
      id: "c1",
      channel: "talk",
      started_at: "2026-12-21T10:00:00Z",
      ended_at: "2026-12-21T10:01:00Z",
      turns: 2,
      summary: null,
      messages: [
        { speaker: "caller", text: HI, lang: "hi-IN", translation: EN, translation_lang: "en" },
        { speaker: "caller", text: "Thanks", lang: "en-IN" },
      ],
    },
  ];
  location.hash = "#/dashboard/c1";
  await openCall();
  const original = await screen.findByText(HI);
  const item = original.closest("li") as HTMLElement;
  expect(item.textContent).toContain(en.translation.original);
  expect(within(item).getByText(EN).getAttribute("lang")).toBe("en");
  expect(item.textContent).toContain(en.translation.label("English"));
  const plain = screen.getByText("Thanks").closest("li") as HTMLElement;
  expect(plain.textContent).not.toContain(en.translation.original);
});
