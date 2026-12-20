import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useSocket } from "../ws";
import { FakeSocket, stubSocket } from "./socket";

beforeEach(() => {
  vi.useFakeTimers();
  stubSocket();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const settle = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

test("each connection uses a new ticket, outside the address", async () => {
  let n = 0;
  const getTicket = async () => `t${++n}`;
  const { result } = renderHook(() => useSocket(() => {}, "?mode=talk", getTicket));
  await settle();
  expect(FakeSocket.last.protocols).toEqual(["echosaathi.v1", "ticket.t1"]);
  expect(FakeSocket.last.url).not.toContain("t1");
  act(() => FakeSocket.last.open());
  expect(result.current.state).toBe("open");

  act(() => FakeSocket.last.close(1006));
  expect(result.current.state).toBe("connecting");
  await settle(1000);
  expect(FakeSocket.all).toHaveLength(2);
  expect(FakeSocket.last.protocols[1]).toBe("ticket.t2");
});

test.each([
  [4409, "replaced"],
  [4408, "expired"],
  [1008, "refused"],
])("close code %i waits for the user", async (code, state) => {
  const { result } = renderHook(() => useSocket(() => {}));
  await settle();
  act(() => FakeSocket.last.open());
  act(() => FakeSocket.last.close(code));
  await settle(60_000);
  expect(result.current.state).toBe(state);
  expect(FakeSocket.all).toHaveLength(1);
  act(() => result.current.reconnect());
  await settle();
  expect(FakeSocket.all).toHaveLength(2);
});

test("repeated failures are spaced further apart", async () => {
  vi.spyOn(Math, "random").mockReturnValue(1);
  renderHook(() => useSocket(() => {}));
  await settle();
  const waits: number[] = [];
  for (let i = 0; i < 7; i++) {
    const before = FakeSocket.all.length;
    act(() => FakeSocket.last.close(1006));
    let waited = 0;
    while (FakeSocket.all.length === before) {
      await settle(100);
      waited += 100;
    }
    waits.push(waited);
  }
  expect(waits).toEqual([500, 1000, 2000, 4000, 8000, 10_000, 10_000]);
});

test("a message that cannot be sent is reported, and stale audio is dropped", async () => {
  const { result } = renderHook(() => useSocket(() => {}));
  await settle();
  expect(result.current.send({ type: "new_call" })).toBe(false);
  act(() => FakeSocket.last.open());
  expect(result.current.send({ type: "new_call" })).toBe(true);
  FakeSocket.last.bufferedAmount = 100_000;
  result.current.sendBytes(new ArrayBuffer(1024));
  expect(FakeSocket.last.sent).toEqual([{ type: "new_call" }]);
});

test("leaving the page stops reconnecting", async () => {
  const { unmount } = renderHook(() => useSocket(() => {}));
  await settle();
  unmount();
  await settle(60_000);
  expect(FakeSocket.all).toHaveLength(1);
});
