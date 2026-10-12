"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Card, Field, Input, Json, Select, Spinner, StatusBadge, Table, Textarea, useAction, useConfirm, Disclosure, Menu } from "@/components/ui";

const ACTIONS = ["goto", "click", "dblclick", "fill", "clear", "type", "select_option", "check", "uncheck", "press", "hover", "upload_file",
  "wait_for", "wait_for_url", "wait", "go_back", "go_forward", "reload", "set_viewport", "clear_cookies", "scroll_into_view", "screenshot",
  "assert_visible", "assert_hidden", "assert_text", "assert_not_text", "assert_url", "assert_title", "assert_value", "assert_enabled",
  "assert_disabled", "assert_checked", "assert_unchecked", "assert_count", "assert_attribute", "assert_no_console_errors", "assert_http_ok",
  "assert_validation_message", "api_request", "audit_accessibility", "audit_performance", "audit_seo", "audit_security", "audit_links",
  "audit_images", "audit_keyboard", "assert_no_horizontal_scroll", "assert_in_viewport"];
const STRATS = ["", "testid", "role", "label", "placeholder", "text", "alt", "title", "css", "xpath"];
const ORIGIN: Record<string, string> = { heuristic: "rule-based", ai_generated: "AI-written", ai_explored: "AI-explored", manual: "written by hand", imported: "imported", api_spec: "from the API spec" };
const CATS = ["functional", "validation", "negative", "boundary", "navigation", "security", "regression", "authentication", "session", "error_handling", "responsive", "api", "accessibility", "performance", "seo", "content", "links"];

export default function TestDetail() {
  const { testId } = useParams<{ testId: string }>();
  const { project } = useProject();
  const { can } = useMe();
  const t = useApi<any>(`/tests/${testId}`);
  const versions = useApi<any[]>(`/tests/${testId}/versions`);
  const history = useApi<any[]>(`/tests/${testId}/history`);
  const [draft, setDraft] = useState<any>(null);
  const [jsonMode, setJsonMode] = useState(false);
  const [jsonText, setJsonText] = useState("");
  const { busy, run } = useAction();
  const ask = useConfirm();
  useEffect(() => { if (t.data) setDraft(structuredClone(t.data)); }, [t.data]);
  if (!t.data || !draft) return <Spinner />;
  const tc = t.data;
  const editable = can("editor") && !tc.deleted_at;
  const reloadAll = () => { t.reload(); versions.reload(); };
  const setStep = (i: number, patch: any) => setDraft({ ...draft, steps: draft.steps.map((s: any, j: number) => (j === i ? { ...s, ...patch } : s)) });
  const move = (i: number, d: number) => { const s = [...draft.steps]; const [x] = s.splice(i, 1); s.splice(i + d, 0, x); setDraft({ ...draft, steps: s }); };

  const save = () => run("save", async () => {
    let steps = draft.steps;
    if (jsonMode) { try { steps = JSON.parse(jsonText); } catch { throw new Error("Steps JSON is invalid"); } }
    steps = steps.map((s: any) => { const c = { ...s }; if (c.locator && !c.locator.strategy) delete c.locator; if (c.value === "") c.value = c.action === "fill" ? "" : null; return c; });
    await api(`/tests/${testId}`, { method: "PATCH", body: {
      title: draft.title, test_condition: draft.test_condition, category: draft.category, priority: draft.priority, expected_result: draft.expected_result, target_url: draft.target_url,
      risk: draft.risk, preconditions: draft.preconditions, steps, test_data: draft.test_data, requires_auth: draft.requires_auth,
      is_destructive: draft.is_destructive, change_reason: draft._reason || "edited in dashboard" } });
    setJsonMode(false);
    reloadAll();
  }, "Saved as a new version (returned to draft for re-approval)");

  return (
    <div className="space-y-4">
      <div>
        <Link className="text-sm text-brand hover:underline" href={`/projects/${project.id}/tests`}>← Test cases</Link>
        <div className="mt-1 flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold leading-snug">{tc.title}</h2>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
              <span className="mono text-ink-muted">{tc.test_key}{tc.current_version > 1 && ` · version ${tc.current_version}`}</span>
              <StatusBadge status={tc.status} />
              <Badge tone={tc.origin === "ai_generated" || tc.origin === "ai_explored" ? "ai" : "neutral"}>{ORIGIN[tc.origin] || tc.origin.replace("_", " ")}</Badge>
              {tc.approval_mode === "auto" && <Badge>auto-approved</Badge>}
              {tc.is_destructive && <Badge tone="bad">changes or deletes data</Badge>}
              {!tc.is_enabled && <Badge tone="warn">switched off</Badge>}
            </div>
          </div>
          {editable && (
            <div className="flex flex-wrap gap-2">
              {tc.status === "draft" && <Button hint="Let this test case run in the next run" variant="primary" busy={busy === "ap"} onClick={() => run("ap", () => api(`/tests/${testId}/approve`, { method: "POST" }).then(reloadAll), "Approved")}>Approve</Button>}
              <Menu items={[
                tc.status !== "draft" && { label: "Approve again", hint: "Mark it approved after a change", onClick: () => run("ap", () => api(`/tests/${testId}/approve`, { method: "POST" }).then(reloadAll), "Approved") },
                { label: tc.is_enabled ? "Switch off" : "Switch on", hint: tc.is_enabled ? "Keep it, but leave it out of runs" : "Include it in runs again", onClick: () => run("en", () => api(`/tests/${testId}/enable?enabled=${!tc.is_enabled}`, { method: "POST" }).then(reloadAll)) },
                { label: "Reject", hint: "Mark it as not wanted; it stays out of runs", onClick: () => run("rj", () => api(`/tests/${testId}/reject`, { method: "POST" }).then(reloadAll)) },
                { label: "Delete", danger: true, hint: "Remove the test case; its past results are kept", onClick: async () => { if (await ask({ title: "Delete this test case?", body: "Its results in earlier runs are kept.", confirmLabel: "Delete test case" })) run("del", () => api(`/tests/${testId}`, { method: "DELETE" }).then(reloadAll)); } },
              ]} />
            </div>
          )}
        </div>
      </div>

      {(tc.validation_issues.length > 0 || tc.inferred_items.length > 0 || tc.conflicts.length > 0) && (
        <div className="grid gap-3 md:grid-cols-3">
          {tc.validation_issues.length > 0 && <Card title="Validation issues"><ul className="list-disc space-y-1 pl-4 text-sm text-critical">{tc.validation_issues.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></Card>}
          {tc.inferred_items.length > 0 && <Card title="Inferred (not observed)"><ul className="list-disc space-y-1 pl-4 text-sm text-amber-900">{tc.inferred_items.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></Card>}
          {tc.conflicts.length > 0 && <Card title="Requirement conflicts"><ul className="space-y-1 text-sm">{tc.conflicts.map((c: any, i: number) => <li key={i}><b>{c.requirement_ref}</b>: {c.description || `${c.requirement_says} ≠ ${c.observed_behavior}`}</li>)}</ul></Card>}
        </div>
      )}

      <Card title="What this test does">
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[10rem_1fr]">
          <dt className="text-ink-muted">It verifies</dt><dd>{tc.test_condition || "—"}</dd>
          <dt className="text-ink-muted">Expected result</dt><dd>{tc.expected_result || "—"}</dd>
          <dt className="text-ink-muted">Page</dt><dd className="mono break-all text-xs">{tc.target_url || "/"}{tc.requires_auth && <Badge tone="info">needs the login</Badge>}</dd>
          <dt className="text-ink-muted">Kind and priority</dt><dd>{tc.category} · {tc.priority}</dd>
          {tc.risk && <><dt className="text-ink-muted">If it fails</dt><dd>{tc.risk}</dd></>}
        </dl>
        <h3 className="mb-1 mt-4 text-sm font-semibold">Steps</h3>
        <ol className="space-y-1 text-sm">
          {tc.steps.map((st: any, i: number) => {
            const check = /^(assert_|audit_)/.test(st.action);
            return (
              <li key={i} className="flex items-start gap-2">
                <span className="mono w-6 shrink-0 pt-0.5 text-right text-xs text-ink-muted">{i + 1}</span>
                <Badge tone={check ? "good" : "neutral"}>{check ? "check" : "action"}</Badge>
                <span className="min-w-0 break-words">{st.description || [st.action.replace(/_/g, " "), st.locator?.value, st.value].filter(Boolean).join(" · ")}</span>
              </li>
            );
          })}
        </ol>
      </Card>

      <Disclosure title="Edit this test case" hint="title, expected result, steps: saved as a new version">
        <div className="space-y-4">
        <Card title="Definition" actions={editable && <><Field label=""><Input placeholder="Change reason" value={draft._reason || ""} onChange={(e) => setDraft({ ...draft, _reason: e.target.value })} /></Field><Button hint="Save your changes as a new version; earlier versions are kept" variant="primary" busy={busy === "save"} onClick={save}>Save new version</Button></>}>
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="Test case title"><Input disabled={!editable} value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></Field>
            <Field label="Test condition" hint="What this verifies, e.g. “Verify email format validation”. Test cases with the same condition are grouped in reports."><Input disabled={!editable} value={draft.test_condition || ""} onChange={(e) => setDraft({ ...draft, test_condition: e.target.value })} /></Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Category"><Select disabled={!editable} value={draft.category} onChange={(e) => setDraft({ ...draft, category: e.target.value })}>{CATS.map((c) => <option key={c}>{c}</option>)}</Select></Field>
              <Field label="Priority"><Select disabled={!editable} value={draft.priority} onChange={(e) => setDraft({ ...draft, priority: e.target.value })}>{["P0", "P1", "P2", "P3"].map((c) => <option key={c}>{c}</option>)}</Select></Field>
            </div>
            <Field label="Expected result"><Textarea disabled={!editable} rows={3} value={draft.expected_result} onChange={(e) => setDraft({ ...draft, expected_result: e.target.value })} /></Field>
            <Field label="Business risk if this fails"><Textarea disabled={!editable} rows={3} value={draft.risk} onChange={(e) => setDraft({ ...draft, risk: e.target.value })} /></Field>
            <Field label="Preconditions (one per line)"><Textarea disabled={!editable} rows={2} value={(draft.preconditions || []).join("\n")} onChange={(e) => setDraft({ ...draft, preconditions: e.target.value.split("\n").filter(Boolean) })} /></Field>
            <Field label="Target URL"><Input disabled={!editable} value={draft.target_url} onChange={(e) => setDraft({ ...draft, target_url: e.target.value })} /></Field>
            <div className="flex gap-4 text-sm">
              <label className="flex items-center gap-2"><input type="checkbox" disabled={!editable} checked={draft.requires_auth} onChange={(e) => setDraft({ ...draft, requires_auth: e.target.checked })} /> Requires login</label>
              <label className="flex items-center gap-2"><input type="checkbox" disabled={!editable} checked={draft.is_destructive} onChange={(e) => setDraft({ ...draft, is_destructive: e.target.checked })} /> Destructive</label>
            </div>
            <div className="text-xs text-ink-muted">Source: {tc.source?.type} {tc.source?.page_refs?.length ? `· pages ${tc.source.page_refs.join(", ")}` : ""} {tc.source?.requirement_refs?.length ? `· requirements ${tc.source.requirement_refs.join(", ")}` : ""} · confidence {Math.round(tc.confidence * 100)}% {tc.source?.notes && <div>{tc.source.notes}</div>}</div>
          </div>
        </Card>

        <Card title={`Steps (${draft.steps.length})`} actions={<Button size="sm" variant="ghost" onClick={() => { setJsonText(JSON.stringify(draft.steps, null, 2)); setJsonMode(!jsonMode); }}>{jsonMode ? "Visual editor" : "Edit as JSON"}</Button>}>
          {jsonMode ? <Textarea rows={20} className="mono text-xs" value={jsonText} onChange={(e) => setJsonText(e.target.value)} /> : (
            <div className="space-y-2">
              {draft.steps.map((s: any, i: number) => (
                <div key={i} className="rounded-md border border-line p-2">
                  <div className="grid items-start gap-2 md:grid-cols-12">
                    <div className="mono pt-2 text-xs text-ink-muted md:col-span-1">#{i + 1}{s.inferred && <div><Badge tone="warn">inferred</Badge></div>}</div>
                    <div className="md:col-span-2"><Select disabled={!editable} value={s.action} onChange={(e) => setStep(i, { action: e.target.value })}>{ACTIONS.map((a) => <option key={a}>{a}</option>)}</Select></div>
                    <div className="md:col-span-3"><Input disabled={!editable} placeholder="Description" value={s.description || ""} onChange={(e) => setStep(i, { description: e.target.value })} /></div>
                    <div className="md:col-span-2"><Select disabled={!editable} value={s.locator?.strategy || ""} onChange={(e) => setStep(i, { locator: e.target.value ? { ...(s.locator || {}), strategy: e.target.value, value: s.locator?.value || "" } : null })}>{STRATS.map((x) => <option key={x} value={x}>{x || "no locator"}</option>)}</Select></div>
                    <div className="md:col-span-2">{s.locator && <Input disabled={!editable} placeholder={s.locator.strategy === "role" ? "accessible name" : "locator value"} value={s.locator.value || ""} onChange={(e) => setStep(i, { locator: { ...s.locator, value: e.target.value } })} />}
                      {s.locator?.strategy === "role" && <Input disabled={!editable} className="mt-1" placeholder="role (button, link…)" value={s.locator.role || ""} onChange={(e) => setStep(i, { locator: { ...s.locator, role: e.target.value } })} />}</div>
                    <div className="md:col-span-2"><Input disabled={!editable} placeholder="value" value={s.value ?? ""} onChange={(e) => setStep(i, { value: e.target.value })} /></div>
                  </div>
                  {editable && <div className="mt-1 flex gap-1">
                    <Button size="sm" variant="ghost" disabled={i === 0} onClick={() => move(i, -1)}>↑</Button>
                    <Button size="sm" variant="ghost" disabled={i === draft.steps.length - 1} onClick={() => move(i, 1)}>↓</Button>
                    <Button size="sm" variant="ghost" onClick={() => setDraft({ ...draft, steps: draft.steps.filter((_: any, j: number) => j !== i) })}>Remove</Button>
                    {s.fallback_locators?.length > 0 && <span className="pt-1 text-xs text-ink-muted">+{s.fallback_locators.length} fallback locator(s)</span>}
                  </div>}
                </div>
              ))}
              {editable && <Button hint="Add an action or a check to the end of this test case" size="sm" onClick={() => setDraft({ ...draft, steps: [...draft.steps, { action: "assert_visible", description: "", locator: { strategy: "text", value: "" } }] })}>Add step</Button>}
              <p className="text-xs text-ink-muted">Placeholders: {"{{credential.username}}"}, {"{{credential.password}}"}, {"{{unique.email}}"}, {"{{unique.id}}"}, {"{{repeat:a:256}}"}, {"{{test_data.key}}"}.</p>
            </div>
          )}
        </Card>
        </div>
      </Disclosure>

        <Card title="Results in past runs">
          <Table head={["Run", "Version", "Attempt", "Status", "Error type", "When"]} empty="This test has not run yet.">
            {history.data?.map((h) => (
              <tr key={h.result_id} className="border-b border-line last:border-0">
                <td className="px-2 py-1.5"><Link className="text-brand" href={`/projects/${project.id}/runs/${h.run_id}?result=${h.result_id}`}>{h.run_key}</Link></td>
                <td className="px-2 py-1.5">v{h.version}</td><td className="px-2 py-1.5">{h.attempt}{h.is_final ? "" : " (retried)"}</td>
                <td className="px-2 py-1.5"><StatusBadge status={h.status} /></td><td className="px-2 py-1.5">{h.error_type}</td><td className="px-2 py-1.5 text-xs">{fmtDate(h.created_at)}</td>
              </tr>
            ))}
          </Table>
        </Card>
      <Disclosure title="Earlier versions" count={versions.data?.length ?? 0} hint="every change is kept">
          <Table head={["Version", "Reason", "By", "When", ""]}>
            {versions.data?.map((v) => (
              <tr key={v.id} className="border-b border-line last:border-0">
                <td className="px-2 py-1.5">v{v.version}</td><td className="px-2 py-1.5">{v.change_reason}</td>
                <td className="px-2 py-1.5">{v.created_by_ai ? <Badge tone="ai">AI · {v.prompt_version}</Badge> : v.created_by ? "user" : "system"}</td>
                <td className="px-2 py-1.5 text-xs">{fmtDate(v.created_at)}</td>
                <td className="px-2 py-1.5"><details><summary className="cursor-pointer text-xs text-brand">snapshot</summary><Json value={v.snapshot} maxHeight={240} /></details></td>
              </tr>
            ))}
          </Table>
        </Disclosure>
    </div>
  );
}
