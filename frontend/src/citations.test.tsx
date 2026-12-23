import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Cite } from "./components/Cite";
import { HybridDemMethod } from "./components/HybridDemMethod";

describe("literature citations", () => {
  afterEach(cleanup);

  it("links dashboard citations to the work", () => {
    render(<p><Cite id="horn1981" /> and <Cite id="grohman2006" /></p>);
    expect(screen.getByRole("link", { name: "Horn, 1981" }).getAttribute("href")).toBe("https://doi.org/10.1109/PROC.1981.11918");
    expect(screen.getByRole("link", { name: "Grohman et al., 2006" }).getAttribute("href")).toContain("scholar.google.com");
  });

  it("keeps report citations as plain text", () => {
    render(<p><Cite id="grohman2006" linked={false} /></p>);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText(/Grohman et al., 2006/)).toBeTruthy();
  });

  it("links the methodology citations in the dashboard only", () => {
    const { unmount } = render(<HybridDemMethod linked />);
    expect(screen.getAllByRole("link", { name: "2024" })[0].getAttribute("href")).toBe("https://doi.org/10.1109/LGRS.2024.3431084");
    expect(screen.getByText(/It does not reproduce either paper's method exactly/)).toBeTruthy();
    unmount();

    render(<HybridDemMethod />);
    expect(screen.queryAllByRole("link")).toHaveLength(0);
    expect(screen.getAllByText(/Tao et al\. \(2024\)/).length).toBeGreaterThan(0);
  });
});
