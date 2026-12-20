import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Conversation, User } from "../api";
import { I18nProvider } from "../i18n";
import { en } from "../i18n/en";
import { Dashboard, pageNumbers } from "../pages/Dashboard";
import { useRoute } from "../router";
import { ThemeProvider } from "../theme";

const user: User = {
  id: "u1",
  email: "asha@example.com",
  role: "user",
  save_history: true,
  created_at: "2026-01-01T00:00:00Z",
};

const talk = (n: number, who = `Person ${n}`): Conversation => ({
  id: `c${n}`,
  channel: "talk",
  started_at: "2026-03-10T09:00:00Z",
  ended_at: "2026-03-10T09:03:20Z",
  turns: 2,
  summary: { who, agreed: `Agreed ${n}`, next: `Next ${n}` },
});

let saved: Conversation[];
let calls: object[];
let searches: URLSearchParams[];
/** Replaces the normal answer, for a failure or a slow reply. */
let intercept: (method: string, url: URL) => Response | null | Promise<Response | null>;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const failure = (status: number, code: string) => json({ error: { code } }, status);

beforeEach(() => {
  saved = [];
  calls = [];
  searches = [];
  intercept = () => null;
  location.hash = "#/dashboard";
  vi.stubGlobal("fetch", async (path: string, init: { method: string }) => {
    const url = new URL(path, "http://test");
    const id = url.pathname.split("/")[3];
    if (url.pathname === "/api/conversations") searches.push(url.searchParams);
    const special = await intercept(init.method, url);
    if (special) return special;
    if (url.pathname === "/api/phone-calls") return json({ items: calls, total: calls.length });
    if (init.method === "DELETE") {
      saved = saved.filter((item) => item.id !== id);
      return new Response(null, { status: 204 });
    }
    if (id) {
      const found = saved.find((item) => item.id === id);
      const messages = [{ speaker: "caller", text: "Come at ten", lang: "en-IN" }];
      return found ? json({ ...found, messages }) : failure(404, "not_found");
    }
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    const limit = Number(url.searchParams.get("limit"));
    const offset = Number(url.searchParams.get("offset"));
    const matches = saved.filter((item) => item.summary?.who.toLowerCase().includes(q));
    const items = matches.slice(offset, offset + limit);
    return json({ items, total: matches.length, limit, offset });
  });
});
afterEach(cleanup);

function Page({ who }: { who: User }) {
  const route = useRoute();
  return route.page === "dashboard" ? <Dashboard user={who} id={route.id} /> : null;
}

function open(who = user) {
  render(
    <ThemeProvider>
      <I18nProvider>
        <Page who={who} />
      </I18nProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

const cards = () => screen.queryAllByRole("heading", { level: 3 }).map((h) => h.textContent);
const ready = (...names: string[]) => waitFor(() => expect(cards()).toEqual(names));
const status = () => screen.getByRole("status").textContent;
const confirmDelete = (actor: ReturnType<typeof userEvent.setup>) =>
  actor.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: en.history.delete }),
  );
const searchBox = () => screen.getByRole<HTMLInputElement>("searchbox", { name: en.history.search });

test("shows when, how long and what was agreed", async () => {
  saved = [talk(1, "Clinic")];
  open();
  expect(status()).toBe(en.account.loading);
  await ready("Clinic");
  const card = within(screen.getByRole("listitem"));
  expect(card.getByText("Agreed 1")).toBeTruthy();
  expect(card.getByText(/3 min/)).toBeTruthy();
  expect(card.getByText(/2026/).getAttribute("datetime")).toBe("2026-03-10T09:00:00Z");
  expect(status()).toBe("1 conversation");
});

test("says plainly whether conversations are being saved", async () => {
  open();
  expect(await screen.findByText(en.history.empty)).toBeTruthy();
  expect(screen.getByText(en.history.on)).toBeTruthy();
  cleanup();

  saved = [talk(1)];
  open({ ...user, save_history: false });
  expect(screen.getByText(en.history.off)).toBeTruthy();
  expect(screen.getByRole("link", { name: en.history.openSettings })).toBeTruthy();
  await ready("Person 1"); // what was saved earlier can still be read and deleted
  expect(screen.getByRole("button", { name: en.history.delete })).toBeTruthy();
});

test("search waits for a pause, shows matches and can be cleared", async () => {
  saved = [talk(1, "Clinic"), talk(2, "School")];
  const actor = open();
  await ready("Clinic", "School");
  await actor.type(searchBox(), "cli");
  await ready("Clinic");
  expect(searches.map((s) => s.get("q"))).toEqual([null, "cli"]);

  await actor.clear(searchBox());
  await actor.type(searchBox(), "zzz{Enter}");
  expect(await screen.findByText(en.history.noMatch)).toBeTruthy();
  expect(screen.queryByText(en.history.empty)).toBeNull();

  await actor.click(screen.getByRole("button", { name: en.history.clear }));
  await ready("Clinic", "School");
  expect(searchBox().value).toBe("");
  expect(document.activeElement).toBe(searchBox());
});

test("dates cover whole days in the user's time zone", async () => {
  open();
  await screen.findByText(en.history.empty);
  fireEvent.change(screen.getByLabelText(en.history.from), { target: { value: "2026-03-10" } });
  fireEvent.change(screen.getByLabelText(en.history.to), { target: { value: "2026-03-10" } });
  await waitFor(() => expect(searches.at(-1)?.get("to")).toBeTruthy());
  expect(searches.at(-1)?.get("from")).toBe(new Date(2026, 2, 10).toISOString());
  expect(searches.at(-1)?.get("to")).toBe(new Date(2026, 2, 11).toISOString());

  const asked = searches.length;
  fireEvent.change(screen.getByLabelText(en.history.from), { target: { value: "2026-03-12" } });
  expect(screen.getByRole("alert").textContent).toBe(en.history.badDates);
  expect(searches).toHaveLength(asked);
});

test("a date chosen while typing is not lost", async () => {
  const actor = open();
  await screen.findByText(en.history.empty);
  await actor.type(searchBox(), "cli");
  fireEvent.change(screen.getByLabelText(en.history.from), { target: { value: "2026-03-10" } });
  await new Promise((done) => setTimeout(done, 400)); // longer than the typing pause
  expect(searches.at(-1)?.get("q")).toBe("cli");
  expect(searches.at(-1)?.get("from")).toBeTruthy();
});

test("a slow earlier answer never replaces a later one", async () => {
  saved = [talk(1, "Clinic"), talk(2, "School")];
  const actor = open();
  await ready("Clinic", "School");
  let release = (_: Response) => {};
  intercept = (_, url) =>
    url.searchParams.get("q") === "cli"
      ? new Promise<Response>((resolve) => {
          release = resolve;
        })
      : null;
  await actor.type(searchBox(), "cli{Enter}");
  await actor.clear(searchBox());
  await actor.type(searchBox(), "school{Enter}");
  await ready("School");
  release(json({ items: [saved[0]], total: 1, limit: 10, offset: 0 }));
  await new Promise((done) => setTimeout(done, 20));
  expect(cards()).toEqual(["School"]);
});

test("a date shortcut fills in both dates", async () => {
  const actor = open();
  await screen.findByText(en.history.empty);
  expect(screen.getByText(en.history.emptyHint)).toBeTruthy();
  const week = screen.getByRole("button", { name: en.history.week });
  await actor.click(week);
  expect(week.getAttribute("aria-pressed")).toBe("true");
  await waitFor(() => expect(searches.at(-1)?.get("from")).toBeTruthy());
  const days =
    Date.parse(searches.at(-1)?.get("to") ?? "") - Date.parse(searches.at(-1)?.get("from") ?? "");
  expect(Math.round(days / 86_400_000)).toBe(7);
  expect(await screen.findByText(en.history.noMatch)).toBeTruthy();
});

test("page numbers show the ends and the neighbours", () => {
  expect(pageNumbers(0, 2)).toEqual([0, 1]);
  expect(pageNumbers(0, 9)).toEqual([0, 1, null, 8]);
  expect(pageNumbers(4, 9)).toEqual([0, null, 3, 4, 5, null, 8]);
  expect(pageNumbers(8, 9)).toEqual([0, null, 7, 8]);
});

test("loads one page at a time", async () => {
  saved = Array.from({ length: 12 }, (_, n) => talk(n));
  const actor = open();
  await waitFor(() => expect(cards()).toHaveLength(10));
  expect(screen.getByText("Page 1 of 2")).toBeTruthy();
  await actor.click(screen.getByRole("button", { name: en.history.previous }));
  expect(searches).toHaveLength(1); // there is no earlier page
  let release = () => {};
  intercept = () =>
    new Promise<null>((resolve) => {
      release = () => resolve(null);
    });
  await actor.click(screen.getByRole("button", { name: en.history.next }));
  expect(cards()).toHaveLength(10);
  expect(screen.getByText("Page 1 of 2")).toBeTruthy(); // until the next page arrives
  release();
  await ready("Person 10", "Person 11");
  expect(screen.getByText("Page 2 of 2")).toBeTruthy();
  expect(searches.at(-1)?.get("offset")).toBe("10");
});

test("deleting asks first, then updates the list", async () => {
  saved = [talk(1, "Clinic"), talk(2, "School")];
  const actor = open();
  await ready("Clinic", "School");
  const first = () => screen.getAllByRole("button", { name: en.history.delete })[0];
  await actor.click(first());
  const dialog = screen.getByRole("dialog", { name: en.history.confirmDelete });
  expect(document.activeElement?.textContent).toBe(en.actions.cancel); // the safe choice
  await actor.click(within(dialog).getByRole("button", { name: en.actions.cancel }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(saved).toHaveLength(2);

  await actor.click(first());
  await confirmDelete(actor);
  await ready("School");
  await waitFor(() => expect(status()).toBe(`${en.history.deleted} 1 conversation`));
  await waitFor(() => expect(document.activeElement?.textContent).toBe(en.history.saved));
});

test("deleting the last row of the last page goes back a page", async () => {
  saved = Array.from({ length: 11 }, (_, n) => talk(n));
  const actor = open();
  await waitFor(() => expect(cards()).toHaveLength(10));
  await actor.click(screen.getByRole("button", { name: en.history.next }));
  await ready("Person 10");
  await actor.click(screen.getByRole("button", { name: en.history.delete }));
  await confirmDelete(actor);
  await waitFor(() => expect(cards()).toHaveLength(10));
});

test("a failed deletion is reported and keeps the conversation", async () => {
  saved = [talk(1, "Clinic")];
  intercept = (method) => (method === "DELETE" ? failure(500, "internal_error") : null);
  const actor = open();
  await ready("Clinic");
  await actor.click(screen.getByRole("button", { name: en.history.delete }));
  await confirmDelete(actor);
  expect((await screen.findByRole("alert")).textContent).toBe(en.errors.unknown);
  expect(screen.getByRole("dialog")).toBeTruthy(); // still there, to try again or cancel
  expect(cards()).toEqual(["Clinic"]);
});

test("a failed list can be tried again", async () => {
  saved = [talk(1, "Clinic")];
  intercept = (_, url) =>
    url.pathname === "/api/conversations" ? failure(503, "internal_error") : null;
  const actor = open();
  const retry = await screen.findByRole("button", { name: en.notices.tryAgain });
  expect(screen.queryByText(en.history.empty)).toBeNull();
  intercept = () => null;
  await actor.click(retry);
  await ready("Clinic");
});

test("opens a conversation and returns to the same search", async () => {
  saved = [talk(1, "Clinic"), talk(2, "School")];
  const actor = open();
  await actor.type(searchBox(), "clinic{Enter}");
  await ready("Clinic");
  await actor.click(screen.getByRole("link", { name: "Clinic" }));
  expect(await screen.findByText("Come at ten")).toBeTruthy();
  expect(screen.getByText("Agreed 1")).toBeTruthy();
  expect(document.activeElement?.textContent).toBe(en.history.conversation);

  await actor.click(screen.getByRole("link", { name: new RegExp(en.history.back) }));
  await ready("Clinic");
  expect(searchBox().value).toBe("clinic");
});

test("deletes from the conversation itself, and explains one that is gone", async () => {
  saved = [talk(1, "Clinic")];
  location.hash = "#/dashboard/c1";
  const actor = open();
  await actor.click(await screen.findByRole("button", { name: en.history.delete }));
  await confirmDelete(actor);
  expect(await screen.findByText(en.history.empty)).toBeTruthy();

  location.hash = "#/dashboard/c1";
  expect((await screen.findByText(en.errors.not_found)).textContent).toBeTruthy();
});

test("phone calls are listed with a masked number", async () => {
  calls = [
    {
      id: "p1",
      caller_masked: "••••5678",
      started_at: "2026-03-10T09:00:00Z",
      ended_at: "2026-03-10T10:05:00Z",
      end_reason: "caller_hangup",
    },
  ];
  open();
  expect(await screen.findByText("••••5678")).toBeTruthy();
  expect(screen.getByText(/1 hr 5 min/)).toBeTruthy();
});
