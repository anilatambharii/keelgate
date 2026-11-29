import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DemoPage } from "@/components/demo-page";
import { navFor } from "@/components/shell";
import type { DemoRun, DemoStatus } from "@/lib/types";
import { makeMe, renderWithApp } from "./helpers";

vi.mock("@/lib/api", async (orig) => {
  const actual = await orig<typeof import("@/lib/api")>();
  return { ...actual, api: { demoStatus: vi.fn(), startDemo: vi.fn() } };
});
import { api } from "@/lib/api";

const demoStatus = vi.mocked(api.demoStatus);
const startDemo = vi.mocked(api.startDemo);

const run = (over: Partial<DemoRun> = {}): DemoRun => ({
  run_id: "r1",
  key_id: "k1",
  state: "running",
  outcome: null,
  error: null,
  events: [
    { type: "action", label: "paper trade TSLA $1,000", status: "DENIED", detail: "restricted" },
    { type: "action", label: "paper trade AAPL $30,000", status: "APPROVAL_REQUIRED", detail: "" },
    { type: "waiting", request_id: "req-42", tier: "EXPLICIT_SIGNOFF" },
  ],
  key_revoked: false,
  started_at: "2026-11-28T12:00:00Z",
  ...over,
});

const status = (over: Partial<DemoStatus> = {}): DemoStatus => ({
  run: null,
  busy: false,
  approval_tier: "EXPLICIT_SIGNOFF",
  ...over,
});

beforeEach(() => {
  demoStatus.mockReset().mockResolvedValue(status());
  startDemo.mockReset();
});

describe("navigation", () => {
  const labels = (role: string, enabled?: boolean) => navFor(role, enabled).map((n) => n.label);

  it("shows Demo only to an owner, and only when enabled", () => {
    expect(labels("owner", true)).toContain("Demo");
    expect(labels("owner")).not.toContain("Demo");
    expect(labels("admin", true)).not.toContain("Demo");
    expect(labels("viewer", true)).not.toContain("Demo");
  });
});

describe("DemoPage", () => {
  it("will not start until the owner has clearance, and says where to get it", async () => {
    demoStatus.mockResolvedValue(status({ approval_tier: "ONE_CLICK" }));
    renderWithApp(<DemoPage />);
    expect(await screen.findByRole("button", { name: "Run demo" })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Team page" })).toHaveAttribute("href", "/team");
  });

  it("starts a run with one click, with nothing to paste", async () => {
    startDemo.mockResolvedValue(status({ run: run(), busy: true }));
    const user = userEvent.setup();
    renderWithApp(<DemoPage />);
    await user.click(await screen.findByRole("button", { name: "Run demo" }));
    expect(startDemo).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("paper trade TSLA $1,000")).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("points a waiting run at the exact request to review", async () => {
    demoStatus.mockResolvedValue(status({ run: run(), busy: true }));
    renderWithApp(<DemoPage />);
    expect(await screen.findByText("req-42")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /review it on the approvals page/i })).toHaveAttribute(
      "href",
      "/approvals",
    );
    expect(screen.getByRole("button", { name: "Run demo again" })).toBeDisabled();
  });

  it.each([
    ["completed", /the \$30,000 paper trade ran/i],
    ["rejected", /you rejected it/i],
    ["not_decided", /no one decided in time\. the/i],
    ["failed", /did not finish/i],
  ] as const)("explains a %s run", async (outcome, text) => {
    demoStatus.mockResolvedValue(
      status({ run: run({ state: "finished", outcome, key_revoked: true }) }),
    );
    renderWithApp(<DemoPage />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByText(/temporary api key has been revoked/i)).toBeInTheDocument();
    expect(screen.queryByText("req-42")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run demo again" })).toBeEnabled();
  });

  it("says so when the key could not be revoked", async () => {
    demoStatus.mockResolvedValue(
      status({ run: run({ state: "finished", outcome: "failed", key_revoked: false }) }),
    );
    renderWithApp(<DemoPage />);
    expect(await screen.findByText(/could not be revoked/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "API keys page" })).toHaveAttribute("href", "/keys");
  });

  it("does not offer a run to anyone but the owner", async () => {
    renderWithApp(<DemoPage />, makeMe("admin"));
    await waitFor(() => expect(demoStatus).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /run demo/i })).not.toBeInTheDocument();
  });
});
