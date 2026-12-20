import { beforeEach, expect, test, vi } from "vitest";

const user = { id: "1", email: "a@example.com", role: "user", save_history: false };
const session = (token: string) => ({ access_token: token, expires_in: 900, user });
const reply = (status: number, body: unknown = {}) =>
  new Response(status === 204 ? null : JSON.stringify(body), { status });
const failure = (status: number, code: string) => reply(status, { error: { code } });

let api: typeof import("../api");
let calls: { path: string; headers: Record<string, string> }[];

function serve(answer: (path: string, count: number) => Response | Promise<Response>) {
  calls = [];
  vi.stubGlobal("fetch", async (path: string, init: { headers: Record<string, string> }) => {
    calls.push({ path, headers: init.headers });
    return answer(path, calls.filter((c) => c.path === path).length);
  });
}

beforeEach(async () => {
  vi.resetModules();
  localStorage.clear();
  api = await import("../api");
});

test("the access token is sent but never stored", async () => {
  serve((path) => reply(200, path.includes("login") ? session("secret") : { ticket: "t" }));
  await api.api.signIn("a@example.com", "password");
  await api.api.ticket();
  expect(calls[1]?.headers.Authorization).toBe("Bearer secret");
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("secret");
});

test("simultaneous requests share one renewal and then succeed", async () => {
  serve((path, count) => {
    if (path === "/api/auth/refresh") return reply(200, session("new"));
    return count <= 3 ? failure(401, "unauthorized") : reply(200, { ticket: "t" });
  });
  const tickets = await Promise.all([api.api.ticket(), api.api.ticket(), api.api.ticket()]);
  expect(tickets).toEqual(["t", "t", "t"]);
  expect(calls.filter((c) => c.path === "/api/auth/refresh")).toHaveLength(1);
});

test("an ended session is reported once it cannot be renewed", async () => {
  serve(() => failure(401, "session_expired"));
  const signedOut = vi.fn();
  api.setSignedOutHandler(signedOut);
  await expect(api.api.ticket()).rejects.toMatchObject({ status: 401 });
  expect(signedOut).toHaveBeenCalledOnce();
});

test("an unreachable server does not sign anyone out", async () => {
  serve(() => Promise.reject(new TypeError("offline")));
  const signedOut = vi.fn();
  api.setSignedOutHandler(signedOut);
  await expect(api.api.ticket()).rejects.toMatchObject({ status: 0, code: "unreachable" });
  expect(signedOut).not.toHaveBeenCalled();
});
