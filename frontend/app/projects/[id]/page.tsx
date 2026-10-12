"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { useProject } from "@/components/ProjectContext";
import { fmtDate, useApi } from "@/lib/hooks";
import { usd, useAiCosts } from "@/lib/costs";
import { Badge, Callout, Card, Spinner, Stat, StatusBadge } from "@/components/ui";

export default function OverviewPage() {
  return <Suspense><Overview /></Suspense>;
}

function Overview() {
  const { project } = useProject();
  const hosted = useSearchParams().get("hosted");
  const { data } = useApi<any>(`/projects/${project.id}/overview`, { interval: 8000 });
  const costs = useAiCosts();
  const last = data?.last_run;
  const outcomes = useApi<any[]>(last && !["queued", "running"].includes(last.status) ? `/runs/${last.id}/outcomes` : null);
  if (!data) return <Spinner />;
  const tc = data.test_cases || {};
  const total = Object.values(tc).reduce((a: number, b: any) => a + b, 0) as number;
  const runnable = ["approved", "passed", "failed", "blocked", "skipped", "executing"].reduce((a, k) => a + (tc[k] || 0), 0);
  const base = `/projects/${project.id}`;
  const steps = [
    { done: data.targets > 0, label: "Add the website address and what may be tested", href: `${base}/setup` },
    { done: data.authorized, label: "Confirm you are authorised to test the site", href: `${base}/setup` },
    { done: data.requirements > 0, label: "Optional: upload requirements or user stories, so business rules are tested too", href: `${base}/requirements`, optional: true },
    { done: !!data.last_discovery && ["completed", "partial"].includes(data.last_discovery.status), label: "Map the site (Discovery)", href: `${base}/discovery` },
    { done: total > 0, label: "Write the test cases", href: `${base}/tests` },
    { done: runnable > 0, label: "Test cases approved (automatic, unless review is switched on in Settings)", href: `${base}/tests` },
    { done: !!data.last_run, label: "Run the tests", href: `${base}/runs` },
  ];
  const lr = data.last_run;
  // The same groups as the report and the run page: a failure is a confirmed defect only when a second check reproduced it.
  const bk: Record<string, number> | null = outcomes.data?.length ? outcomes.data.reduce((a: Record<string, number>, o: any) => { a[o.bucket] = (a[o.bucket] || 0) + 1; return a; }, {}) : null;
  const ld = data.last_discovery;
  const discoveryStopped = !!ld && ["cancelled", "failed"].includes(ld.status);
  const next = steps.find((st) => !st.done && !(st as any).optional);
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        {hosted && <Callout tone="good" title="Your website code is hosted and ready to test">Preview it at <a className="underline" href={hosted} target="_blank" rel="noreferrer">{hosted}</a>. Next: open <Link className="underline" href={`/projects/${project.id}/discovery`}>Discovery</Link> to map it.</Callout>}
        {next && (
          <Callout tone="info" title="Next step" action={<Link href={next.href} className="rounded-md bg-brand px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-dark">Open</Link>}>
            {next.label}{next.href.endsWith("/discovery") && ". “Run everything” there maps the site, writes the tests, runs them and builds the report."}
          </Callout>
        )}
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat label="Test cases" value={total} sub={`${tc.draft || 0} draft · ${runnable} approved`} />
          <Stat label="Pages mapped" value={ld?.pages ?? "—"} sub={!ld ? "No discovery yet" : discoveryStopped ? <span className="text-amber-700">last discovery was {ld.status === "failed" ? "not completed" : "stopped early"}</span> : fmtDate(ld.created_at)} />
          {bk ? <>
            <Stat label="Passed" value={`${bk.passed || 0}/${lr.total}`} sub={`last run · ${lr.run_key}`} icon={<span aria-hidden className="text-good">✓</span>} />
            <Stat label="Confirmed defects" value={bk.application_defect || 0} sub={(bk.possible_issue || 0) ? `${bk.possible_issue} possible issue${bk.possible_issue === 1 ? "" : "s"}, not verified` : "reproduced by a second check"} icon={<span aria-hidden className="text-critical">✕</span>} />
          </> : <>
            <Stat label="Last run" value={lr ? `${lr.completed ?? lr.total}/${lr.total}` : "—"} sub={lr ? `${lr.run_key} · ${lr.status}` : "No run yet"} />
            <Stat label="Confirmed defects" value="—" sub={lr ? "shown when the run has finished" : ""} />
          </>}
        </div>
        {costs.ready && (() => { const c = costs.project(project.id, (project as any).created_at); const lastCost = lr ? costs.run(lr.id) : null; return (
          <p className="text-sm text-ink-soft">AI cost of this project: <b className="tabular-nums">{c.calls === 0 ? (c.complete ? "$0" : "not listed any more") : `${c.complete ? "" : "at least "}${usd(c.total)}`}</b> in {c.calls} AI call{c.calls === 1 ? "" : "s"}
            {lr && <> · last run ({lr.run_key}): <b className="tabular-nums">{lastCost == null ? "$0" : usd(lastCost)}</b></>}
            <span className="text-ink-muted"> · limit {usd(Number(project.settings?.ai_budget_usd_per_run ?? 0.25))} per run</span></p>); })()}
        {lr && (
          <Card title="Latest run" actions={<Link className="text-sm text-brand" href={`${base}/runs/${lr.id}`}>Open →</Link>}>
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <span className="font-medium">{lr.run_key}</span><StatusBadge status={lr.status} /><span className="text-ink-muted">{fmtDate(lr.created_at)}</span>
            </div>
          </Card>
        )}
        <Card title="About this project">
          <p className="text-sm text-ink-soft">{project.description || "No description."}</p>
          <div className="mt-3 text-sm">
            How it tests: <Badge tone="info">{project.mode === "requirements_context" ? "From your requirements and the live site" : "From the live site alone"}</Badge>
          </div>
          <p className="mt-3 text-xs text-ink-muted">
            From the site alone, the platform checks what it can see: pages, links, forms, layout, accessibility. It cannot know your business rules
            (the right price, the right wording). Upload requirements or user stories under Requirements to have those tested too.
          </p>
        </Card>
      </div>
      <Card title="Setup checklist">
        <ol className="space-y-2">
          {steps.map((s, i) => (
            <li key={i} className="flex items-start gap-2 text-sm">
              <span aria-hidden className={s.done ? "text-good" : "text-ink-muted"}>{s.done ? "✓" : "○"}</span>
              <Link href={s.href} className={s.done ? "text-ink-muted line-through" : "hover:text-brand"}>{s.label}</Link>
              <span className="sr-only">{s.done ? "(done)" : "(to do)"}</span>
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}
