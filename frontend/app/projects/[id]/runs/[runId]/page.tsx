"use client";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { api, blobUrl, download } from "@/lib/api";
import { ACTIVE_RUN, fmtDate, fmtMs, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Callout, Card, Disclosure, Help, Input, Json, Menu, Modal, Progress, Select, SeverityBadge, Spinner, Stat, StatusBadge, Table, cx, useAction, useConfirm } from "@/components/ui";

export default function RunPage() {
  return <Suspense><RunDetail /></Suspense>;
}

function RunDetail() {
  const { runId } = useParams<{ runId: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const { project } = useProject();
  const { can } = useMe();
  const prog = useApi<any>(`/runs/${runId}/progress`, { interval: 2500, pollWhile: (p) => ACTIVE_RUN.includes(p.run.status) || p.jobs.some((j: any) => ["QUEUED", "RUNNING", "RETRYING", "PENDING"].includes(j.status)) });
  const run = prog.data?.run;
  const active = run && ACTIVE_RUN.includes(run.status);
  const results = useApi<any[]>(`/runs/${runId}/results`, { interval: 4000, pollWhile: () => !!active });
  const analysis = useApi<any[]>(`/runs/${runId}/analysis`, { interval: 5000, pollWhile: () => !!active });
  const recs = useApi<any[]>(`/runs/${runId}/recommendations`);
  const reports = useApi<any[]>(`/runs/${runId}/reports`, { interval: 5000, pollWhile: (r) => !!active || r.some((x) => x.status === "generating") });
  const insights = useApi<any>(active ? null : `/runs/${runId}/insights`);
  const tcs = useApi<any[]>(`/projects/${project.id}/tests?include_deleted=true&limit=2000`);
  const outcomes = useApi<any[]>(active ? null : `/runs/${runId}/outcomes`);
  const [groupBy, setGroupBy] = useState<"condition" | "none">("condition");
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const [statusFilter, setStatusFilter] = useState("");
  const [openResult, setOpenResult] = useState<string | null>(params.get("result"));
  const compareBase = params.get("compare");
  const { busy, run: act } = useAction();
  const ask = useConfirm();

  useEffect(() => { if (run && !active) { results.reload(); analysis.reload(); recs.reload(); reports.reload(); insights.reload(); } }, [run?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!prog.data) return <Spinner />;
  const rows = (results.data || []).filter((r) => !statusFilter || r.status === statusFilter);
  const tcById = new Map((tcs.data || []).map((t) => [t.id, t]));
  const conditionOf = (r: any) => tcById.get(r.test_case_id)?.test_condition || "Other checks";
  const titleOf = (r: any) => tcById.get(r.test_case_id)?.title || r.test_key;
  const totals = (results.data || []).reduce((a, r) => ({ total: a.total + r.checks_total, passed: a.passed + r.checks_passed, failed: a.failed + r.checks_failed }), { total: 0, passed: 0, failed: 0 });
  const groups: [string, any[]][] = groupBy === "condition"
    ? Object.entries(rows.reduce((g: Record<string, any[]>, r) => { (g[conditionOf(r)] ||= []).push(r); return g; }, {}))
        .sort((a, b) => b[1].filter((r) => r.status !== "PASSED").length - a[1].filter((r) => r.status !== "PASSED").length)
    : [["All test cases", rows]];
  const byResult = new Map((analysis.data || []).filter((a) => a.scope === "failure").map((a) => [a.test_result_id, a]));
  const runAnalysis = (analysis.data || []).find((a) => a.scope === "run");
  const latestReport = reports.data?.[0];
  const pct = prog.data.pct;
  // The same groups as the report: a failure counts as a confirmed defect only when a second check reproduced it.
  const buckets: Record<string, number> | null = !active && outcomes.data?.length
    ? outcomes.data.reduce((a: Record<string, number>, o: any) => { a[o.bucket] = (a[o.bucket] || 0) + 1; return a; }, {}) : null;
  const doRerun = (mode: string, ids?: string[]) => act("rerun", async () => {
    const r = await api(`/runs/${runId}/rerun`, { body: { mode, test_case_ids: ids } });
    router.push(`/projects/${project.id}/runs/${r.id}?compare=${runId}`);
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Link className="text-sm text-brand" href={`/projects/${project.id}/runs`}>← Runs</Link>
        <h2 className="mono text-lg font-semibold">{run.run_key}</h2><StatusBadge status={run.status} />
        {run.parent_run_id && <Link className="text-xs text-brand" href={`/projects/${project.id}/runs/${run.parent_run_id}`}>re-run of {run.config.parent_run_key}</Link>}
        <div className="ml-auto flex flex-wrap gap-2">
          {can("editor") && active && <Button variant="danger" busy={busy === "cancel"} onClick={async () => (await ask({ title: "Stop this run?", body: "Tests that are running now finish; the rest are not run. You can resume it later.", confirmLabel: "Stop run" })) && act("cancel", () => api(`/runs/${runId}/cancel`, { method: "POST" }).then(prog.reload), "Cancellation requested")} hint="Stop after the tests currently running; finished results are kept and a report is still produced">Cancel run</Button>}
          {can("editor") && !active && run.status === "cancelled" && <Button busy={busy === "resume"} onClick={() => act("resume", () => api(`/runs/${runId}/resume`, { method: "POST" }).then(prog.reload), "Resumed")} hint="Run only the tests that were not executed; completed results stay untouched">Resume</Button>}
          {can("editor") && !active && (run.failed + run.blocked > 0) && <Button busy={busy === "rerun"} onClick={() => doRerun("failed")} hint="Start a new run with only the failed and blocked test cases, then compare with this run">Run failed tests again</Button>}
          {latestReport?.has_client_pdf && <Button variant="primary" onClick={() => act("cpdf", () => download(`/reports/${latestReport.id}/download?format=pdf&audience=client`, `qa-report-${run.run_key}-client.pdf`))} hint="The report for your client: no internal settings, AI cost or internal runs">Download client report</Button>}
          {!active && <Menu items={[
            can("editor") && { label: "Re-run all tests", hint: "A new run with every test case of this run", onClick: () => doRerun("all") },
            can("editor") && (run.failed + run.blocked > 0) && { label: "Explain failures again", hint: "Ask the AI to analyse the failures of this run once more",
              onClick: () => act("an", () => api(`/runs/${runId}/analyze?force=true`, { method: "POST" }).then(prog.reload), "Analysis started") },
            can("editor") && { label: "Build a new report", hint: "After you decided results that needed review", onClick: () => act("rep", () => api(`/runs/${runId}/reports`, { method: "POST" }).then(reports.reload), "Report generation started") },
            latestReport?.has_pdf && { label: "Download full PDF", hint: "For your team: includes the AI audit trail and internal details", onClick: () => act("pdf", () => download(`/reports/${latestReport.id}/download?format=pdf`, `qa-report-${run.run_key}.pdf`)) },
            latestReport?.has_json && { label: "Export JSON", hint: "Machine-readable report, for CI and integrations", onClick: () => act("json", () => download(`/reports/${latestReport.id}/download?format=json`, `qa-report-${run.run_key}.json`)) },
          ]} />}
        </div>
      </div>

      {(active || prog.data.jobs.some((j: any) => j.status === "FAILED")) && (
        <Card title="Live progress">
          <Progress value={pct} label={run.progress_message || run.status} />
          <div className="mt-3 flex flex-wrap gap-2">
            {prog.data.jobs.map((j: any) => <span key={j.id} className="flex items-center gap-1 text-xs"><StatusBadge status={j.status} /> {j.type.replace("_", " ").toLowerCase()} {j.attempts > 1 && `(attempt ${j.attempts})`}{j.error && <span className="text-critical" title={j.error}>⚠</span>}</span>)}
          </div>
        </Card>
      )}
      {run.error && <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{run.error}</div>}

      {buckets ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Stat label="Passed" value={buckets.passed || 0} icon={<span aria-hidden className="text-good">✓</span>} sub={`of ${run.total} test cases`} />
          <Stat label="Confirmed defects" value={buckets.application_defect || 0} icon={<span aria-hidden className="text-critical">✕</span>} sub="reproduced by a second check" />
          <Stat label="Possible issues" value={buckets.possible_issue || 0} icon={<span aria-hidden className="text-amber-600">?</span>} sub="not verified, not scored" />
          <Stat label="Not checked" value={buckets.not_checked || 0} icon={<span aria-hidden>–</span>} sub="could not be proven" />
          <Stat label="Needs your decision" value={buckets.needs_review || 0} icon={<span aria-hidden className="text-amber-600">!</span>} sub={(buckets.test_issue || 0) ? `${buckets.test_issue} test issue(s)` : "site or test?"} />
          <Stat label="Not run" value={(buckets.skipped || 0) + (buckets.blocked || 0) + (buckets.environment || 0)} icon={<span aria-hidden>≈</span>} sub={`skipped or blocked · ${fmtMs(run.duration_ms)}`} />
        </div>
      ) : (
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Tests" value={run.total} sub={`${run.completed} done`} />
        <Stat label="Passed" value={run.passed} icon={<span aria-hidden className="text-good">✓</span>} sub={pctOf(run.passed, run.total)} />
        <Stat label="Failed" value={run.failed} icon={<span aria-hidden className="text-critical">✕</span>} sub={pctOf(run.failed, run.total)} />
        <Stat label="Blocked" value={run.blocked} icon={<span aria-hidden className="text-amber-600">!</span>} sub={pctOf(run.blocked, run.total)} />
        <Stat label="Skipped" value={run.skipped} icon={<span aria-hidden>–</span>} sub={pctOf(run.skipped, run.total)} />
        {run.environment > 0 && <Stat label="Environment / noise" value={run.environment} icon={<span aria-hidden>≈</span>} sub={pctOf(run.environment, run.total)} />}
        <Stat label="Duration" value={fmtMs(run.duration_ms)} sub={`${run.config.browser} · ${run.config.viewport} · ${run.config.workers} workers`} />
      </div>
      )}
      {results.data && results.data.length > 0 && (
        <p className="text-xs text-ink-muted">
          {results.data.length} test cases made {totals.total} individual checks: {totals.passed} passed, {totals.failed} failed, across {new Set(results.data.map(conditionOf)).size} test conditions
          · {run.config.browser} · {run.config.viewport} · {run.config.workers} workers · {fmtMs(run.duration_ms)}
        </p>
      )}
      {insights.data?.available && <InsightsPanel data={insights.data} />}
      {!active && <ReviewDecisions runId={runId} canEdit={can("editor")} />}
      {(compareBase || run.parent_run_id) && <Comparison runId={runId} base={compareBase || run.parent_run_id} />}

      <Card title={<span>Test results by test condition <Help text="A test condition is what we verify (e.g. 'Verify email format validation'). Each is covered by test cases, and each test case performs several checks." /></span>} actions={<>
        <Select className="!w-auto" value={groupBy} onChange={(e) => setGroupBy(e.target.value as any)} aria-label="Grouping"><option value="condition">Group by test condition</option><option value="none">No grouping</option></Select>
        <Select className="!w-auto" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} aria-label="Filter by result"><option value="">All results</option>{["PASSED", "FAILED", "BLOCKED", "SKIPPED", "ENVIRONMENT"].map((s) => <option key={s}>{s}</option>)}</Select></>}>
        {!results.data ? <Spinner /> : rows.length === 0 ? <p className="py-6 text-center text-sm text-ink-muted">{active ? "Waiting for first results…" : "No results match the filter."}</p> : (
          <div className="space-y-2">
            {groups.length > 1 && (
              <div className="flex justify-end gap-2 text-xs">
                <button className="text-brand hover:underline" onClick={() => setOpenGroups(Object.fromEntries(groups.map(([c]) => [c, true])))}>Expand all</button>
                <button className="text-brand hover:underline" onClick={() => setOpenGroups(Object.fromEntries(groups.map(([c]) => [c, false])))}>Collapse all</button>
              </div>
            )}
            {groups.map(([cond, rs]) => {
              const failedN = rs.filter((r) => ["FAILED", "BLOCKED"].includes(r.status)).length;
              const ck = rs.reduce((a, r) => [a[0] + r.checks_passed, a[1] + r.checks_total], [0, 0]);
              // Open by default only where something failed; one group (no grouping, or a filter) is always open.
              const isOpen = openGroups[cond] ?? (failedN > 0 || groups.length === 1 || !!statusFilter);
              return (
                <div key={cond} className="rounded-md border border-line">
                  <button type="button" aria-expanded={isOpen} onClick={() => setOpenGroups((g) => ({ ...g, [cond]: !isOpen }))}
                    className="flex w-full flex-wrap items-center gap-2 rounded-md px-3 py-2 text-left hover:bg-surface">
                    <span aria-hidden className={cx("inline-block w-3 text-ink-muted transition-transform", isOpen && "rotate-90")}>›</span>
                    <span aria-hidden className={failedN ? "text-critical" : "text-good"}>{failedN ? "✕" : "✓"}</span>
                    <span className="text-sm font-semibold">{cond}</span>
                    <span className="ml-auto text-xs text-ink-muted">{rs.length} test case{rs.length === 1 ? "" : "s"}{failedN > 0 && <span className="text-critical"> · {failedN} failed</span>} · {ck[0]}/{ck[1]} checks passed</span>
                  </button>
                  {isOpen && <div className="border-t border-line px-1"><Table head={["Test case", "Result", "Checks", "Severity", "What failed", "Duration", "Cause", ""]}>
                    {rs.map((r) => {
                      const a = byResult.get(r.id);
                      return (
                        <tr key={r.id} className={cx("border-b border-line last:border-0 hover:bg-surface", openResult === r.id && "bg-brand-soft")}>
                          <td className="px-2 py-1.5"><span className="mono text-xs text-ink-muted">{r.test_key}</span> {titleOf(r)}{r.attempt > 1 && <div className="text-xs text-ink-muted">attempt {r.attempt}</div>}</td>
                          <td className="px-2 py-1.5"><StatusBadge status={r.status} /></td>
                          <td className="whitespace-nowrap px-2 py-1.5 tabular-nums" title={`${r.checks_passed} passed, ${r.checks_failed} failed, ${r.checks_not_run} not reached`}>
                            <span className="text-good">{r.checks_passed}</span>/{r.checks_total}{r.checks_failed > 0 && <span className="text-critical"> · {r.checks_failed} ✕</span>}</td>
                          <td className="px-2 py-1.5"><SeverityBadge severity={r.severity} /></td>
                          <td className="max-w-md px-2 py-1.5 text-xs">{(r.check_failures || []).slice(0, 3).map((c: any, i: number) => <div key={i} className="truncate text-critical" title={`${c.check}: ${c.error}`}>✕ {c.check}</div>)}
                            {!r.check_failures?.length && r.error_message && <div className="truncate" title={r.error_message}>{r.error_message}</div>}</td>
                          <td className="px-2 py-1.5 tabular-nums">{fmtMs(r.duration_ms)}</td>
                          <td className="px-2 py-1.5">{a && <Badge tone="ai" title={a.root_cause_hypothesis}>{a.classification.replace(/_/g, " ")} · {Math.round(a.confidence * 100)}%</Badge>}</td>
                          <td className="px-2 py-1.5 text-right"><Button size="sm" variant="ghost" hint="See every step and check, evidence, and the AI explanation" onClick={() => setOpenResult(r.id)}>Details</Button></td>
                        </tr>
                      );
                    })}
                  </Table></div>}
                </div>
              );
            })}
          </div>
        )}
      </Card>

      {runAnalysis && (
        <Disclosure title="AI summary of this run" tone="ai" count="AI-inferred">
          <p className="text-sm">{runAnalysis.summary}</p>
          {runAnalysis.details?.clusters?.length > 0 && <>
            <h3 className="mt-3 text-sm font-semibold">Repeated failures with a likely common root cause</h3>
            <ul className="mt-1 space-y-1 text-sm">{runAnalysis.details.clusters.map((c: any, i: number) => <li key={i}><b>{c.title}</b> — {c.test_ids.join(", ")}: {c.common_root_cause} <span className="text-ink-muted">({Math.round(c.confidence * 100)}%)</span></li>)}</ul>
          </>}
          {runAnalysis.details?.missing_coverage?.length > 0 && <details className="mt-3 text-sm"><summary className="cursor-pointer font-semibold">Missing coverage ({runAnalysis.details.missing_coverage.length})</summary><ul className="mt-1 list-disc pl-5">{runAnalysis.details.missing_coverage.map((m: string, i: number) => <li key={i}>{m}</li>)}</ul></details>}
          {runAnalysis.details?.uncertain_conclusions?.length > 0 && <p className="mt-2 text-xs text-amber-800">Uncertain: {runAnalysis.details.uncertain_conclusions.join("; ")}</p>}
        </Disclosure>
      )}
      {recs.data && recs.data.length > 0 && (
        <Disclosure title="Recommendations" tone="ai" count="AI-inferred">
          <div className="grid gap-4 md:grid-cols-2">
            {(["developer", "qa"] as const).map((aud) => (
              <div key={aud}>
                <h3 className="mb-1 text-sm font-semibold">{aud === "qa" ? "QA" : "Developers"}</h3>
                <ul className="space-y-1 text-sm">{groupRecs(recs.data!.filter((r) => r.audience === aud)).map((r, i) => <li key={i}><Badge>{r.priority}</Badge> {r.title} <span className="text-xs text-ink-muted">{r.tests.join(", ")}</span>{r.detail && <div className="text-xs text-ink-muted">{r.detail}</div>}</li>)}</ul>
              </div>
            ))}
          </div>
        </Disclosure>
      )}
      {reports.data && reports.data.length > 0 && (
        <Disclosure title="Report versions" count={reports.data.length}>
          <Table head={["Version", "Status", "Overall", "Generated", ""]}>
            {reports.data.map((r) => (
              <tr key={r.id} className="border-b border-line last:border-0">
                <td className="px-2 py-1.5">v{r.version}</td><td className="px-2 py-1.5"><StatusBadge status={r.status} />{r.error && <div className="text-xs text-critical">{r.error}</div>}</td>
                <td className="px-2 py-1.5">{r.summary?.overall_status}</td><td className="px-2 py-1.5 text-xs">{fmtDate(r.generated_at)}</td>
                <td className="px-2 py-1.5 text-right">
                  {r.has_pdf && <Button hint="Download this version of the report as a PDF" size="sm" variant="ghost" onClick={() => act("p" + r.id, () => download(`/reports/${r.id}/download?format=pdf`, `qa-report-${run.run_key}-v${r.version}.pdf`))}>PDF</Button>}
                  {r.has_json && <Button hint="Download this version of the report as data" size="sm" variant="ghost" onClick={() => act("j" + r.id, () => download(`/reports/${r.id}/download?format=json`, `qa-report-${run.run_key}-v${r.version}.json`))}>JSON</Button>}
                </td>
              </tr>
            ))}
          </Table>
        </Disclosure>
      )}
      {openResult && <ResultModal resultId={openResult} onClose={() => setOpenResult(null)} onRerun={(tcId) => doRerun("selected", [tcId])} />}
    </div>
  );
}

function InsightsPanel({ data }: { data: any }) {
  const qs = data.quality_score || {};
  const v = data.verdict || {};
  const tone = v.level === "ready" ? "text-good" : v.level === "caution" ? "text-amber-700" : "text-critical";
  const ring = qs.grade === "A" || qs.grade === "B" ? "bg-good" : qs.grade === "C" ? "bg-warn" : "bg-critical";
  return (
    <Card title={<span>Release readiness <Help text={qs.basis || "Priority-weighted pass rate minus a severity penalty."} /></span>}>
      <div className="flex flex-wrap items-center gap-5">
        <div className={cx("grid h-24 w-24 place-items-center rounded-full text-white", qs.score == null ? "bg-ink-muted" : ring)}>
          <div className="text-center"><div className="text-3xl font-bold leading-none">{qs.score ?? "–"}</div><div className="text-[11px] font-medium">Grade {qs.grade}</div></div>
        </div>
        <div className="min-w-[240px] flex-1">
          <div className="text-[13px] text-ink-muted">Release verdict</div>
          <div className={cx("text-xl font-bold", tone)}>{v.level === "ready" ? "✓" : v.level === "caution" ? "!" : "✕"} {v.label}</div>
          <div className="text-sm text-ink-soft">{v.reason}</div>
        </div>
      </div>
      {data.areas?.length > 0 && (
        <div className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {data.areas.map((a: any) => (
            <div key={a.key} className="rounded-md border border-line px-3 py-2" title={a.description}>
              <div className="flex items-center justify-between gap-2"><span className="text-sm font-medium">{a.name}</span>
                {a.status === "pass" ? <Badge tone="good">✓ pass</Badge> : a.status === "fail" ? <Badge tone="bad">✕ {a.failed} issue{a.failed === 1 ? "" : "s"}</Badge> : a.needs_review > 0 ? <Badge tone="warn">? needs your decision</Badge> : a.passed > 0 ? <Badge tone="good">✓ pass</Badge> : <Badge>– not run</Badge>}</div>
              <div className="text-xs text-ink-muted">{a.passed}/{a.tests} test cases passed{a.worst_severity && ` · worst: ${a.worst_severity}`}</div>
            </div>
          ))}
        </div>
      )}
      {data.key_findings?.length > 0 && (
        <div className="mt-4">
          <h3 className="mb-1 text-sm font-semibold">Confirmed findings</h3>
          <ol className="space-y-2">
            {data.key_findings.slice(0, 6).map((f: any, i: number) => (
              <li key={i} className="rounded-md border border-line p-2 text-sm">
                <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{i + 1}. {f.headline}</span><SeverityBadge severity={f.severity} />
                  {f.likely_test_issue && <Badge>likely a test issue</Badge>}<span className="text-xs text-ink-muted">{f.area} · {f.tests.join(", ")}</span></div>
                {f.what_it_means && <div className="text-ink-soft"><b>Why it matters:</b> {f.what_it_means}</div>}
                {f.how_to_fix?.[0] && <div className="text-ink-soft"><b>How to fix:</b> {f.how_to_fix[0]}</div>}
              </li>
            ))}
          </ol>
        </div>
      )}
      <div className="mt-4 space-y-2">
        {data.possible_issues?.length > 0 && (
          <Disclosure title="Possible issues, not verified" count={data.possible_issues.length} tone="warn" hint="not counted in the score or verdict">
            <p className="text-xs text-ink-muted">A check reported these, but the second, independent check did not confirm them or has no other way to look.</p>
            <ul className="mt-2 space-y-1 text-xs">{data.possible_issues.map((m: any, i: number) => <li key={i}><span className="mono text-ink-muted">{m.test_id}</span> {m.what} <span className="text-ink-muted">— {m.reason}</span></li>)}</ul>
          </Disclosure>
        )}
        {data.not_checked?.length > 0 && (
          <Disclosure title="Not checked" count={data.not_checked.length} tone="neutral" hint="neither a pass nor a defect">
            <p className="text-xs text-ink-muted">The platform could not prove these either way: the check had nothing to observe, or left no evidence of what its title says.</p>
            <ul className="mt-2 space-y-1 text-xs">{data.not_checked.map((m: any) => <li key={m.test_id}><span className="mono text-ink-muted">{m.test_id}</span> {m.title} <span className="text-ink-muted">— {m.reason}</span></li>)}</ul>
          </Disclosure>
        )}
        {data.test_maintenance?.length > 0 && (
          <Disclosure title="Tests that need fixing" count={data.test_maintenance.length} tone="neutral" hint="the test is wrong, not the site">
            <ul className="space-y-1 text-xs">{data.test_maintenance.map((m: any) => <li key={m.test_id}><span className="mono text-ink-muted">{m.test_id}</span> {m.title} <span className="text-ink-muted">— {m.reason}</span></li>)}</ul>
          </Disclosure>
        )}
      </div>
    </Card>
  );
}

function AuditChecks({ c }: { c: any }) {
  const [open, setOpen] = useState(false);
  const issues = (c.items || []).filter((i: any) => i.status !== "passed");
  return (
    <div className="mt-1 font-sans">
      <button className="text-brand underline-offset-2 hover:underline" onClick={() => setOpen(!open)} aria-expanded={open}>
        {c.total} checks: {c.passed} passed{c.failed ? `, ${c.failed} failed` : ""}{c.warnings ? `, ${c.warnings} warnings` : ""} {open ? "▴" : "▾"}</button>
      {open && <ul className="mt-1 max-h-60 space-y-0.5 overflow-auto">{(open ? c.items : issues).map((i: any, k: number) => (
        <li key={k} className={i.status === "failed" ? "text-critical" : i.status === "warning" ? "text-amber-700" : "text-ink-soft"}>
          {i.status === "failed" ? "✕" : i.status === "warning" ? "!" : "✓"} {i.name} <span className="text-ink-muted">— {i.detail}</span></li>))}</ul>}
    </div>
  );
}

function pctOf(n: number, t: number) {
  return t ? `${Math.round((100 * n) / t)}%` : "";
}

function groupRecs(recs: any[]) {
  const m = new Map<string, any>();
  for (const r of recs) {
    const k = r.title.toLowerCase();
    const g = m.get(k) || { title: r.title, detail: r.detail, priority: r.priority, tests: [] as string[] };
    g.tests = Array.from(new Set([...g.tests, ...(r.related_test_keys || [])]));
    m.set(k, g);
  }
  const rank: any = { critical: 0, high: 1, medium: 2, low: 3 };
  return Array.from(m.values()).sort((a, b) => rank[a.priority] - rank[b.priority]);
}

function Comparison({ runId, base }: { runId: string; base: string }) {
  const { data, error } = useApi<any>(`/runs/${runId}/compare?base_run_id=${base}`);
  if (error) return null;
  if (!data) return <Spinner />;
  const changed = data.tests.filter((t: any) => !["still_passing", "unchanged_other", "not_rerun"].includes(t.change));
  const TONE: any = { new_defects: "bad", still_defects: "bad", passed_after_defect: "good", new_tests: "info", other_changes: "warn" };
  return (
    <Card title={`Regression comparison: ${data.base_run.run_key} → ${data.head_run.run_key}`}>
      <div className="mb-2 flex flex-wrap gap-2 text-sm">{Object.entries(data.summary).map(([k, v]: any) => <Badge key={k} tone={TONE[k] || "neutral"}>{k.replace(/_/g, " ")}: {v}</Badge>)}</div>
      <p className="mb-2 text-xs text-ink-muted">Outcomes as the reports count them (only confirmed defects are failures). “Passed after defect” is evidence the behaviour changed in this run — not proof that a defect is fixed.</p>
      <Table head={["Test", "Change", "Before", "Now", "Version changed"]} empty="No status changes.">
        {changed.map((t: any) => (
          <tr key={t.test_id} className="border-b border-line last:border-0">
            <td className="mono px-2 py-1 text-xs">{t.test_id}</td><td className="px-2 py-1"><Badge tone={TONE[t.change]}>{t.change.replace(/_/g, " ")}</Badge></td>
            <td className="px-2 py-1">{t.base ? t.base.bucket.replace(/_/g, " ") : "—"}</td><td className="px-2 py-1">{t.head ? t.head.bucket.replace(/_/g, " ") : "—"}</td>
            <td className="px-2 py-1">{t.version_changed ? "yes" : ""}</td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

function ResultModal({ resultId, onClose, onRerun }: { resultId: string; onClose: () => void; onRerun: (testCaseId: string) => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const { data, reload } = useApi<any>(`/results/${resultId}`);
  const [shots, setShots] = useState<Record<string, string>>({});
  const [log, setLog] = useState<{ title: string; value: any } | null>(null);
  const { busy, run } = useAction();
  useEffect(() => {
    if (!data) return;
    data.evidence.filter((e: any) => e.kind === "screenshot" || e.kind === "video").forEach((e: any) => blobUrl(`/evidence/${e.id}/download`).then((u) => setShots((s) => ({ ...s, [e.id]: u }))).catch(() => {}));
  }, [data]);
  if (!data) return <Modal open onClose={onClose} title="Result" wide><Spinner /></Modal>;
  const o = data.observed;
  const failing = ["FAILED", "BLOCKED"].includes(o.status);
  const viewJson = (e: any) => run("v" + e.id, async () => setLog({ title: `${e.kind}`, value: await (await api<Response>(`/evidence/${e.id}/download`, { raw: true })).json() }));
  return (
    <Modal open onClose={onClose} title={`${o.test_key} v${o.test_version} — ${data.test_case.title}`} wide>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={o.status} /><SeverityBadge severity={o.severity} />{o.error_type && <Badge>{o.error_type}</Badge>}
          <span className="text-xs text-ink-muted">attempt {o.attempt} · {fmtMs(o.duration_ms)} · {o.environment?.browser} {o.environment?.viewport}</span>
          <div className="ml-auto flex gap-2">
            <Link className="text-sm text-brand" href={`/projects/${project.id}/tests/${o.test_case_id}`}>Open test case</Link>
            {can("editor") && <Button size="sm" onClick={() => onRerun(o.test_case_id)} hint="Run just this test case again in a new run">Re-run this test</Button>}
            {can("editor") && failing && <Button hint="Ask the AI to explain why this test failed" size="sm" busy={busy === "an"} onClick={() => run("an", async () => { await api(`/results/${resultId}/analyze`, { method: "POST" }); setTimeout(reload, 4000); }, "Analysis requested")}>Analyze</Button>}
            {can("editor") && failing && <Button size="sm" busy={busy === "reg"} onClick={() => run("reg", () => api(`/results/${resultId}/regression-test`, { method: "POST" }), "Regression test created (draft)")} hint="Save this scenario as a regression test case (draft) to keep checking it in future runs">Create regression test</Button>}
          </div>
        </div>

        <div className="grid gap-2 sm:grid-cols-4">
          <Stat label="Test condition" value={<span className="text-sm font-medium">{data.test_case.test_condition || "—"}</span>} />
          <Stat label="Checks performed" value={o.checks_total} />
          <Stat label="Checks passed" value={<span className="text-good">{o.checks_passed}</span>} />
          <Stat label="Checks failed" value={<span className={o.checks_failed ? "text-critical" : ""}>{o.checks_failed}</span>} sub={o.checks_not_run ? `${o.checks_not_run} not reached` : undefined} />
        </div>
        {o.check_failures?.length > 0 && (
          <Callout tone="bad" title={`Failed checks in ${o.test_key}`}>
            <ul className="mt-1 space-y-0.5">{o.check_failures.map((c: any, i: number) => <li key={i}><b>Step {c.step_index}:</b> {c.check} — <span className="mono text-xs">{c.error}</span></li>)}</ul>
          </Callout>
        )}
        <section className="rounded-md border border-green-200">
          <div className="border-b border-green-200 bg-green-50 px-3 py-1.5 text-xs font-semibold text-green-800">Observed facts</div>
          <div className="grid gap-2 p-3 text-sm md:grid-cols-2">
            <div><div className="text-xs text-ink-muted">Expected</div>{o.expected}</div>
            <div><div className="text-xs text-ink-muted">Actual</div>{o.actual || "—"}</div>
            {o.failed_step && <div><div className="text-xs text-ink-muted">Failed step</div>{o.failed_step}</div>}
            {o.url && <div><div className="text-xs text-ink-muted">URL</div><span className="mono text-xs">{o.url}</span></div>}
            {o.error_message && <div className="md:col-span-2"><div className="text-xs text-ink-muted">Error</div><span className="mono text-xs">{o.error_message}</span></div>}
            {(o.console_errors.length > 0 || o.network_failures.length > 0 || o.blocked_requests.length > 0) && <div className="md:col-span-2"><Disclosure title="Technical details" count={o.console_errors.length + o.network_failures.length + o.blocked_requests.length} hint="browser messages and requests, for developers"><div className="grid gap-3">
              {o.console_errors.length > 0 && <div className="md:col-span-2"><div className="text-xs text-ink-muted">Console</div><ul className="mono text-xs text-critical">{o.console_errors.slice(0, 6).map((c: any, i: number) => <li key={i}>[{c.type}] {c.text}</li>)}</ul></div>}
              {o.network_failures.length > 0 && <div className="md:col-span-2"><div className="text-xs text-ink-muted">Failed requests</div><ul className="mono text-xs text-critical">{o.network_failures.slice(0, 8).map((n: any, i: number) => <li key={i}>{n.method} {n.url} → {n.status ?? n.error}</li>)}</ul></div>}
              {o.blocked_requests.length > 0 && <div className="md:col-span-2"><div className="text-xs text-ink-muted">Blocked by scope allowlist</div><ul className="mono text-xs">{o.blocked_requests.slice(0, 5).map((n: any, i: number) => <li key={i}>{n.url}</li>)}</ul></div>}
            </div></Disclosure></div>}
            {o.evidence_unavailable_reason && <div className="md:col-span-2 text-xs text-amber-800">Evidence unavailable: {o.evidence_unavailable_reason}</div>}
          </div>
        </section>

        <section>
          <h3 className="mb-1 text-sm font-semibold">Steps</h3>
          <Table head={["#", "Action", "Description", "Status", "Time", "Locator used"]}>
            {data.steps.map((s: any) => (
              <tr key={s.step_index} className={cx("border-b border-line last:border-0", s.status === "failed" && "bg-red-50")}>
                <td className="px-2 py-1 text-xs">{s.step_index}</td><td className="mono px-2 py-1 text-xs">{s.action}</td>
                <td className="px-2 py-1">{s.description}{s.error && <div className="mono text-xs text-critical">{s.error}</div>}</td>
                <td className="px-2 py-1"><StatusBadge status={s.status} /></td><td className="px-2 py-1 text-xs">{fmtMs(s.duration_ms)}</td>
                <td className="mono px-2 py-1 text-xs">{s.locator_used?.used}{s.locator_used?.fallback && <Badge tone="warn">fallback</Badge>}
                  {s.details?.checks && <AuditChecks c={s.details.checks} />}</td>
              </tr>
            ))}
          </Table>
        </section>

        <section>
          <h3 className="mb-1 text-sm font-semibold">Evidence</h3>
          {data.evidence.length === 0 && <p className="text-sm text-ink-muted">No evidence stored{o.evidence_unavailable_reason ? `: ${o.evidence_unavailable_reason}` : " (evidence is captured for failures)."}</p>}
          {data.evidence.filter((e: any) => e.kind === "video").map((e: any) => (
            <figure key={e.id} className="mb-3 rounded border border-line p-1">
              {shots[e.id] ? <video controls preload="metadata" className="w-full rounded" src={shots[e.id]} aria-label={`Video recording of ${o.test_key}`} /> : <Spinner small />}
              <figcaption className="text-xs text-ink-muted">🎬 Video of the whole test ({Math.round(e.size_bytes / 1024)} KB) — use the controls to play, pause and scrub</figcaption>
            </figure>
          ))}
          <div className="grid gap-3 md:grid-cols-2">
            {data.evidence.filter((e: any) => e.kind === "screenshot").map((e: any) => (
              <figure key={e.id} className="rounded border border-line p-1">
                {shots[e.id] ? <img src={shots[e.id]} alt={`Screenshot at step ${e.step_index}`} /> : <Spinner small />}
                <figcaption className="text-xs text-ink-muted">Screenshot · step {e.step_index}{e.meta?.on_failure && " (failure)"} · password fields masked</figcaption>
              </figure>
            ))}
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            {data.evidence.filter((e: any) => e.kind !== "screenshot").map((e: any) => (
              e.kind === "video" ? <Button key={e.id} size="sm" hint="Save the video file (.webm)" onClick={() => run("d" + e.id, () => download(`/evidence/${e.id}/download`, `${o.test_key}-video.webm`))}>Download video</Button> :
              ["console_log", "network_log", "dom_snapshot"].includes(e.kind)
                ? <Button key={e.id} size="sm" busy={busy === "v" + e.id} onClick={() => viewJson(e)}>View {e.kind.replace("_", " ")}</Button>
                : <Button key={e.id} size="sm" onClick={() => run("d" + e.id, () => download(`/evidence/${e.id}/download`, `${o.test_key}-${e.kind}.${e.kind === "trace" ? "zip" : e.kind === "video" ? "webm" : "bin"}`))}>Download {e.kind}</Button>
            ))}
          </div>
          {data.evidence.some((e: any) => e.kind === "trace") && <p className="mt-1 text-xs text-ink-muted">Open traces with <span className="mono">npx playwright show-trace trace.zip</span> or drop the file on trace.playwright.dev (runs locally in your browser).</p>}
        </section>

        {data.attempts.length > 1 && (
          <section><h3 className="mb-1 text-sm font-semibold">Attempts (original results preserved)</h3>
            <ul className="text-sm">{data.attempts.map((a: any) => <li key={a.id}>#{a.attempt} <StatusBadge status={a.status} /> {a.error_type} {a.is_final ? "(final)" : "(retried)"} <span className="text-xs text-ink-muted">{a.error_message}</span></li>)}</ul></section>
        )}

        <section className="rounded-md border border-violet-200">
          <div className="border-b border-violet-200 bg-violet-50 px-3 py-1.5 text-xs font-semibold text-violet-800">AI hypothesis — inferred, verify before acting</div>
          <div className="p-3 text-sm">
            {data.ai_analysis.length === 0 ? <p className="text-ink-muted">{failing ? "Not analyzed yet." : "Analysis is performed for failed and blocked tests."}</p> : data.ai_analysis.slice(0, 1).map((a: any) => (
              <div key={a.id} className="space-y-2">
                <div className="flex flex-wrap items-center gap-2"><Badge tone="ai">{a.classification.replace(/_/g, " ")}</Badge><span>confidence {Math.round(a.confidence * 100)}%</span>{a.is_uncertain && <Badge tone="warn">uncertain</Badge>}<span className="text-xs text-ink-muted">{a.provider}/{a.model} · prompt {a.prompt_version}</span></div>
                <p>{a.summary}</p>
                {a.expected_vs_actual && <p className="text-ink-soft">{a.expected_vs_actual}</p>}
                <p><b>Root-cause hypothesis:</b> {a.root_cause_hypothesis}</p>
                {a.evidence_refs.length > 0 && <p className="mono text-xs">Evidence cited: {a.evidence_refs.join("; ")}</p>}
                {a.details?.uncertainty_reason && <p className="text-xs text-amber-800">{a.details.uncertainty_reason}</p>}
                <div className="grid gap-2 md:grid-cols-2">
                  <div><div className="text-xs font-semibold">Developer actions</div><ul className="list-disc pl-5">{(a.details?.developer_remediation || []).map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></div>
                  <div><div className="text-xs font-semibold">QA actions</div><ul className="list-disc pl-5">{(a.details?.qa_remediation || []).map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></div>
                </div>
              </div>
            ))}
          </div>
        </section>
        <details><summary className="cursor-pointer text-xs text-ink-muted">Executed test version (immutable snapshot)</summary><Json value={data.executed_version} /></details>
      </div>
      <Modal open={!!log} onClose={() => setLog(null)} title={log?.title || ""} wide>
        {log && (log.value?.html !== undefined
          ? <div className="space-y-2"><div className="mono text-xs">{log.value.url} — {log.value.title}</div><pre className="max-h-[500px] overflow-auto whitespace-pre-wrap rounded bg-surface p-3 text-xs">{log.value.visible_text}</pre></div>
          : <Json value={log.value} maxHeight={560} />)}
      </Modal>
    </Modal>
  );
}


// "Needs review": results the platform could not decide. A person records whether the site or the test is wrong;
// the decision (with who and when) appears in the next report.
function ReviewDecisions({ runId, canEdit }: { runId: string; canEdit: boolean }) {
  const { data, reload } = useApi<any[]>(`/runs/${runId}/outcomes`);
  const { busy, run } = useAction();
  const [notes, setNotes] = useState<Record<string, string>>({});
  const items = (data || []).filter((o) => o.platform_bucket === "needs_review");
  if (!items.length) return null;
  const decide = (o: any, decision: string) => run(o.result_id + decision, async () => {
    await api(`/results/${o.result_id}/review`, { body: { decision, note: notes[o.result_id] || "" } });
    reload();
  }, "Decision saved. Click “New report” to include it in the report.");
  const undo = (o: any) => run(o.result_id + "undo", async () => { await api(`/results/${o.result_id}/review`, { method: "DELETE" }); reload(); },
    "Decision removed. Click “New report” to update the report.");
  const open = items.filter((o) => !o.review).length;
  return (
    <Card title={`Needs review — your decision (${open} open of ${items.length})`}>
      <p className="mb-2 text-sm text-ink-muted">The platform could not tell whether the site or the test is wrong. Check each one in the site,
        then record your decision. It appears in the next report, with your name and the date.</p>
      <Table head={["Test", "Why it needs review", "Your decision"]} empty="Nothing needs review.">
        {items.map((o) => (
          <tr key={o.result_id} className="border-b border-line align-top last:border-0">
            <td className="px-2 py-1.5"><span className="mono text-xs">{o.test_key}{o.profile ? ` [${o.profile}]` : ""}</span><div className="text-sm">{o.title}</div></td>
            <td className="px-2 py-1.5 text-xs">{o.reason}</td>
            <td className="px-2 py-1.5 text-sm">
              {o.review ? (
                <div><Badge tone={o.review.decision === "defect" ? "bad" : "info"}>{o.review.decision === "defect" ? "Site is wrong: confirmed defect" : "Test is wrong: test issue"}</Badge>
                  <div className="text-xs text-ink-muted">{o.review.by} · {fmtDate(o.review.at)}{o.review.note ? ` · ${o.review.note}` : ""}</div>
                  {canEdit && <Button hint="Remove your decision so the result needs review again" size="sm" variant="ghost" busy={busy === o.result_id + "undo"} onClick={() => undo(o)}>Undo</Button>}</div>
              ) : canEdit ? (
                <div className="space-y-1">
                  <Input placeholder="Note (optional)" value={notes[o.result_id] || ""} onChange={(e) => setNotes({ ...notes, [o.result_id]: e.target.value })} />
                  <div className="flex flex-wrap gap-1">
                    <Button hint="Record that the website is wrong: the result counts as a confirmed defect in the next report" size="sm" variant="danger" busy={busy === o.result_id + "defect"} onClick={() => decide(o, "defect")}>Site is wrong (defect)</Button>
                    <Button hint="Record that the test is wrong: the result does not count against the website" size="sm" busy={busy === o.result_id + "test_issue"} onClick={() => decide(o, "test_issue")}>Test is wrong (test issue)</Button>
                  </div></div>
              ) : <span className="text-ink-muted">Open</span>}
            </td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}
