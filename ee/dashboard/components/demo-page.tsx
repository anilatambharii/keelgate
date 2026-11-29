"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { useLoad, usePoll } from "@/lib/hooks";
import { safeText } from "@/lib/sanitize";
import type { DemoEvent, DemoRun } from "@/lib/types";
import { useMe } from "./me-context";
import { errorMessage, useToast } from "./toast";
import { Alert, Badge, Button, Card, PageHeader, Spinner } from "./ui";

const POLL_MS = 2000;

// Plain anchors on purpose: a full page load re-reads who you are, so a clearance you just changed
// takes effect on the Approvals page. They open a new tab so this one keeps showing the run.
function PageLink({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="font-medium underline">
      {children}
    </a>
  );
}

function tone(status: string): "ok" | "danger" | "warn" {
  if (status === "OK") return "ok";
  return status === "APPROVAL_REQUIRED" ? "warn" : "danger";
}

function Step({ event }: { event: DemoEvent }) {
  if (event.type === "action") {
    return (
      <li className="flex flex-wrap items-center gap-2 py-1.5 text-sm">
        <Badge tone={tone(event.status ?? "")}>{safeText(event.status ?? "")}</Badge>
        <span className="font-medium">{safeText(event.label ?? "")}</span>
        {event.detail ? <span className="text-muted">{safeText(event.detail)}</span> : null}
      </li>
    );
  }
  if (event.type === "decision") {
    const text =
      event.decision === "PENDING" ? "No one decided in time" : `Decision: ${event.decision}`;
    return <li className="py-1.5 text-sm">{safeText(text)}</li>;
  }
  if (event.type === "audit") {
    return (
      <li className="py-1.5 text-sm">
        Audit chain check {event.ok ? "passed" : "FAILED"} on {event.records} records
      </li>
    );
  }
  return null;
}

const RESULTS: Record<string, { tone: "ok" | "warn" | "danger"; text: string }> = {
  completed: { tone: "ok", text: "You approved it, and the $30,000 paper trade ran." },
  rejected: { tone: "warn", text: "You rejected it. The $30,000 paper trade did not run." },
  not_decided: {
    tone: "warn",
    text: "No one decided in time. The $30,000 paper trade did not run. Reject the leftover request on the Approvals page.",
  },
  expired: { tone: "warn", text: "The request expired. The $30,000 paper trade did not run." },
  failed: { tone: "danger", text: "The demo did not finish." },
};

function Result({ run }: { run: DemoRun }) {
  const result = RESULTS[run.outcome ?? "failed"] ?? RESULTS.failed;
  return (
    <div className="mt-3 grid gap-3">
      <Alert tone={result.tone}>
        {result.text}
        {run.error ? ` ${safeText(run.error)}` : ""}
      </Alert>
      {run.key_revoked ? (
        <p className="text-sm text-muted">The temporary API key has been revoked.</p>
      ) : (
        <Alert tone="danger">
          The temporary API key could not be revoked. Revoke it on the{" "}
          <PageLink href="/keys">API keys page</PageLink>. It also expires after a day.
        </Alert>
      )}
      <p className="text-sm">
        See what was recorded on the <PageLink href="/audit">Audit page</PageLink>.
      </p>
    </div>
  );
}

export function DemoPage() {
  const me = useMe();
  const toast = useToast();
  const demo = useLoad(() => api.demoStatus(), []);
  const [starting, setStarting] = useState(false);

  const run = demo.data?.run ?? null;
  const running = run?.state === "running";
  // Keep reading while a run is going, and while someone else's run keeps the runner busy.
  usePoll(() => void demo.reload(), POLL_MS, Boolean(demo.data?.busy) || running);

  if (me.user.role !== "owner") {
    return (
      <>
        <PageHeader title="Demo" />
        <Alert tone="warn">Only the organisation&apos;s owner can run the demo.</Alert>
      </>
    );
  }

  async function start() {
    setStarting(true);
    try {
      demo.setData(await api.startDemo());
    } catch (err) {
      toast.error(err);
      await demo.reload();
    } finally {
      setStarting(false);
    }
  }

  const cleared = demo.data?.approval_tier === "EXPLICIT_SIGNOFF";
  const waiting = running ? run?.events.findLast((e) => e.type === "waiting") : undefined;
  const decided = run?.events.some((e) => e.type === "decision");

  return (
    <>
      <PageHeader
        title="Demo"
        subtitle="A scripted agent proposes four actions. Rules in code allow, deny or hold each one. Paper trades only: no real money or broker, and no AI model."
      />
      <div className="grid gap-4">
        {demo.error ? <Alert tone="danger">{errorMessage(demo.error)}</Alert> : null}
        {!demo.data && demo.loading ? <Spinner /> : null}
        {demo.data ? (
          <Card title="Run the demo">
            {!cleared ? (
              <Alert tone="warn" title="First, give yourself approval clearance">
                The demo asks you to approve a $30,000 trade, which needs EXPLICIT_SIGNOFF. Nobody
                has it by default, not even the owner. Change it in your row on the{" "}
                <PageLink href="/team">Team page</PageLink>, then{" "}
                <button type="button" className="underline" onClick={() => void demo.reload()}>
                  check again
                </button>
                .
              </Alert>
            ) : null}
            <p className="my-3 text-sm text-muted">
              Running it creates an API key that is revoked when the run ends. The run waits a
              limited time for your decision.
            </p>
            <Button
              variant="primary"
              onClick={start}
              disabled={!cleared || starting || demo.data.busy}
            >
              {starting ? "Starting..." : run ? "Run demo again" : "Run demo"}
            </Button>
            {demo.data.busy && !running ? (
              <p className="mt-2 text-sm text-muted">Another demo run is in progress. Wait for it.</p>
            ) : null}
          </Card>
        ) : null}
        {run ? (
          <Card title={running ? "This run" : "Last run"}>
            <ol aria-label="Demo steps" aria-live="polite" className="divide-y divide-line">
              {run.events.map((event, i) => (
                <Step key={i} event={event} />
              ))}
            </ol>
            {waiting && !decided ? (
              <div className="mt-3">
                <Alert tone="warn" title="Your turn: the agent is waiting">
                  <PageLink href="/approvals">Review it on the Approvals page</PageLink>. Pick the
                  request whose ID is <code>{safeText(waiting.request_id ?? "")}</code>, read it,
                  then approve or reject.
                </Alert>
              </div>
            ) : null}
            {running && !waiting ? <Spinner label="Running" /> : null}
            {!running ? <Result run={run} /> : null}
          </Card>
        ) : null}
      </div>
    </>
  );
}
