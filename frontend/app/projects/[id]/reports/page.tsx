"use client";
import Link from "next/link";
import { download } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Card, Disclosure, Empty, Menu, PageIntro, Spinner, StatusBadge, useAction } from "@/components/ui";

const VERDICT: Record<string, [string, string]> = {
  PASSED: ["good", "All tests passed"], "PASSED WITH FAILURES": ["warn", "Passed with findings"], FAILED: ["bad", "Failed"],
  BLOCKED: ["warn", "Could not be judged"], "NOT VALID": ["neutral", "Run not valid"],
};

export default function Reports() {
  const { project } = useProject();
  const { data } = useApi<any[]>(`/projects/${project.id}/reports`);
  const { busy, run } = useAction();
  if (!data) return <Spinner />;
  // The API lists newest first; the first report of each run is its current version.
  const byRun = new Map<string, any[]>();
  for (const r of data) byRun.set(r.run_id, [...(byRun.get(r.run_id) || []), r]);
  const get = (r: any, what: "client" | "full" | "json") => run(what + r.id, () => download(
    `/reports/${r.id}/download?format=${what === "json" ? "json" : "pdf"}${what === "client" ? "&audience=client" : ""}`,
    `qa-report-${r.run_key}-v${r.version}${what === "client" ? "-client" : ""}.${what === "json" ? "json" : "pdf"}`));
  return (
    <div className="space-y-4">
      <PageIntro title="Reports">A report is built at the end of every run. The client report leaves out internal settings and AI cost; the full PDF is for your own team.</PageIntro>
      {byRun.size === 0 ? <Empty title="No reports yet">Start a run on the Discovery or Runs page: its report appears here when it finishes.</Empty> : (
        <div className="space-y-3">
          {Array.from(byRun.values()).map(([r, ...older]) => {
            const [tone, label] = VERDICT[r.summary?.overall_status] || ["neutral", r.summary?.overall_status || "—"];
            return (
              <Card key={r.id}>
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  <div className="min-w-[12rem]">
                    <Link className="mono font-semibold text-brand hover:underline" href={`/projects/${project.id}/runs/${r.run_id}`}>{r.run_key}</Link>
                    <div className="text-xs text-ink-muted">{fmtDate(r.generated_at)}{r.version > 1 && ` · version ${r.version}`}</div>
                  </div>
                  {r.status === "ready" ? <Badge tone={tone}>{label}</Badge> : <StatusBadge status={r.status} />}
                  <span className="text-sm text-ink-muted">{r.summary?.total ?? "—"} test cases</span>
                  <div className="ml-auto flex flex-wrap items-center gap-2">
                    <Link className="text-sm text-brand hover:underline" href={`/projects/${project.id}/runs/${r.run_id}`}>See results</Link>
                    {r.has_client_pdf && <Button variant="primary" busy={busy === "client" + r.id} hint="The report to send to your client (PDF)" onClick={() => get(r, "client")}>Download client report</Button>}
                    <Menu items={[
                      r.has_pdf && { label: "Download full PDF", hint: "For your team: includes the AI audit trail and internal details", onClick: () => get(r, "full") },
                      r.has_json && { label: "Export JSON", hint: "Machine-readable report, for CI and integrations", onClick: () => get(r, "json") },
                    ]} />
                  </div>
                </div>
                {r.error && <p className="mt-2 text-sm text-critical">{r.error}</p>}
                {older.length > 0 && (
                  <Disclosure className="mt-3" title="Earlier versions of this report" count={older.length} hint="built before decisions or re-analysis">
                    <ul className="space-y-1 text-sm">
                      {older.map((o) => (
                        <li key={o.id} className="flex flex-wrap items-center gap-3">
                          <span>Version {o.version}</span><span className="text-xs text-ink-muted">{fmtDate(o.generated_at)}</span>
                          <span className="ml-auto flex gap-1">
                            {o.has_client_pdf && <Button size="sm" variant="ghost" onClick={() => get(o, "client")}>Client report</Button>}
                            {o.has_pdf && <Button size="sm" variant="ghost" onClick={() => get(o, "full")}>Full PDF</Button>}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </Disclosure>
                )}
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
