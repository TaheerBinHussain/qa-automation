"use client";
import Link from "next/link";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { ACTIVE_JOB, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Card, Check, Empty, Field, Help, Input, Modal, Progress, Select, Spinner, StatusBadge, Table, Textarea, useAction , cx } from "@/components/ui";

const CATS = ["functional", "validation", "negative", "boundary", "navigation", "security", "regression", "authentication", "session",
  "error_handling", "responsive", "api", "accessibility", "performance", "seo", "content", "links"];
const nChecks = (t: any) => (t.steps || []).filter((s: any) => String(s.action).startsWith("assert_") || String(s.action).startsWith("audit_")).length;

const ORIGIN: Record<string, string> = { heuristic: "rule-based", ai_generated: "AI-written", ai_explored: "AI-explored", manual: "by hand", imported: "imported", api_spec: "from the API spec" };
const JOB: Record<string, string> = { DISCOVERY: "Mapping the site", TEST_GENERATION: "Writing test cases", TEST_VALIDATION: "Checking the new test cases", REQUIREMENT_PROCESSING: "Reading your documents" };

export default function Tests() {
  const { project } = useProject();
  const { can } = useMe();
  const [filters, setFilters] = useState({ status: "", category: "", priority: "", origin: "", q: "" });
  const qs = new URLSearchParams(Object.entries(filters).filter(([, v]) => v) as any).toString();
  const tests = useApi<any[]>(`/projects/${project.id}/tests?${qs}`);
  const jobs = useApi<any[]>(`/projects/${project.id}/jobs?limit=20`, {
    interval: 2500,
    pollWhile: (js) => js.some((j) => ["DISCOVERY", "TEST_GENERATION", "TEST_VALIDATION", "REQUIREMENT_PROCESSING"].includes(j.job_type) && ACTIVE_JOB.includes(j.status)),
  });
  const summary = useApi<any>(`/projects/${project.id}/generation-summary`);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [gen, setGen] = useState(false);
  const [create, setCreate] = useState(false);
  const [grouped, setGrouped] = useState(true);
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const { busy, run } = useAction();
  const activeGen = jobs.data?.find((j) => ["DISCOVERY", "TEST_GENERATION", "TEST_VALIDATION", "REQUIREMENT_PROCESSING"].includes(j.job_type) && ACTIVE_JOB.includes(j.status));
  const needConversion = (tests.data || []).filter((t) => (t.tags || []).includes("needs_conversion")).length;
  const activeId = activeGen?.id;
  const prevActive = useRef<string | undefined>(undefined);
  useEffect(() => {
    // Refresh the list once a generation/validation pipeline finishes.
    if (prevActive.current && !activeId) { tests.reload(); summary.reload(); }
    prevActive.current = activeId;
  }, [activeId]); // eslint-disable-line react-hooks/exhaustive-deps

  const rows = tests.data || [];
  const allSel = rows.length > 0 && rows.every((t) => sel.has(t.id));
  const selDrafts = rows.filter((t) => sel.has(t.id) && t.status === "draft").length;
  const filtering = Object.values(filters).some(Boolean);
  // A long plan opens as a list of test conditions; a short one, or a filtered one, shows its test cases straight away.
  const groupOpen = (c: string) => openGroups[c] ?? (rows.length <= 30 || filtering);
  const condOf = (t: any) => t.test_condition || "Other";
  const conds = Array.from(new Set(rows.map(condOf)));
  const setGroup = (c: string, on: boolean) => setSel((cur) => { const n = new Set(cur); rows.filter((t) => condOf(t) === c).forEach((t) => on ? n.add(t.id) : n.delete(t.id)); return n; });
  const toggle = (id: string) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const conflicts = useMemo(() => summary.data?.validation_job?.output?.conflicts || [], [summary.data]);
  const val = summary.data?.validation_job?.output;
  return (
    <div className="space-y-4">
      <Card title={<span>Test plan <Help text="Test conditions (what we verify) are covered by test cases (scenario + input + expected result). Each test case performs several checks. Generated test cases are drafts until you approve them." /></span>} actions={can("editor") && <>
        <Button size="sm" hint="Write a test case yourself" onClick={() => setCreate(true)}>New manual test case</Button>
        <Button size="sm" hint="Find test cases that repeat the same steps and reject the extra copies" busy={busy === "dedupe"} onClick={() => run("dedupe", async () => { const r = await api(`/projects/${project.id}/tests/deduplicate`, { method: "POST" }); tests.reload(); return r; }, "Deduplication complete")}>Remove duplicates</Button>
        {needConversion > 0 && <Button size="sm" hint="Let the AI turn imported 'Test case | Input | Expected result' rows into executable browser steps" disabledReason={activeGen ? "another job is running" : false}
          busy={busy === "conv"} onClick={() => run("conv", async () => { await api(`/projects/${project.id}/tests/convert`, { method: "POST" }); jobs.reload(); }, "Conversion started")}>Convert {needConversion} imported with AI</Button>}
        <Button size="sm" variant="primary" disabledReason={activeGen ? "discovery or generation is already running" : false} hint="Create test conditions and test cases from the discovered application and your requirements" onClick={() => setGen(true)}>Generate test plan</Button>
      </>}>
        {activeGen ? <Progress value={activeGen.progress} label={`${JOB[activeGen.job_type] || "Working"}: ${activeGen.progress_message || String(activeGen.status).toLowerCase()}`} /> : (
          <div className="flex flex-wrap gap-2 text-sm">
            {summary.data?.by_origin && Object.entries(summary.data.by_origin).map(([k, v]: any) => <Badge key={k} tone={k === "ai_generated" || k === "ai_explored" ? "ai" : "neutral"}>{v} {ORIGIN[k] || k.replace("_", " ")}</Badge>)}
            {rows.length > 0 && <span className="text-ink-muted">{new Set(rows.map((t) => t.test_condition || "Other")).size} test conditions · {rows.length} test cases · {rows.reduce((a, t) => a + nChecks(t), 0)} checks designed.</span>}
            {needConversion > 0 && <Badge tone="warn">{needConversion} imported test case(s) need conversion to steps</Badge>}
            {val && <span className="text-ink-muted">Last generation: {val.created?.length ?? 0} created · {val.duplicates?.length ?? 0} duplicates removed · {val.rejected?.length ?? 0} invalid AI outputs rejected</span>}
          </div>
        )}
        {summary.data?.generation_job?.output?.llm_error && <p className="mt-2 text-xs text-amber-800">LLM unavailable ({summary.data.generation_job.output.llm_error}); the rule-based generator was used.</p>}
        {conflicts.length > 0 && (
          <details className="mt-3 rounded border border-amber-200 bg-amber-50 p-2 text-sm" open>
            <summary className="cursor-pointer font-medium text-amber-900">{conflicts.length} requirement conflict(s) with observed behaviour — review before approving</summary>
            <ul className="mt-2 space-y-1">{conflicts.map((c: any, i: number) => <li key={i}><b>{c.requirement_ref}</b>: requirement says “{c.requirement_says}”, observed “{c.observed_behavior}”. {c.description}</li>)}</ul>
          </details>
        )}
      </Card>
      <Card title={`Test cases (${rows.length})`} actions={<>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={grouped} onChange={(e) => setGrouped(e.target.checked)} /> Group by test condition</label>
        {grouped && conds.length > 1 && <Button size="sm" variant="ghost" onClick={() => { const allOpen = conds.every(groupOpen); setOpenGroups(Object.fromEntries(conds.map((c) => [c, !allOpen]))); }}>{conds.every(groupOpen) ? "Collapse all" : "Expand all"}</Button>}
        {can("editor") && sel.size === 0 && rows.some((t) => t.status === "draft") && <Button size="sm" hint="Select all draft test cases for review and approval" onClick={() => setSel(new Set(rows.filter((t) => t.status === "draft" && !t.is_destructive).map((t) => t.id)))}>Select all drafts</Button>}
        {sel.size > 0 && <span className="text-xs text-ink-muted">{sel.size} selected</span>}
        {sel.size > 0 && <Button hint="Untick every selected test case" size="sm" variant="ghost" onClick={() => setSel(new Set())}>Clear selection</Button>}
        {can("editor") && sel.size > 0 && (
        <Button size="sm" variant="primary" busy={busy === "approve"} disabledReason={selDrafts === 0 ? "none of the selected test cases is a draft; only drafts wait for approval" : false} onClick={() => run("approve", async () => {
          const r = await api(`/projects/${project.id}/tests/approve`, { body: { test_case_ids: rows.filter((t) => sel.has(t.id) && t.status === "draft").map((t) => t.id) } });
          setSel(new Set()); tests.reload();
          if (r.skipped.length) throw new Error(`${r.approved.length} approved; ${r.skipped.length} skipped: ${r.skipped.slice(0, 3).map((s: any) => s.test_id + " (" + s.reason + ")").join(", ")}`);
        }, "Approved")}>Approve {selDrafts} draft{selDrafts === 1 ? "" : "s"}</Button>
      )}</>}>
        <div className="mb-3 grid gap-2 md:grid-cols-5">
          <Input placeholder="Search title or ID" value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} />
          <Select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}><option value="">All statuses</option>{["draft", "approved", "passed", "failed", "blocked", "skipped", "rejected"].map((s) => <option key={s}>{s}</option>)}</Select>
          <Select value={filters.category} onChange={(e) => setFilters({ ...filters, category: e.target.value })}><option value="">All categories</option>{CATS.map((s) => <option key={s}>{s}</option>)}</Select>
          <Select value={filters.priority} onChange={(e) => setFilters({ ...filters, priority: e.target.value })}><option value="">All priorities</option>{["P0", "P1", "P2", "P3"].map((s) => <option key={s}>{s}</option>)}</Select>
          <Select value={filters.origin} onChange={(e) => setFilters({ ...filters, origin: e.target.value })}><option value="">All origins</option>{["ai_generated", "ai_explored", "heuristic", "manual", "imported", "api_spec"].map((s) => <option key={s} value={s}>{ORIGIN[s]}</option>)}</Select>
        </div>
        {!tests.data ? <Spinner /> : rows.length === 0 ? <Empty title="No test cases">Run discovery, then generate the test plan.</Empty> : (
          <Table head={[<input key="a" type="checkbox" aria-label="Select all" checked={allSel} onChange={() => setSel(allSel ? new Set() : new Set(rows.map((t) => t.id)))} />, "ID", "Test case", "Checks", "Category", "Prio", "Status", "Written by", "Confidence", "Flags"]}>
            {(grouped ? [...rows].sort((a, b) => (a.test_condition || "~").localeCompare(b.test_condition || "~") || a.test_key.localeCompare(b.test_key)) : rows).map((t, i, arr) => (<Fragment key={t.id}>
              {grouped && (i === 0 || condOf(arr[i - 1]) !== condOf(t)) && (() => {
                const c = condOf(t), mine = arr.filter((x) => condOf(x) === c), open = groupOpen(c);
                const failed = mine.filter((x) => x.status === "failed").length, drafts = mine.filter((x) => x.status === "draft").length;
                const picked = mine.filter((x) => sel.has(x.id)).length;
                return (
                  <tr className="border-b border-line bg-surface">
                    <td className="px-2 py-1.5"><input type="checkbox" aria-label={`Select all in ${c}`} checked={picked === mine.length} ref={(el) => { if (el) el.indeterminate = picked > 0 && picked < mine.length; }} onChange={() => setGroup(c, picked !== mine.length)} /></td>
                    <td colSpan={9} className="p-0">
                      <button type="button" aria-expanded={open} onClick={() => setOpenGroups((g) => ({ ...g, [c]: !open }))} className="flex w-full flex-wrap items-center gap-2 px-2 py-1.5 text-left text-sm hover:bg-line/40">
                        <span aria-hidden className={cx("inline-block w-3 text-ink-muted transition-transform", open && "rotate-90")}>›</span>
                        <span className="font-semibold">{c}</span>
                        <span className="text-xs font-normal text-ink-muted">{mine.length} test case{mine.length === 1 ? "" : "s"}</span>
                        {failed > 0 && <Badge tone="bad">{failed} failed</Badge>}
                        {drafts > 0 && <Badge tone="warn">{drafts} draft{drafts === 1 ? "" : "s"}</Badge>}
                      </button>
                    </td>
                  </tr>);
              })()}
              {(!grouped || groupOpen(condOf(t))) && (
              <tr key={t.id} className="border-b border-line last:border-0 hover:bg-surface">
                <td className="px-2 py-1.5"><input type="checkbox" aria-label={`Select ${t.test_key}`} checked={sel.has(t.id)} onChange={() => toggle(t.id)} /></td>
                <td className="mono whitespace-nowrap px-2 py-1.5 text-xs"><Link className="text-brand" href={`/projects/${project.id}/tests/${t.id}`}>{t.test_key}</Link>{t.current_version > 1 && <span className="ml-1 text-ink-muted">v{t.current_version}</span>}</td>
                <td className="px-2 py-1.5"><Link href={`/projects/${project.id}/tests/${t.id}`} className="hover:text-brand">{t.title}</Link>
                  {!grouped && t.test_condition && <div className="text-xs text-ink-muted">{t.test_condition}</div>}</td>
                <td className="px-2 py-1.5 tabular-nums" title="Number of checks (verifications) this test case performs">{nChecks(t)}</td>
                <td className="px-2 py-1.5">{t.category}</td>
                <td className="px-2 py-1.5">{t.priority}</td>
                <td className="px-2 py-1.5"><StatusBadge status={t.status} />{(t as any).approval_mode === "auto" && <div className="text-[10px] text-ink-muted">auto-approved</div>}</td>
                <td className="px-2 py-1.5"><Badge tone={t.origin === "ai_generated" || t.origin === "ai_explored" ? "ai" : "neutral"}>{ORIGIN[t.origin] || t.origin.replace("_", " ")}</Badge></td>
                <td className="px-2 py-1.5 tabular-nums">{Math.round(t.confidence * 100)}%</td>
                <td className="space-x-1 px-2 py-1.5">
                  {t.is_destructive && <Badge tone="bad" title="Destructive — disabled by default">destructive</Badge>}
                  {!t.is_enabled && !t.is_destructive && <Badge>disabled</Badge>}
                  {t.inferred_items.length > 0 && <Badge tone="warn" title={t.inferred_items.join("\n")}>{t.inferred_items.length} inferred</Badge>}
                  {t.validation_issues.length > 0 && <Badge tone="bad" title={t.validation_issues.join("\n")}>{t.validation_issues.length} issue(s)</Badge>}
                  {t.conflicts.length > 0 && <Badge tone="warn">conflict</Badge>}
                  {t.duplicate_of && <Badge>dup of {t.duplicate_of}</Badge>}
                  {(t.tags || []).includes("needs_conversion") && <Badge tone="warn" title="Imported without executable steps — use 'Convert with AI' or edit it">needs steps</Badge>}
                </td>
              </tr>)}
            </Fragment>))}
          </Table>
        )}
      </Card>
      <GenerateModal open={gen} onClose={() => setGen(false)} onStarted={() => { setGen(false); jobs.reload(); }} />
      <CreateModal open={create} onClose={() => setCreate(false)} onCreated={() => { setCreate(false); tests.reload(); }} />
    </div>
  );
}

function GenerateModal({ open, onClose, onStarted }: any) {
  const { project } = useProject();
  const [f, setF] = useState({ max_tests: project.settings.max_tests_per_generation || 40, include_baseline: true, focus: "", replace_drafts: false });
  const { busy, run } = useAction();
  return (
    <Modal open={open} onClose={onClose} title="Generate test plan">
      <div className="space-y-3">
        <p className="text-sm text-ink-muted">Uses the latest Application Map plus active requirements. AI output is validated against the JSON schema and the Application Map; anything not observed is labelled <i>inferred</i>. Generated tests are drafts until you approve them.</p>
        <Field label="Target number of AI tests"><Input type="number" min={1} max={300} value={f.max_tests} onChange={(e) => setF({ ...f, max_tests: +e.target.value })} /></Field>
        <Field label="Focus (optional)" hint="e.g. “checkout validation and cart edge cases”"><Textarea rows={2} value={f.focus} onChange={(e) => setF({ ...f, focus: e.target.value })} /></Field>
        <Check label="Include rule-based baseline coverage" hint="Deterministic smoke, navigation, validation and boundary tests alongside AI tests" checked={f.include_baseline} onChange={(v) => setF({ ...f, include_baseline: v })} />
        <Check label="Regenerate: replace un-approved machine drafts" hint="Approved, manual and imported tests are kept" checked={f.replace_drafts} onChange={(v) => setF({ ...f, replace_drafts: v })} />
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
          <Button hint="Start creating test cases now" variant="primary" busy={busy === "g"} onClick={() => run("g", async () => { await api(`/projects/${project.id}/tests/${f.replace_drafts ? "regenerate" : "generate"}`, { body: f }); onStarted(); }, "Generation started")}>Generate</Button></div>
      </div>
    </Modal>
  );
}

function CreateModal({ open, onClose, onCreated }: any) {
  const { project } = useProject();
  const [f, setF] = useState({ title: "", category: "functional", priority: "P2", expected_result: "", target_url: "/", steps: '[\n  {"action": "goto", "value": "/"},\n  {"action": "assert_http_ok"}\n]' });
  const { busy, run } = useAction();
  return (
    <Modal open={open} onClose={onClose} title="New manual test" wide>
      <div className="grid gap-3 md:grid-cols-2">
        <Field label="Title"><Input value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Category"><Select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>{CATS.map((c) => <option key={c}>{c}</option>)}</Select></Field>
          <Field label="Priority"><Select value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>{["P0", "P1", "P2", "P3"].map((c) => <option key={c}>{c}</option>)}</Select></Field>
        </div>
        <Field label="Expected result"><Textarea rows={2} value={f.expected_result} onChange={(e) => setF({ ...f, expected_result: e.target.value })} /></Field>
        <Field label="Target URL"><Input value={f.target_url} onChange={(e) => setF({ ...f, target_url: e.target.value })} /></Field>
        <div className="md:col-span-2"><Field label="Steps (JSON)" hint="Edit visually after creating."><Textarea rows={8} className="mono" value={f.steps} onChange={(e) => setF({ ...f, steps: e.target.value })} /></Field></div>
        <div className="flex justify-end gap-2 md:col-span-2"><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy === "c"} onClick={() => run("c", async () => {
            let steps; try { steps = JSON.parse(f.steps); } catch { throw new Error("Steps must be valid JSON"); }
            await api(`/projects/${project.id}/tests`, { body: { ...f, steps } }); onCreated();
          }, "Test created")}>Create</Button></div>
      </div>
    </Modal>
  );
}
