import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

const reply = (status: number, body?: unknown) => new Response(body === undefined ? "" : JSON.stringify(body), { status });

describe("startup", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("shows the logo and keeps retrying while the backend starts", async () => {
    // Vite's proxy answers with an empty 500 until the backend port is open.
    const fetchMock = vi.fn(async () => reply(500));
    vi.stubGlobal("fetch", fetchMock);
    const view = render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(3500); });
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(screen.getByRole("status").textContent).toContain("Starting TerraPulse");
    expect(screen.getByAltText("TerraPulse logo")).toBeTruthy();
    expect(screen.queryByText(/taking longer than usual/)).toBeNull();

    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(screen.getByText(/taking longer than usual/)).toBeTruthy();
    const calls = fetchMock.mock.calls.length;
    view.unmount();
    await vi.advanceTimersByTimeAsync(5000);
    expect(fetchMock.mock.calls.length).toBe(calls);
  });

  it("reports a real backend error instead of waiting", async () => {
    const fetchMock = vi.fn(async () => reply(503, { detail: { code: "store_error", message: "Store is broken" } }));
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByText("Store is broken")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
