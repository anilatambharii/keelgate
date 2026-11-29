// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoRunner } from "@/lib/config";
import { DEMO_KEY_NAME, demoStart, demoStatus, type DemoDeps } from "@/lib/demo";

const SESSION = "kgs_" + "S".repeat(43); // pragma: allowlist secret
const AGENT_KEY = "kg_test_" + "Z".repeat(40); // pragma: allowlist secret
const RUNNER = { url: "http://runner.test", token: "r".repeat(48) }; // pragma: allowlist secret
const NOW = Date.parse("2026-11-28T12:00:00Z");
const sameOrigin = { host: "dash.test", origin: "http://dash.test", cookie: `kg_session=${SESSION}` };

const run = {
  run_id: "r1",
  key_id: "new-key",
  state: "running",
  outcome: null,
  error: null,
  events: [],
  key_revoked: false,
  started_at: "2026-11-28T12:00:00Z",
};

interface Call {
  method: string;
  url: string;
  body: string | undefined;
  headers: Record<string, string>;
}

interface World {
  role?: string;
  me?: number;
  busy?: boolean;
  keys?: unknown[];
  createKey?: number;
  runnerStart?: number | "unreachable";
}

function world(w: World = {}) {
  const calls: Call[] = [];
  const reply = (status: number, body: unknown) =>
    new Response(status === 204 ? null : JSON.stringify(body), { status });
  const fetchImpl = vi.fn(async (input: string | URL | Request, init: RequestInit = {}) => {
    const url = String(input);
    const method = init.method ?? "GET";
    calls.push({
      method,
      url,
      body: init.body as string | undefined,
      headers: (init.headers ?? {}) as Record<string, string>,
    });
    if (url === "http://cp.test/api/me") {
      return reply(w.me ?? 200, {
        user: { id: "u1", role: w.role ?? "owner", approval_tier: "EXPLICIT_SIGNOFF" },
        org: { id: "org-1" },
      });
    }
    if (url.startsWith("http://runner.test/runs/latest")) {
      return reply(200, { run: null, busy: w.busy ?? false });
    }
    if (url === "http://runner.test/runs") {
      if (w.runnerStart === "unreachable") throw new Error("down");
      return reply(w.runnerStart ?? 201, { run });
    }
    if (url === "http://cp.test/api/keys" && method === "GET") {
      return reply(200, { items: w.keys ?? [] });
    }
    if (url === "http://cp.test/api/keys" && method === "POST") {
      const status = w.createKey ?? 201;
      return status === 201
        ? reply(201, { id: "new-key", key: AGENT_KEY })
        : reply(status, { error: { code: "key_cap_reached", message: "revoke one first" } });
    }
    if (method === "DELETE") return reply(204, null);
    throw new Error(`unexpected ${method} ${url}`);
  });
  const deps: DemoDeps = { fetchImpl, baseUrl: "http://cp.test", runner: RUNNER, now: () => NOW };
  const seen = (method: string, part: string) =>
    calls.filter((c) => c.method === method && c.url.includes(part));
  return { deps, calls, seen };
}

const request = (method: string, headers: Record<string, string> = sameOrigin, body?: string) =>
  new Request("http://dash.test/bff/demo", { method, headers, body });

const code = async (res: Response) => ((await res.json()) as { error: { code: string } }).error.code;

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("the demo is off by default", () => {
  it("needs a runner address and a long token", () => {
    vi.stubEnv("KEELGATE_DEMO_RUNNER_URL", "");
    vi.stubEnv("KEELGATE_DEMO_TOKEN", "");
    expect(demoRunner()).toBeNull();
    vi.stubEnv("KEELGATE_DEMO_RUNNER_URL", "http://demo-runner:8100/");
    vi.stubEnv("KEELGATE_DEMO_TOKEN", "short");
    expect(demoRunner()).toBeNull();
    vi.stubEnv("KEELGATE_DEMO_TOKEN", RUNNER.token);
    expect(demoRunner()).toEqual({ url: "http://demo-runner:8100", token: RUNNER.token });
  });

  it("answers 404 and calls nothing when off", async () => {
    for (const res of [
      await demoStatus(request("GET"), { ...world().deps, runner: null }),
      await demoStart(request("POST"), { ...world().deps, runner: null }),
    ]) {
      expect(res.status).toBe(404);
      expect(await code(res)).toBe("demo_disabled");
    }
  });
});

describe("who may use it", () => {
  it("refuses a cross-origin start before calling anything", async () => {
    const w = world();
    const res = await demoStart(
      request("POST", { ...sameOrigin, origin: "https://evil.example" }),
      w.deps,
    );
    expect(res.status).toBe(403);
    expect(w.calls).toHaveLength(0);
  });

  it("refuses a visitor with no session", async () => {
    const w = world();
    const res = await demoStart(
      request("POST", { host: "dash.test", origin: "http://dash.test" }),
      w.deps,
    );
    expect(res.status).toBe(401);
    expect(w.calls).toHaveLength(0);
  });

  it("clears a dead session", async () => {
    const res = await demoStatus(request("GET"), world({ me: 401 }).deps);
    expect(res.status).toBe(401);
    expect(res.headers.get("set-cookie")).toContain("Max-Age=0");
  });

  it.each(["admin", "approver", "viewer"])("refuses the %s role", async (role) => {
    const w = world({ role });
    for (const res of [
      await demoStatus(request("GET"), w.deps),
      await demoStart(request("POST"), w.deps),
    ]) {
      expect(res.status).toBe(403);
    }
    expect(w.seen("POST", "/")).toHaveLength(0);
    expect(w.seen("GET", "runner.test")).toHaveLength(0);
  });
});

describe("status", () => {
  it("asks only about the caller's own organisation, with the runner token", async () => {
    const w = world();
    const res = await demoStatus(request("GET"), w.deps);
    expect(await res.json()).toEqual({ run: null, busy: false, approval_tier: "EXPLICIT_SIGNOFF" });
    const [call] = w.seen("GET", "runner.test");
    expect(call.url).toBe("http://runner.test/runs/latest?org_id=org-1");
    expect(call.headers.authorization).toBe(`Bearer ${RUNNER.token}`);
    expect(call.headers.authorization).not.toContain(SESSION);
  });
});

describe("start", () => {
  it("mints a one-day key, gives it to the runner and never returns it", async () => {
    const w = world();
    const res = await demoStart(request("POST"), w.deps);
    expect(res.status).toBe(201);
    const text = await res.text();
    expect(text).not.toContain(AGENT_KEY);
    expect(text).not.toContain(RUNNER.token);
    const [made] = w.seen("POST", "cp.test/api/keys");
    expect(JSON.parse(made.body ?? "")).toEqual({ name: DEMO_KEY_NAME, expires_in_days: 1 });
    const [started] = w.seen("POST", "runner.test/runs");
    expect(JSON.parse(started.body ?? "")).toEqual({
      org_id: "org-1",
      key_id: "new-key",
      api_key: AGENT_KEY,
    });
    expect(started.body).not.toContain(SESSION);
  });

  it("ignores whatever the browser sends", async () => {
    const w = world();
    const evil = JSON.stringify({ api_key: "kg_evil", command: "x", url: "http://evil" });
    await demoStart(request("POST", sameOrigin, evil), w.deps);
    for (const call of w.calls) expect(call.body ?? "").not.toContain("evil");
  });

  it("creates no key while another run is going", async () => {
    const w = world({ busy: true });
    const res = await demoStart(request("POST"), w.deps);
    expect(res.status).toBe(409);
    expect(w.seen("POST", "api/keys")).toHaveLength(0);
    expect(w.seen("DELETE", "api/keys")).toHaveLength(0);
  });

  it.each([409, 500, "unreachable"] as const)(
    "revokes the new key when the runner answers %s",
    async (runnerStart) => {
      const w = world({ runnerStart });
      const res = await demoStart(request("POST"), w.deps);
      expect(res.status).toBe(runnerStart === 409 ? 409 : 502);
      expect(w.seen("DELETE", "api/keys").map((c) => c.url)).toEqual([
        "http://cp.test/api/keys/new-key",
      ]);
    },
  );

  it("revokes leftovers only: our name, not revoked, and not brand new", async () => {
    const old = "2026-11-28T11:00:00Z";
    const w = world({
      keys: [
        { id: "leftover", name: DEMO_KEY_NAME, created_at: old, revoked_at: null },
        { id: "done", name: DEMO_KEY_NAME, created_at: old, revoked_at: old },
        { id: "fresh", name: DEMO_KEY_NAME, created_at: "2026-11-28T11:59:30Z", revoked_at: null },
        { id: "mine", name: "production-agent", created_at: old, revoked_at: null },
      ],
    });
    await demoStart(request("POST"), w.deps);
    expect(w.seen("DELETE", "api/keys").map((c) => c.url)).toEqual([
      "http://cp.test/api/keys/leftover",
    ]);
  });

  it("passes on why a key could not be created, and starts nothing", async () => {
    const w = world({ createKey: 409 });
    const res = await demoStart(request("POST"), w.deps);
    expect(res.status).toBe(409);
    expect(await code(res)).toBe("key_cap_reached");
    expect(w.seen("POST", "runner.test")).toHaveLength(0);
  });
});
