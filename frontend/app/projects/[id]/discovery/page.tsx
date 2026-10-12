"use client";
import { useEffect, useState } from "react";
import { api, blobUrl } from "@/lib/api";
import { ACTIVE_JOB, fmtDate, fmtMs, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Callout, Card, Check, Empty, Help, Json, Modal, Progress, Select, Spinner, Stat, StatusBadge, Table, useAction, Disclosure, useConfirm } from "@/components/ui";

export default function Discovery() {
  const { project } = useProject();
  const { can } = useMe();
  const list = useApi<any[]>(`/projects/${project.id}/discovery`, { interval: 3000, pollWhile: (d) => d.some((x) => ["queued", "running"].includes(x.status)) });
  const [sel, setSel] = useState<string | null>(null);
  const [autoGen, setAutoGen] = useState(true);
  const { busy, run } = useAction();
  const ask = useConfirm();
  const current = list.data?.find((d) => d.id === sel) || list.data?.[0];
  const running = !!list.data?.some((d) => ["queued", "running"].includes(d.status));
  const live = (project.settings?.environment_type ?? "production") === "production";
  const busyReason = running ? "a discovery is already running; wait for it or cancel it below" : false;
  return (
    <div className="space-y-4">
      <Card title="Application discovery" actions={can("editor") && (
        <div className="flex flex-wrap items-center justify-end gap-3">
          <Check label="Also write tests" checked={autoGen} onChange={setAutoGen} />
          <Button variant="primary" busy={busy === "all"} disabledReason={busyReason} onClick={async () => (await ask({ title: "Test this site now?", danger: false, confirmLabel: "Run everything",
            body: <>The platform maps the site, writes the tests, runs them and builds the report, with no further step. This usually takes 15 to 40 minutes.
              {live ? " The site is treated as live: nothing is bought, sent or created on it." : " This project is not marked as a live site, so tests may send forms and create data."}</> })) && run("all", async () => { await api(`/projects/${project.id}/discovery`, { body: { auto_generate: true, auto_run: true } }); setSel(null); list.reload(); }, "Started: discovery, then tests, then a run and its report")} hint="No manual step: map the site, generate and auto-approve the tests, run them and produce the report (unless this project holds tests for review)">Run everything</Button>
          <Button busy={busy === "start"} disabledReason={busyReason} onClick={() => run("start", async () => { await api(`/projects/${project.id}/discovery`, { body: { auto_generate: autoGen } }); setSel(null); list.reload(); }, "Discovery started")} hint="Open the site in an isolated browser, map pages, elements and forms, and safely click buttons to learn its behaviour">Map the site only</Button>
        </div>
      )}>
        <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
          <dt className="font-medium">Run everything</dt><dd className="text-ink-muted">Maps the site, writes the tests, runs them and builds the report. One click, nothing else to do.</dd>
          <dt className="font-medium">Map the site only</dt><dd className="text-ink-muted">Opens the site in an isolated browser and records its pages, forms and buttons, then stops (and writes tests if the box is ticked). Nothing is bought, sent or deleted.</dd>
        </dl>
        {list.data && list.data.length > 1 && (
          <div className="mt-3 max-w-md"><Select value={current?.id} onChange={(e) => setSel(e.target.value)}>
            {list.data.map((d) => <option key={d.id} value={d.id}>{fmtDate(d.created_at)} — {d.status} ({d.pages_found} pages)</option>)}
          </Select></div>
        )}
      </Card>
      {!list.data ? <Spinner /> : !current ? <Empty title="No discovery yet">Confirm authorization on the Setup tab, then start discovery.</Empty> : <DiscoveryDetail dr={current} />}
    </div>
  );
}

function DiscoveryDetail({ dr }: { dr: any }) {
  const active = ["queued", "running"].includes(dr.status);
  const job = useApi<any>(dr.job_id ? `/jobs/${dr.job_id}` : null, { interval: 2000, pollWhile: (j) => ACTIVE_JOB.includes(j.status) });
  const pages = useApi<any[]>(active ? null : `/discovery/${dr.id}/pages`);
  const map = useApi<any>(active ? null : `/discovery/${dr.id}/app-map`);
  const [page, setPage] = useState<any>(null);
  const [raw, setRaw] = useState(false);
  const { run } = useAction();
  const ask = useConfirm();
  return (
    <div className="space-y-4">
      <Card title={<span className="flex items-center gap-2">Discovery run <StatusBadge status={dr.status} /></span>} actions={active && <Button size="sm" variant="danger" onClick={async () => (await ask({ title: "Stop this discovery?", body: "Pages mapped so far are kept, but tests cannot be generated from a stopped discovery: you would have to start it again.", confirmLabel: "Stop discovery" })) && run("c", () => api(`/discovery/${dr.id}/cancel`, { method: "POST" }))} hint="Stop mapping; pages found so far are kept">Cancel</Button>}>
        {active && job.data && <Progress value={job.data.progress} label={job.data.progress_message || job.data.status} />}
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-5">
          <Stat label="Pages" value={dr.pages_found} /><Stat label="Elements" value={dr.elements_found} /><Stat label="Forms" value={dr.forms_found} />
          <Stat label="Journeys" value={dr.journeys_found} /><Stat label="Blocked requests" value={dr.blocked_requests} sub="outside allowlist" />
        </div>
        {map.data?.authentication && <p className="mt-3 text-sm">Signed in for this mapping: <Badge tone={map.data.authentication.status === "failed" ? "bad" : map.data.authentication.status === "ok" || map.data.authentication.status === "authenticated" ? "good" : "neutral"}>{map.data.authentication.status === "failed" ? "✕ sign-in failed" : map.data.authentication.type === "none" || map.data.authentication.status === "not_required" ? "no, public pages only" : "✓ yes"}</Badge>{map.data.stats && <span className="ml-2 text-ink-muted">Took {fmtMs(map.data.stats.duration_ms)}</span>}</p>}
        {dr.errors?.length > 0 && <Disclosure className="mt-3" title="Things to know about this mapping" count={dr.errors.length} tone="warn">
          <ul className="list-disc space-y-1 pl-4 text-sm">{dr.errors.map((e: any, k: number) => <li key={k}>{typeof e === "string" ? e : (e.error || e.message || "A step did not finish")}{e?.stage && <span className="text-xs text-ink-muted"> (while {String(e.stage).replace(/_/g, " ")})</span>}</li>)}</ul>
        </Disclosure>}
      </Card>
      {map.data?.blocked_hosts?.length > 0 && <BlockedHosts dr={dr} hosts={map.data.blocked_hosts} />}
      {map.data && (
        <div className="grid gap-4 lg:grid-cols-3">
          <Card title="User journeys found" className="min-w-0 lg:order-2 lg:col-span-1">
            <ul className="space-y-2 text-sm">
              {map.data.journeys.map((j: any) => (
                <li key={j.journey_key}><span className="font-medium">{j.name}</span> <Badge tone={j.source === "ai" ? "ai" : "neutral"}>{j.source === "ai" ? "AI-inferred" : "observed"}</Badge>{j.inferred && <Badge tone="warn">inferred</Badge>}
                  <div className="text-xs text-ink-muted">{j.page_refs.join(" → ")} · confidence {Math.round(j.confidence * 100)}%</div></li>
              ))}
            </ul>
            {map.data.ai_insights?.application_summary && <div className="mt-3 rounded border border-violet-200 bg-violet-50 p-2 text-sm"><Badge tone="ai">AI summary</Badge> {map.data.ai_insights.application_summary}</div>}
            {map.data.api_endpoints?.length > 0 && <Disclosure className="mt-4" title="Requests the site made" count={map.data.api_endpoints.length} hint="technical detail"><ul className="mono space-y-0.5 break-all text-xs">{map.data.api_endpoints.map((e: any) => <li key={e.method + e.path}>{e.method} {e.path} → {e.statuses.join(",")}</li>)}</ul></Disclosure>}
          </Card>
          <Card title={`Pages mapped (${pages.data?.length ?? 0})`} className="min-w-0 lg:order-1 lg:col-span-2" actions={<Button hint="The complete map of the site as data, for developers" size="sm" variant="ghost" onClick={() => setRaw(true)}>Technical data</Button>}>
            <Table head={["Page", "Route", "Title", "Kinds", "Auth", "Forms", "Errors", ""]}>
              {pages.data?.map((p) => (
                <tr key={p.id} className="border-b border-line last:border-0">
                  <td className="px-2 py-1.5 mono text-xs">{p.page_key}</td>
                  <td className="mono px-2 py-1.5 text-xs">{p.route}</td>
                  <td className="px-2 py-1.5">{p.title}</td>
                  <td className="px-2 py-1.5">{p.page_kinds.map((k: string) => <Badge key={k}>{k}</Badge>)}</td>
                  <td className="px-2 py-1.5">{p.requires_auth ? <Badge tone="info">login</Badge> : ""}</td>
                  <td className="px-2 py-1.5">{p.forms}</td>
                  <td className="px-2 py-1.5">{p.console_errors + p.network_errors > 0 ? <Badge tone="bad">✕ {p.console_errors + p.network_errors}</Badge> : ""}</td>
                  <td className="px-2 py-1.5 text-right"><Button hint="See this page’s screenshot, forms and what its buttons do" size="sm" variant="ghost" onClick={() => setPage({ ...p, detail: map.data.pages.find((x: any) => x.page_key === p.page_key) })}>Inspect</Button></td>
                </tr>
              ))}
            </Table>
          </Card>
        </div>
      )}
      <Modal open={raw} onClose={() => setRaw(false)} title="Application Map JSON" wide><Json value={map.data} maxHeight={600} /></Modal>
      {page && <PageModal page={page} onClose={() => setPage(null)} />}
    </div>
  );
}

function BlockedHosts({ dr, hosts }: { dr: any; hosts: any[] }) {
  const { project } = useProject();
  const { can } = useMe();
  const targets = useApi<any[]>(`/projects/${project.id}/targets`);
  const { busy, run } = useAction();
  const target = targets.data?.find((t) => t.id === dr.target_id);
  const allowed: string[] = target?.allowed_domains || [];
  const needed = hosts.filter((h) => h.recommendation === "allow" && !allowed.includes(h.host));
  const table = (
      <Table head={["Domain", "Requests", "Types", "Recommendation", ""]}>
        {hosts.slice(0, 15).map((h) => (
          <tr key={h.host} className="border-b border-line last:border-0">
            <td className="mono px-2 py-1.5 text-xs">{h.host}</td><td className="px-2 py-1.5">{h.count}</td>
            <td className="px-2 py-1.5 text-xs">{h.resource_types.join(", ")}</td>
            <td className="px-2 py-1.5 text-xs">{h.recommendation === "allow" ? <Badge tone="warn">! allow — site needs it</Badge> : <Badge tone="good">✓ keep blocked</Badge>}<div className="text-ink-muted">{h.reason}</div></td>
            <td className="px-2 py-1.5 text-right">{allowed.includes(h.host) ? <Badge tone="good">allowed</Badge> : can("editor") && target && (
              <Button size="sm" variant={h.recommendation === "allow" ? "primary" : "ghost"} busy={busy === h.host}
                hint="Add this domain to the target's allowlist (authorization must then be confirmed again)"
                onClick={() => run(h.host, async () => { await api(`/targets/${target.id}`, { method: "PATCH", body: { allowed_domains: [...allowed, h.host] } }); targets.reload(); },
                  `${h.host} allowed — confirm authorization again on Setup & scope`)}>Allow</Button>)}</td>
          </tr>
        ))}
      </Table>
  );
  if (!needed.length) {
    return <Disclosure title="Other hosts the site contacts, kept blocked" count={hosts.length} tone="good" hint="trackers and analytics: nothing to do">{table}</Disclosure>;
  }
  return (
    <Card title={<span>Third-party domains blocked by your scope <Help text="For safety, the test browser only contacts your allowed domains. If the site loads its own scripts or styles from a CDN (e.g. cdn.shopify.com), blocking it breaks the site during tests. Analytics and tracking are safe to keep blocked." /></span>}>
      {needed.length > 0 && <div className="mb-3"><Callout tone="warn" title={`The site needs ${needed.length} blocked domain(s) to work properly`}>
        Without them the site&apos;s own scripts or styles do not load, which causes false failures. Allow them, confirm authorization again on Setup, then re-run discovery and tests.</Callout></div>}
      {table}
    </Card>
  );
}

function PageModal({ page, onClose }: { page: any; onClose: () => void }) {
  const [img, setImg] = useState<string | null>(null);
  useEffect(() => {
    if (page.screenshot_evidence_id) blobUrl(`/evidence/${page.screenshot_evidence_id}/download`).then(setImg).catch(() => {});
  }, [page.screenshot_evidence_id]);
  const d = page.detail || {};
  return (
    <Modal open onClose={onClose} title={`${page.page_key} · ${page.route}`} wide>
      <div className="grid gap-4 md:grid-cols-2">
        <div>{img ? <img src={img} alt={`Screenshot of ${page.route}`} className="rounded border border-line" /> : <div className="text-sm text-ink-muted">No screenshot</div>}</div>
        <div className="space-y-2 text-sm">
          <div><b>Title:</b> {page.title}</div>
          <div><b>Status:</b> {page.status_code}</div>
          {d.forms?.map((f: any) => (
            <div key={f.form_key} className="rounded border border-line p-2">
              <div className="font-medium">{f.form_key} {f.is_destructive && <Badge tone="bad">destructive</Badge>} <span className="text-xs text-ink-muted">submit: “{f.submit_text}”</span></div>
              {f.validation_observed?.map((v: any) => <div key={v.name} className="text-xs">{v.name}: {v.probes.map((p: any) => `${p.input} → ${p.message || (p.valid ? "valid" : "invalid")}`).join("; ")}</div>)}
            </div>
          ))}
          {d.states?.length > 0 && <div><b>Interactive behaviour discovered</b> <span className="text-xs text-ink-muted">(found by safely clicking controls)</span><ul className="text-xs">{d.states.map((st: any) => (
            <li key={st.state_key}>{st.effect === "reveal" ? "Opens" : st.effect === "update" ? "Updates" : st.effect === "filter" ? "Filters" : st.effect === "scroll" ? "Scrolls to" : "Navigates"}: <b>{st.trigger_name}</b>
              {st.revealed_names?.length ? ` → ${st.revealed_names.slice(0, 4).join(", ")}` : ""}{st.changes?.[0] ? ` → '${st.changes[0].before}' becomes '${st.changes[0].after}'` : ""}
              {st.scrolled_to ? ` #${st.scrolled_to}` : ""}{st.count_changes && Object.keys(st.count_changes).length ? ` → ${Object.values(st.count_changes as any).map((c: any) => `${c.before}→${c.after} items`)[0]}` : ""}</li>))}</ul></div>}
          {d.console_errors?.length > 0 && <div><b>Console errors</b><ul className="mono text-xs text-critical">{d.console_errors.map((c: any, i: number) => <li key={i}>{c.text}</li>)}</ul></div>}
          {d.network_errors?.length > 0 && <div><b>Failed requests</b><ul className="mono text-xs text-critical">{d.network_errors.map((c: any, i: number) => <li key={i}>{c.method} {c.url} → {c.status ?? c.error}</li>)}</ul></div>}
        </div>
      </div>
      <h3 className="mb-1 mt-4 text-sm font-semibold">Elements & locators</h3>
      <Table head={["Key", "Type", "Name", "Best locator", "Validation", ""]}>
        {d.elements?.map((e: any) => (
          <tr key={e.element_key} className="border-b border-line last:border-0 text-xs">
            <td className="mono px-2 py-1">{e.element_key}</td><td className="px-2 py-1">{e.element_type}</td>
            <td className="px-2 py-1">{e.label || e.accessible_name}</td>
            <td className="mono px-2 py-1">{e.locators[0] ? `${e.locators[0].strategy}=${e.locators[0].role ? e.locators[0].role + ":" : ""}${e.locators[0].value}` : ""}</td>
            <td className="mono px-2 py-1">{Object.entries(e.validation || {}).map(([k, v]) => `${k}=${v}`).join(" ")}</td>
            <td className="px-2 py-1">{e.is_destructive && <Badge tone="bad">destructive</Badge>}</td>
          </tr>
        ))}
      </Table>
    </Modal>
  );
}
