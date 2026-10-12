"use client";
import { useRouter } from "next/navigation";
import React, { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { usd, useAiCosts } from "@/lib/costs";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Card, Check, Field, Input, Select, Table, Textarea, useAction, Disclosure, useConfirm, cx } from "@/components/ui";

export default function ProjectSettings() {
  const { project, reload } = useProject();
  const { can } = useMe();
  const router = useRouter();
  const [f, setF] = useState<Record<string, any>>({ name: project.name, description: project.description, retention_days: project.retention_days ?? "", ...project.settings });
  const members = useApi<any[]>(`/projects/${project.id}/members`);
  const orgMembers = useApi<any[]>(`/org/members`);
  const [pm, setPm] = useState({ user_id: "", role: "editor" });
  const { busy, run } = useAction();
  const ask = useConfirm();
  const editable = can("editor");
  const num = (k: string) => (e: any) => setF({ ...f, [k]: e.target.value === "" ? "" : +e.target.value });
  // Safe by default: projects created before safe mode existed are treated as production.
  const [env, setEnv] = useState<string>(project.settings?.environment_type ?? "production");
  const [sm, setSm] = useState<Record<string, any>>({ max_form_submissions: 5, test_email: "", allow_login_attempts: false,
    allow_security_probes: false, allow_data_creation: false, allow_validation_submits: false, allow_purchases: false, ...(project.settings?.safe_mode ?? {}) });
  const AUDITS: [string, string][] = [["accessibility", "Accessibility (WCAG)"], ["performance", "Performance budget"], ["seo", "SEO & metadata"],
    ["security", "Security headers"], ["links", "Broken links"], ["images", "Images"], ["responsive", "Layout on phone/tablet/wide"], ["keyboard", "Keyboard access"]];
  const SIZES = [{ name: "desktop", width: 1366, height: 768 }, { name: "phone", width: 375, height: 812 }, { name: "tablet", width: 768, height: 1024 }];
  const [cov, setCov] = useState<Record<string, any>>({ browsers: ["chromium"], viewports: [SIZES[0]], accessibility_scope: "per_template",
    ...(project.settings?.coverage ?? {}), audits: { ...Object.fromEntries(AUDITS.map(([k]) => [k, true])), ...(project.settings?.coverage?.audits ?? {}) } });
  const [disc, setDisc] = useState<Record<string, any>>({
    samples_per_template: project.settings?.samples_per_template ?? 3, discovery_max_seconds: project.settings?.discovery_max_seconds ?? 900,
    cookie_choice: project.settings?.overlays?.cookie_choice ?? "reject", confirm_age_gate: !!project.settings?.overlays?.confirm_age_gate,
    auto_allow_asset_hosts: project.settings?.auto_allow_asset_hosts !== false,
    auto_allow_site_hosts: project.settings?.auto_allow_site_hosts !== false,
    click_selectors: (project.settings?.overlays?.click_selectors ?? []).join("\n"),
    first_party_hosts: (project.settings?.origin_rules?.first_party_hosts ?? []).join("\n"),
    third_party_hosts: (project.settings?.origin_rules?.third_party_hosts ?? []).join("\n") });
  const lines = (v: string) => v.split("\n").map((x) => x.trim()).filter(Boolean);
  const toggle = (list: any[], item: any, eq = (a: any, b: any) => a === b) => list.some((x) => eq(x, item)) ? list.filter((x) => !eq(x, item)) : [...list, item];
  // What each section looks like now, and what was last saved: Save lights up only when something changed.
  const now = { f: JSON.stringify(f), safe: JSON.stringify([env, sm]), cov: JSON.stringify(cov), disc: JSON.stringify(disc) };
  const saved = useRef(now);
  const dirty = { f: saved.current.f !== now.f, safe: saved.current.safe !== now.safe, cov: saved.current.cov !== now.cov, disc: saved.current.disc !== now.disc };
  const anyDirty = Object.values(dirty).some(Boolean);
  useEffect(() => {
    if (!anyDirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [anyDirty]);
  return (
    <div className="space-y-4">
      <AtAGlance />
      <Card title="General & execution settings" actions={editable && <span className="flex items-center gap-2">{dirty.f && <Badge tone="warn">Unsaved changes</Badge>}<Button variant="primary" disabledReason={!dirty.f ? "nothing in this section has changed" : false} busy={busy === "s"} onClick={() => run("s", async () => {
        const settings: any = {};
        for (const k of ["screenshot_every_step", "trace_on_failure", "video_enabled", "retries", "workers", "step_timeout_ms", "test_timeout_ms", "navigation_timeout_ms", "max_tests_per_generation", "ai_enabled", "ai_budget_usd_per_run", "max_ai_tests_per_run", "report_title", "auto_analyze", "auto_report", "review_before_run", "allow_destructive", "retry_on"]) settings[k] = (f as any)[k] === "" ? null : (f as any)[k];
        if (!can("admin")) delete settings.allow_destructive;
        await api(`/projects/${project.id}`, { method: "PATCH", body: { name: f.name, description: f.description, retention_days: f.retention_days === "" ? null : f.retention_days, settings } });
        saved.current.f = now.f; reload();
      }, "Settings saved")}>Save</Button></span>}>
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Name"><Input disabled={!editable} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <div className="md:col-span-2"><Field label="Description"><Textarea disabled={!editable} rows={2} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field></div>
          <Field label="Report title" hint="Shown on reports for clients. Empty = the project name.">
            <Input disabled={!editable} value={f.report_title ?? ""} placeholder={project.name} onChange={(e) => setF({ ...f, report_title: e.target.value })} /></Field>
          <Field label="Max AI spend per run (USD)" hint="Generation + failure analysis. AI work stops at the limit and the report says what was skipped. 0 = no paid AI calls.">
            <Input type="number" min={0} step={0.05} placeholder="0.25" value={f.ai_budget_usd_per_run ?? ""} onChange={num("ai_budget_usd_per_run")} /></Field>
          <Field label="Max AI-generated tests per run" hint="Hard cap; rule-based tests are not counted.">
            <Input type="number" min={0} max={300} placeholder="30" value={f.max_ai_tests_per_run ?? ""} onChange={num("max_ai_tests_per_run")} /></Field>
          <div className="space-y-2 md:col-span-3">
            <Check label="Use AI (test ideas and failure explanations)" hint="Off: only rule-based tests and analysis; the report says AI was turned off. A $0 spend limit also turns AI off." checked={f.ai_enabled !== false} onChange={(v) => setF({ ...f, ai_enabled: v })} />
            <Check label="Review generated tests before they run" hint="Off (default): generated tests are approved by the platform and shown as auto-approved, so a run needs no manual step. On: they wait as drafts for a person's approval." checked={!!f.review_before_run} onChange={(v) => setF({ ...f, review_before_run: v })} />
          </div>
        </div>
        <Disclosure className="mt-4" title="Advanced: speed, retries and evidence" hint="the defaults suit most sites">
          <div className="grid gap-3 md:grid-cols-3">
          <Field label="Parallel workers"><Input type="number" min={1} max={16} value={f.workers} onChange={num("workers")} /></Field>
          <Field label="Retries for transient failures"><Input type="number" min={0} max={5} value={f.retries} onChange={num("retries")} /></Field>
          <Field label="Retry on error types" hint="Original results are always preserved">
            <Select multiple value={f.retry_on} onChange={(e) => setF({ ...f, retry_on: Array.from(e.target.selectedOptions).map((o) => o.value) })} className="h-24">
              {["Timeout", "Environment", "Locator", "Application", "Assertion", "Unknown"].map((x) => <option key={x}>{x}</option>)}
            </Select>
          </Field>
          <Field label="Per-step timeout (ms)"><Input type="number" value={f.step_timeout_ms} onChange={num("step_timeout_ms")} /></Field>
          <Field label="Per-test (global) timeout (ms)"><Input type="number" value={f.test_timeout_ms} onChange={num("test_timeout_ms")} /></Field>
          <Field label="Navigation timeout (ms)"><Input type="number" value={f.navigation_timeout_ms} onChange={num("navigation_timeout_ms")} /></Field>
          <Field label="AI tests per generation"><Input type="number" value={f.max_tests_per_generation} onChange={num("max_tests_per_generation")} /></Field>
          <Field label="Data retention (days)" hint="Empty = organization default. Older runs, evidence and discovery data are deleted automatically."><Input type="number" value={f.retention_days} onChange={num("retention_days")} /></Field>
            <div className="space-y-2 md:col-span-2">
            <Check label="Screenshot every step" checked={f.screenshot_every_step} onChange={(v) => setF({ ...f, screenshot_every_step: v })} />
            <Check label="Keep trace for failed tests" checked={f.trace_on_failure} onChange={(v) => setF({ ...f, trace_on_failure: v })} />
            <Check label="Record video (storage cost)" checked={f.video_enabled} onChange={(v) => setF({ ...f, video_enabled: v })} />
            <Check label="Analyze failures automatically" checked={f.auto_analyze} onChange={(v) => setF({ ...f, auto_analyze: v })} />
            <Check label="Generate report automatically" checked={f.auto_report} onChange={(v) => setF({ ...f, auto_report: v })} />
            {can("admin") && <RiskCheck risk="tests that delete or change data may run. What they remove cannot be brought back." tone="bad" label="Allow destructive tests in runs" hint="Admins only. Destructive tests remain disabled individually until enabled." checked={f.allow_destructive} onChange={(v) => setF({ ...f, allow_destructive: v })} />}
            </div>
          </div>
        </Disclosure>
      </Card>
      <Card title="Live-site safety" actions={editable && <span className="flex items-center gap-2">{dirty.safe && <Badge tone="warn">Unsaved changes</Badge>}<Button variant="primary" disabledReason={!dirty.safe ? "nothing in this section has changed" : false} busy={busy === "safe"} onClick={() => run("safe", async () => {
        await api(`/projects/${project.id}`, { method: "PATCH", body: { settings: { environment_type: env, safe_mode: sm } } });
        saved.current.safe = now.safe; reload();
      }, "Safety settings saved")}>Save</Button></span>}>
        <p className="mb-3 text-sm text-ink-muted">On a live site, tests that log in, send security probes or create data (subscriptions,
          messages, accounts) are skipped unless you opt in, and form submissions per run are capped. Loosening these needs an admin.</p>
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="What kind of site is this?" hint="Live site keeps safe mode on."><Select disabled={!editable} value={env} onChange={(e) => setEnv(e.target.value)}>
            {[["production", "Live site (production)"], ["staging", "Practice copy (staging)"], ["development", "Practice copy (development)"]].map(([v, label]) => <option key={v} value={v}>{label}</option>)}</Select></Field>
          <Field label="Form submissions per run" hint="Live site only"><Input type="number" min={0} max={200} value={sm.max_form_submissions}
            onChange={(e) => setSm({ ...sm, max_form_submissions: e.target.value === "" ? 0 : +e.target.value })} /></Field>
          <Field label="Test email address" hint="Used for every email a test enters, e.g. qa@yourstore.com (made unique with +tags)"><Input value={sm.test_email}
            onChange={(e) => setSm({ ...sm, test_email: e.target.value })} /></Field>
          <div className="space-y-2 md:col-span-3">
            <RiskCheck risk="tests type passwords into the live login form, including wrong ones. Repeated wrong passwords can lock the account." tone="warn" label="Allow login attempts on the live site" checked={sm.allow_login_attempts} onChange={(v) => setSm({ ...sm, allow_login_attempts: v })} />
            <RiskCheck risk="tests send harmless script-injection strings to the live site. They can end up stored and visible in its data." tone="warn" label="Allow security probes (e.g. script injection) on the live site" checked={sm.allow_security_probes} onChange={(v) => setSm({ ...sm, allow_security_probes: v })} />
            <RiskCheck risk="real sign-ups, messages and subscriptions are created on the live site and stay there." tone="bad" label="Allow tests that create data on the live site" checked={sm.allow_data_creation} onChange={(v) => setSm({ ...sm, allow_data_creation: v })} />
            <RiskCheck risk="forms with wrong or empty data are really sent to the live site. A site that does not validate them stores junk." tone="warn" label="Let forms with invalid or empty data be sent to the live site" hint="Off: such forms are still tested, but any data they try to send is stopped in the browser, so only the browser's own validation is checked." checked={sm.allow_validation_submits} onChange={(v) => setSm({ ...sm, allow_validation_submits: v })} />
            <RiskCheck risk="orders are placed and payments attempted. Use test payment details only; never switch this on for a real shop." tone="bad" label="Allow completing purchases or payments (never on a live site)" hint="Only for a practice copy with test payment details. Ignored on a live site." checked={sm.allow_purchases} onChange={(v) => setSm({ ...sm, allow_purchases: v })} />
          </div>
        </div>
      </Card>
      <Card title="Coverage" actions={editable && <span className="flex items-center gap-2">{dirty.cov && <Badge tone="warn">Unsaved changes</Badge>}<Button variant="primary" disabledReason={!dirty.cov ? "nothing in this section has changed" : false} busy={busy === "cov"} onClick={() => run("cov", async () => {
        await api(`/projects/${project.id}`, { method: "PATCH", body: { settings: { coverage: cov } } });
        saved.current.cov = now.cov; reload();
      }, "Coverage saved")}>Save</Button></span>}>
        <p className="mb-3 text-sm text-ink-muted">Every test runs once per selected browser and screen size (a form is only submitted once per run).
          Whatever is not selected is listed under “Not tested” in the report.</p>
        <div className="grid gap-3 md:grid-cols-3">
          <div className="space-y-1"><div className="text-sm font-medium">Browsers</div>
            {[["chromium", "Chromium (Chrome, Edge)"], ["firefox", "Firefox"], ["webkit", "WebKit (Safari engine)"]].map(([k, l]) =>
              <Check key={k} label={l} checked={cov.browsers.includes(k)} onChange={() => setCov({ ...cov, browsers: toggle(cov.browsers, k).length ? toggle(cov.browsers, k) : cov.browsers })} />)}</div>
          <div className="space-y-1"><div className="text-sm font-medium">Screen sizes for whole runs</div>
            {SIZES.map((v) => <Check key={v.name} label={`${v.name} ${v.width}×${v.height}`} checked={cov.viewports.some((x: any) => x.width === v.width)}
              onChange={() => { const next = toggle(cov.viewports, v, (a, b) => a.width === b.width); setCov({ ...cov, viewports: next.length ? next : cov.viewports }); }} />)}</div>
          <div className="space-y-1"><div className="text-sm font-medium">Audits</div>
            {AUDITS.map(([k, l]) => <Check key={k} label={l} checked={cov.audits[k] !== false} onChange={(v) => setCov({ ...cov, audits: { ...cov.audits, [k]: v } })} />)}
            <Field label="Accessibility scan"><Select value={cov.accessibility_scope} onChange={(e) => setCov({ ...cov, accessibility_scope: e.target.value })}>
              <option value="per_template">One page per page template</option><option value="key_pages">Key pages only</option></Select></Field></div>
        </div>
      </Card>
      <Card title="Discovery & popups" actions={editable && <span className="flex items-center gap-2">{dirty.disc && <Badge tone="warn">Unsaved changes</Badge>}<Button variant="primary" disabledReason={!dirty.disc ? "nothing in this section has changed" : false} busy={busy === "disc"} onClick={() => run("disc", async () => {
        await api(`/projects/${project.id}`, { method: "PATCH", body: { settings: {
          samples_per_template: disc.samples_per_template, discovery_max_seconds: disc.discovery_max_seconds,
          auto_allow_asset_hosts: disc.auto_allow_asset_hosts, auto_allow_site_hosts: disc.auto_allow_site_hosts,
          overlays: { dismiss: true, cookie_choice: disc.cookie_choice, confirm_age_gate: disc.confirm_age_gate, click_selectors: lines(disc.click_selectors) },
          origin_rules: { ...(project.settings?.origin_rules ?? {}), first_party_hosts: lines(disc.first_party_hosts), third_party_hosts: lines(disc.third_party_hosts) } } } });
        saved.current.disc = now.disc; reload();
      }, "Discovery settings saved")}>Save</Button></span>}>
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Pages sampled per page template" hint="A site with 5,000 product pages is tested on a few of them; the report says how many were found."><Input type="number" min={1} max={50} value={disc.samples_per_template} onChange={(e) => setDisc({ ...disc, samples_per_template: +e.target.value || 1 })} /></Field>
          <Field label="Discovery time limit (seconds)"><Input type="number" min={60} max={7200} value={disc.discovery_max_seconds} onChange={(e) => setDisc({ ...disc, discovery_max_seconds: +e.target.value || 900 })} /></Field>
          <Field label="Cookie banners"><Select value={disc.cookie_choice} onChange={(e) => setDisc({ ...disc, cookie_choice: e.target.value })}>
            <option value="reject">Reject cookies (default)</option><option value="accept">Accept cookies</option></Select></Field>
          <div className="md:col-span-3"><Check label="Load fonts, styles, scripts and images from other hosts automatically" hint="Like a visitor's browser: download only (GET), never tracking hosts. Page visits and data sent to other hosts stay blocked." checked={disc.auto_allow_asset_hosts} onChange={(v) => setDisc({ ...disc, auto_allow_asset_hosts: v })} /></div>
          <div className="md:col-span-3"><Check label="Let pages reach the site's own sister hosts (e.g. api.example.com for shop.example.com)" hint="Only the pages' own data requests, never page visits. Off: list each such host under allowed domains." checked={disc.auto_allow_site_hosts} onChange={(v) => setDisc({ ...disc, auto_allow_site_hosts: v })} /></div>
          <div className="md:col-span-3"><Check label="Confirm age gates (only for sites whose content is for adults, e.g. alcohol)" checked={disc.confirm_age_gate} onChange={(v) => setDisc({ ...disc, confirm_age_gate: v })} /></div>
        </div>
        <Disclosure className="mt-4" title="Advanced: unusual popups and extra hosts" hint="only if discovery reports a problem">
          <div className="grid gap-3 md:grid-cols-3">
            <Field label="Extra popup buttons to click (CSS selector, one per line)" hint="For a popup the platform does not recognise, e.g. #close-promo"><Textarea rows={3} value={disc.click_selectors} onChange={(e) => setDisc({ ...disc, click_selectors: e.target.value })} /></Field>
            <Field label="Also the site's own hosts (one per line)" hint="e.g. a CDN that serves your files: assets.example-cdn.com. Their errors count as the site's."><Textarea rows={3} value={disc.first_party_hosts} onChange={(e) => setDisc({ ...disc, first_party_hosts: e.target.value })} /></Field>
            <Field label="Always third-party hosts (one per line)" hint="Errors from these never fail a test (recorded as noise)."><Textarea rows={3} value={disc.third_party_hosts} onChange={(e) => setDisc({ ...disc, third_party_hosts: e.target.value })} /></Field>
          </div>
        </Disclosure>
      </Card>
      <Card title="Project access (overrides organization role for this project)">
        <Table head={["User", "Role", ""]} empty="Everyone uses their organization role.">
          {members.data?.map((m) => (
            <tr key={m.user_id} className="border-b border-line last:border-0"><td className="px-2 py-1.5">{m.email}</td><td className="px-2 py-1.5">{m.role}</td>
              <td className="px-2 py-1.5 text-right">{can("admin") && <Button size="sm" variant="ghost" onClick={async () => (await ask({ title: `Remove ${m.email || "this member"} from the project?`, body: "They fall back to their organization role.", confirmLabel: "Remove from project" })) && run("rm" + m.user_id, () => api(`/projects/${project.id}/members/${m.user_id}`, { method: "DELETE" }).then(members.reload))}>Remove</Button>}</td></tr>
          ))}
        </Table>
        {can("admin") && (
          <div className="mt-3 flex flex-wrap items-end gap-2">
            <Field label="Member"><Select value={pm.user_id} onChange={(e) => setPm({ ...pm, user_id: e.target.value })}><option value="">Choose…</option>{orgMembers.data?.map((m) => <option key={m.user_id} value={m.user_id}>{m.email} ({m.role})</option>)}</Select></Field>
            <Field label="Project role"><Select value={pm.role} onChange={(e) => setPm({ ...pm, role: e.target.value })}>{["viewer", "editor", "admin"].map((r) => <option key={r}>{r}</option>)}</Select></Field>
            <Button hint="Give this person a different role in this project only" disabled={!pm.user_id} busy={busy === "pm"} onClick={() => run("pm", () => api(`/projects/${project.id}/members`, { body: pm }).then(members.reload), "Access updated")}>Set access</Button>
          </div>
        )}
      </Card>
      {can("admin") && (
        <Card title="Archive">
          <p className="mb-3 text-sm text-ink-muted">Archiving hides the project and frees a project slot on your plan. Runs, reports and tests are kept;
            restore it any time from Projects → “Show archived”.</p>
          <Button hint="Hide the project and free a place in your plan. Nothing is deleted" busy={busy === "arch"} onClick={async () => (await ask({ title: "Archive this project?", body: "It disappears from the list and frees a place in your plan. Nothing is deleted; restore it from Projects, Show archived.", confirmLabel: "Archive project", danger: false })) && run("arch", async () => { await api(`/projects/${project.id}`, { method: "PATCH", body: { archived: true } }); router.replace("/projects"); }, "Project archived")}>Archive project</Button>
        </Card>
      )}
      {can("admin") && (
        <Card title="Danger zone">
          <p className="mb-3 text-sm text-ink-muted">Permanently deletes the project with all test cases, runs, results, evidence, reports and stored credentials. This cannot be undone.</p>
          <Button variant="danger" busy={busy === "del"} onClick={() => {
            if (prompt(`Type the project name "${project.name}" to delete it permanently`) !== project.name) return;
            run("del", async () => { await api(`/projects/${project.id}`, { method: "DELETE" }); router.replace("/projects"); }, "Project deleted");
          }}>Delete project</Button>
        </Card>
      )}
    </div>
  );
}


/** A safety switch that shows what it risks as soon as it is on. */
function RiskCheck({ label, hint, risk, tone, checked, onChange }: { label: string; hint?: string; risk: string; tone: "warn" | "bad"; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className={cx("rounded-md", checked && (tone === "bad" ? "border border-red-300 bg-red-50 p-2" : "border border-amber-300 bg-amber-50 p-2"))}>
      <Check label={label} hint={hint} checked={!!checked} onChange={onChange} />
      {checked && <p className={cx("ml-6 mt-1 text-xs", tone === "bad" ? "text-red-900" : "text-amber-900")}><b>Risk:</b> {risk}</p>}
    </div>
  );
}

const RISKY: [string, string][] = [["allow_login_attempts", "login attempts"], ["allow_security_probes", "security probes"], ["allow_data_creation", "creating data"],
  ["allow_validation_submits", "sending invalid forms"], ["allow_purchases", "purchases"]];

/** The settings that matter most, as they are saved now (not as they are being edited below). */
function AtAGlance() {
  const { project } = useProject();
  const st = project.settings || {};
  const envs = useApi<any[]>(`/projects/${project.id}/environments`);
  const creds = useApi<any[]>(`/projects/${project.id}/credentials`);
  const costs = useAiCosts();
  const live = (st.environment_type ?? "production") === "production";
  const sm = st.safe_mode || {};
  // Purchases are never made on a live site, whatever the switch says.
  const loosened = RISKY.filter(([k]) => sm[k] && !(live && k === "allow_purchases")).map(([, name]) => name).concat(st.allow_destructive ? ["destructive tests"] : []);
  const budget = st.ai_enabled === false ? 0 : Number(st.ai_budget_usd_per_run ?? 0.25);
  const c = costs.project(project.id, (project as any).created_at);
  const cov = st.coverage || {};
  const browsers: string[] = cov.browsers?.length ? cov.browsers : st.browsers || ["chromium"];
  const sizes: any[] = cov.viewports?.length ? cov.viewports : st.viewports || [];
  const BROWSER: Record<string, string> = { chromium: "Chrome / Edge", firefox: "Firefox", webkit: "Safari" };
  const hasLogin = !!envs.data?.some((e) => e.credential_id);
  const loginName = creds.data?.find((x) => envs.data?.some((e) => e.credential_id === x.id))?.name;
  const Item = ({ label, children }: { label: string; children: React.ReactNode }) => (
    <div className="min-w-0"><dt className="text-[13px] text-ink-muted">{label}</dt><dd className="mt-0.5 text-sm">{children}</dd></div>);
  return (
    <Card title="At a glance">
      <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
        <Item label="Site type and safety">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={live ? "info" : "warn"}>{live ? "Live site" : st.environment_type === "staging" ? "Practice copy (staging)" : "Practice copy (development)"}</Badge>
            {live && loosened.length === 0 && <Badge tone="good">✓ Safe mode on</Badge>}
            {live && loosened.length > 0 && <Badge tone="warn">! Safe mode on, {loosened.length} exception{loosened.length === 1 ? "" : "s"}</Badge>}
            {!live && <Badge tone="bad">✕ Safe mode off</Badge>}
          </div>
          <p className="mt-1 text-xs text-ink-muted">{live && loosened.length === 0 ? "Nothing is bought, sent or created on the site."
            : live ? `Allowed on the live site: ${loosened.join(", ")}.` : "Tests may send forms and create data, because this is not marked as a live site."}</p>
        </Item>
        <Item label="AI budget">
          <span className="text-base font-semibold tabular-nums">{budget > 0 ? `${usd(budget)} max per run` : "AI is switched off"}</span>
          <p className="mt-1 text-xs text-ink-muted">{budget > 0 ? "AI work stops when a run reaches this amount." : "Only rule-based tests and analysis are used."}</p>
        </Item>
        <Item label="AI cost so far">
          {!costs.ready ? <span className="text-ink-muted">…</span> : <>
            <span className="text-base font-semibold tabular-nums">{c.complete ? usd(c.total) : `at least ${usd(c.total)}`}</span> <span className="text-xs text-ink-muted">in {c.calls} AI call{c.calls === 1 ? "" : "s"}</span>
            <p className="mt-1 text-xs text-ink-muted">Last run: {c.lastRun == null ? "no AI used in a run yet" : `${usd(c.lastRun)} (explaining its failures)`}.
              {!c.complete && " Older calls are no longer listed, so the total is a minimum."}</p></>}
        </Item>
        <Item label="Login for signed-in pages">
          {hasLogin ? <Badge tone="good">✓ Recorded{loginName ? `: ${loginName}` : ""}</Badge> : <Badge>None recorded</Badge>}
          <p className="mt-1 text-xs text-ink-muted">{hasLogin ? "Signed-in pages are tested when the login works." : "Only public pages are tested. Record one under Setup & scope."}</p>
        </Item>
        <Item label="Browsers and screen sizes">
          {browsers.map((b) => BROWSER[b] || b).join(", ")}
          <p className="mt-1 text-xs text-ink-muted">{sizes.length ? sizes.map((v) => `${v.name} ${v.width}×${v.height}`).join(", ") : "desktop 1366×768"}</p>
        </Item>
        <Item label="Email used in forms">
          {sm.test_email ? <span className="mono break-all">{sm.test_email}</span> : <span className="text-ink-muted">Not set</span>}
          <p className="mt-1 text-xs text-ink-muted">{sm.test_email ? "Typed wherever a test needs an email address." : "Tests that need an email address are skipped on a live site."}</p>
        </Item>
      </dl>
    </Card>
  );
}
