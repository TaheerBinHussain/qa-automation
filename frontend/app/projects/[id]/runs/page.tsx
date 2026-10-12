"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";
import { ACTIVE_RUN, fmtDate, fmtMs, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { TrendChart } from "@/components/TrendChart";
import { Badge, Button, Card, Check, Empty, Field, Input, Modal, Select, Spinner, StatusBadge, Table, useAction, Disclosure } from "@/components/ui";

export default function Runs() {
  const { project } = useProject();
  const { can } = useMe();
  const router = useRouter();
  const runs = useApi<any[]>(`/projects/${project.id}/runs`, { interval: 4000, pollWhile: (rs) => rs.some((r) => ACTIVE_RUN.includes(r.status)) });
  const trend = useApi<any[]>(`/projects/${project.id}/runs/trend?limit=20`);
  const [start, setStart] = useState(false);
  const [cmp, setCmp] = useState<{ base: string; head: string }>({ base: "", head: "" });
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div><h2 className="text-lg font-semibold">Test runs</h2>
          <p className="text-sm text-ink-muted">Each run executes your approved test cases, performs every check, collects evidence, explains failures and produces a report.</p></div>
        {can("editor") && <Button variant="primary" hint="Execute the approved test cases in isolated browsers" onClick={() => setStart(true)}>Start test run</Button>}
      </div>
      {trend.data && trend.data.length > 0 && (
        <Card title="Run history — result mix per run">
          <TrendChart data={trend.data} onSelect={(id) => router.push(`/projects/${project.id}/runs/${id}`)} />
        </Card>
      )}
      <Card title="All runs" actions={runs.data && runs.data.length > 1 && (
        <div className="flex items-center gap-2 text-sm">
          <Select value={cmp.base} onChange={(e) => setCmp({ ...cmp, base: e.target.value })}><option value="">Base run</option>{runs.data.map((r) => <option key={r.id} value={r.id}>{r.run_key}</option>)}</Select>
          <span>vs</span>
          <Select value={cmp.head} onChange={(e) => setCmp({ ...cmp, head: e.target.value })}><option value="">Compare run</option>{runs.data.map((r) => <option key={r.id} value={r.id}>{r.run_key}</option>)}</Select>
          <Button hint="Show what changed between this run and the one before" size="sm" disabled={!cmp.base || !cmp.head || cmp.base === cmp.head} onClick={() => router.push(`/projects/${project.id}/runs/${cmp.head}?compare=${cmp.base}`)}>Compare</Button>
        </div>
      )}>
        {!runs.data ? <Spinner /> : runs.data.length === 0 ? <Empty title="No runs yet">Approve test cases, then start a run.</Empty> : (
          <Table head={["Run", "Status", "Started by", "Total", "Passed", "Failed", "Blocked", "Skipped", "Duration", "Started"]}>
            {runs.data.map((r) => (
              <tr key={r.id} className="border-b border-line last:border-0 hover:bg-surface">
                <td className="px-2 py-1.5"><Link className="mono text-brand" href={`/projects/${project.id}/runs/${r.id}`}>{r.run_key}</Link>{r.parent_run_id && <div className="text-xs text-ink-muted">re-run</div>}</td>
                <td className="px-2 py-1.5"><StatusBadge status={r.status} />{ACTIVE_RUN.includes(r.status) && <div className="text-xs text-ink-muted">{r.completed}/{r.total}</div>}</td>
                <td className="px-2 py-1.5">{({ manual: "a person", api: "a script (API)", automatic: "Run everything", schedule: "the schedule", rerun: "a re-run" } as Record<string, string>)[r.trigger] || r.trigger}</td>
                <td className="px-2 py-1.5 tabular-nums">{r.total}</td>
                <td className="px-2 py-1.5 tabular-nums">{r.passed}</td>
                <td className="px-2 py-1.5 tabular-nums">{r.failed}</td>
                <td className="px-2 py-1.5 tabular-nums">{r.blocked}</td>
                <td className="px-2 py-1.5 tabular-nums">{r.skipped}</td>
                <td className="px-2 py-1.5">{fmtMs(r.duration_ms)}</td>
                <td className="px-2 py-1.5 text-xs">{fmtDate(r.started_at || r.created_at)}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      {start && <StartRun onClose={() => setStart(false)} onStarted={(id) => router.push(`/projects/${project.id}/runs/${id}`)} />}
    </div>
  );
}

function StartRun({ onClose, onStarted }: { onClose: () => void; onStarted: (id: string) => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const envs = useApi<any[]>(`/projects/${project.id}/environments`);
  const tests = useApi<any[]>(`/projects/${project.id}/tests`);
  const s = project.settings;
  const [f, setF] = useState<any>({ environment_id: "", workers: s.workers, retries: s.retries, screenshot_every_step: s.screenshot_every_step, video_enabled: s.video_enabled, browser: "", include_destructive: false });
  const { busy, run } = useAction();
  const runnable = tests.data?.filter((t) => ["approved", "passed", "failed", "blocked", "skipped"].includes(t.status)) || [];
  const enabled = runnable.filter((t) => t.is_enabled);
  const destructive = runnable.filter((t) => t.is_destructive);
  return (
    <Modal open onClose={onClose} title="Start test run">
      <div className="space-y-3">
        <p className="text-sm">{enabled.length} approved & enabled test(s) will run in isolated browser contexts. {runnable.length - enabled.length > 0 && <span className="text-ink-muted">{runnable.length - enabled.length} disabled.</span>}</p>
        {enabled.length === 0 && <p className="text-sm text-critical">No approved tests. Approve test cases on the Test cases tab first.</p>}
        <Field label="Environment"><Select value={f.environment_id} onChange={(e) => setF({ ...f, environment_id: e.target.value })}><option value="">Default</option>{envs.data?.map((e) => <option key={e.id} value={e.id}>{e.name} — {e.base_url}</option>)}</Select></Field>
        <Disclosure title="Options for this run" hint="workers, retries, browser, evidence">
          <div className="space-y-3">
            <div className="grid grid-cols-3 gap-2">
              <Field label="Parallel workers"><Input type="number" min={1} max={16} value={f.workers} onChange={(e) => setF({ ...f, workers: +e.target.value })} /></Field>
              <Field label="Retries (transient)"><Input type="number" min={0} max={5} value={f.retries} onChange={(e) => setF({ ...f, retries: +e.target.value })} /></Field>
              <Field label="Browser"><Select value={f.browser} onChange={(e) => setF({ ...f, browser: e.target.value })}><option value="">Environment default</option><option>chromium</option><option>firefox</option><option>webkit</option></Select></Field>
            </div>
            <Check label="Screenshot every step" checked={f.screenshot_every_step} onChange={(v) => setF({ ...f, screenshot_every_step: v })} />
            <Check label="Record video" hint="Uses more storage" checked={f.video_enabled} onChange={(v) => setF({ ...f, video_enabled: v })} />
          </div>
        </Disclosure>
        {destructive.length > 0 && can("admin") && <Check label={`Include ${destructive.length} destructive test(s)`} hint="Deletes data / places orders / changes account state. Only on disposable environments." checked={f.include_destructive} onChange={(v) => setF({ ...f, include_destructive: v })} />}
        {destructive.length > 0 && <Badge tone="warn">{destructive.length} destructive test(s) excluded by default</Badge>}
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabledReason={enabled.length === 0 && !f.include_destructive ? "there is no approved, enabled test case to run: generate or approve tests first" : false} busy={busy === "s"} onClick={() => run("s", async () => {
            const body: any = { ...f, environment_id: f.environment_id || null, browser: f.browser || null };
            const r = await api(`/projects/${project.id}/runs`, { body });
            onStarted(r.id);
          })}>Start run</Button></div>
      </div>
    </Modal>
  );
}
