/**
 * The server side of the local Demo page (ADR-0008). It checks that the caller is a signed-in
 * owner, mints a temporary API key, and hands it to the local demo runner. The browser sends
 * nothing that reaches the runner, and never sees the key.
 *
 * Off unless both runner variables are set. No deployment file sets them.
 */
import { jsonError } from "./bff";
import { controlPlaneUrl, demoRunner, type DemoRunnerConfig } from "./config";
import { isSameOrigin } from "./origin";
import { clearCookieHeader, tokenFromCookieHeader } from "./session";
import type { ApiKey, CreatedApiKey, DemoRun, DemoStatus, Me } from "./types";

/** The name of the temporary key. Unrevoked keys with this name are leftovers of a crashed run. */
export const DEMO_KEY_NAME = "demo-runner (temporary)";
/** A younger key may belong to a run another request is starting right now: leave it alone. */
export const LEFTOVER_MIN_AGE_MS = 60_000;
const TIMEOUT_MS = 15_000;

export interface DemoDeps {
  fetchImpl?: typeof fetch;
  baseUrl?: string;
  /** `null` means the demo is off. Read from the environment when omitted. */
  runner?: DemoRunnerConfig | null;
  now?: () => number;
}

class Refusal extends Error {
  constructor(readonly response: Response) {
    super("refused");
  }
}

function refuse(status: number, code: string, message: string, extra?: HeadersInit): never {
  throw new Refusal(jsonError(status, code, message, extra));
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

async function send(
  deps: DemoDeps,
  url: string,
  init: RequestInit,
  unreachable: [string, string],
): Promise<Response> {
  try {
    return await (deps.fetchImpl ?? fetch)(url, {
      ...init,
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    refuse(502, ...unreachable);
  }
}

function controlPlane(
  deps: DemoDeps,
  token: string,
  method: string,
  path: string,
  body?: unknown,
): Promise<Response> {
  const headers: Record<string, string> = { authorization: `Bearer ${token}` };
  if (body !== undefined) headers["content-type"] = "application/json";
  return send(
    deps,
    `${(deps.baseUrl ?? controlPlaneUrl()).replace(/\/+$/, "")}${path}`,
    { method, headers, body: body === undefined ? undefined : JSON.stringify(body) },
    ["upstream_unavailable", "The control plane could not be reached"],
  );
}

function runnerCall(
  deps: DemoDeps,
  runner: DemoRunnerConfig,
  method: string,
  path: string,
  body?: unknown,
): Promise<Response> {
  return send(
    deps,
    `${runner.url}${path}`,
    {
      method,
      headers: { authorization: `Bearer ${runner.token}`, "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    ["runner_unavailable", "The demo runner could not be reached"],
  );
}

/** Everything both routes check first: the demo is on, and the caller is a signed-in owner. */
async function owner(
  req: Request,
  deps: DemoDeps,
): Promise<{ runner: DemoRunnerConfig; token: string; me: Me }> {
  const runner = deps.runner === undefined ? demoRunner() : deps.runner;
  if (!runner) refuse(404, "demo_disabled", "The demo is not enabled on this server");
  const token = tokenFromCookieHeader(req.headers.get("cookie"));
  if (!token) {
    refuse(401, "unauthenticated", "Sign in to continue", { "x-kg-login-required": "1" });
  }
  const res = await controlPlane(deps, token, "GET", "/api/me");
  if (res.status === 401) {
    const headers = new Headers({ "x-kg-login-required": "1" });
    headers.append("set-cookie", clearCookieHeader());
    refuse(401, "unauthenticated", "Your session has ended. Sign in again.", headers);
  }
  if (!res.ok) refuse(502, "bad_upstream", "Unexpected response from the control plane");
  const me = (await res.json()) as Me;
  if (me.user.role !== "owner") {
    refuse(403, "permission_denied", "Only the organisation's owner can run the demo");
  }
  return { runner, token, me };
}

async function latest(
  deps: DemoDeps,
  runner: DemoRunnerConfig,
  orgId: string,
): Promise<{ run: DemoRun | null; busy: boolean }> {
  const res = await runnerCall(
    deps,
    runner,
    "GET",
    `/runs/latest?org_id=${encodeURIComponent(orgId)}`,
  );
  if (!res.ok) refuse(502, "runner_unavailable", "The demo runner refused the request");
  return (await res.json()) as { run: DemoRun | null; busy: boolean };
}

/** Best effort: if the control plane refuses, the key still expires after a day. */
async function revoke(deps: DemoDeps, token: string, keyId: string): Promise<void> {
  try {
    await controlPlane(deps, token, "DELETE", `/api/keys/${encodeURIComponent(keyId)}`);
  } catch {
    /* the caller is already reporting a failure, or will try again before the next run */
  }
}

/** Revoke keys that a crashed or killed runner never gave up. Call only while it is idle. */
async function sweepLeftovers(deps: DemoDeps, token: string): Promise<void> {
  const res = await controlPlane(deps, token, "GET", "/api/keys");
  if (!res.ok) return;
  const { items } = (await res.json()) as { items: ApiKey[] };
  const cutoff = (deps.now ?? Date.now)() - LEFTOVER_MIN_AGE_MS;
  for (const key of items) {
    if (key.name === DEMO_KEY_NAME && !key.revoked_at && Date.parse(key.created_at) < cutoff) {
      await revoke(deps, token, key.id);
    }
  }
}

export async function demoStatus(req: Request, deps: DemoDeps = {}): Promise<Response> {
  try {
    const { runner, me } = await owner(req, deps);
    const state = await latest(deps, runner, me.org.id);
    const body: DemoStatus = { ...state, approval_tier: me.user.approval_tier };
    return json(200, body);
  } catch (e) {
    if (e instanceof Refusal) return e.response;
    throw e;
  }
}

/** Start a run. The request body is never read. */
export async function demoStart(req: Request, deps: DemoDeps = {}): Promise<Response> {
  if (req.method !== "POST") return jsonError(405, "method_not_allowed", "Method not allowed");
  if (!isSameOrigin(req.headers, new URL(req.url).host)) {
    return jsonError(403, "cross_origin", "Cross-origin requests are not allowed");
  }
  try {
    const { runner, token, me } = await owner(req, deps);
    if ((await latest(deps, runner, me.org.id)).busy) {
      refuse(409, "demo_busy", "A demo run is already in progress");
    }
    await sweepLeftovers(deps, token);

    const made = await controlPlane(deps, token, "POST", "/api/keys", {
      name: DEMO_KEY_NAME,
      expires_in_days: 1,
    });
    if (!made.ok) {
      const error = ((await made.json().catch(() => null)) as { error?: Record<string, string> })
        ?.error;
      refuse(
        made.status,
        error?.code ?? "key_not_created",
        error?.message ?? "A temporary key could not be created",
      );
    }
    const key = (await made.json()) as CreatedApiKey;

    let started: Response;
    try {
      started = await runnerCall(deps, runner, "POST", "/runs", {
        org_id: me.org.id,
        key_id: key.id,
        api_key: key.key,
      });
    } catch (e) {
      await revoke(deps, token, key.id);
      throw e;
    }
    if (!started.ok) {
      await revoke(deps, token, key.id);
      if (started.status === 409) refuse(409, "demo_busy", "A demo run is already in progress");
      refuse(502, "runner_unavailable", "The demo runner could not start the run");
    }
    const { run } = (await started.json()) as { run: DemoRun };
    return json(201, { run, busy: true, approval_tier: me.user.approval_tier } satisfies DemoStatus);
  } catch (e) {
    if (e instanceof Refusal) return e.response;
    throw e;
  }
}
