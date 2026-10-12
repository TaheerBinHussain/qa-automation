"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { ACTIVITY_FILTERS, describeActivity } from "@/lib/activity";
import { usd, useAiCosts } from "@/lib/costs";
import { useMe } from "@/components/AuthProvider";
import { Badge, Button, Card, Field, Folded, Input, Json, Modal, Progress, Select, Spinner, Stat, Table, useAction, cx, useConfirm } from "@/components/ui";

export default function OrgSettings() {
  const { me, can, reload: reloadMe } = useMe();
  if (!me) return <Spinner />;
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">{me.org.name}</h1>
      <Usage />
      <OrgGeneral onSaved={reloadMe} />
      <MyPassword />
      <Members />
      {can("admin") && <Folded title="API keys" about="For scripts and CI that use the platform without a password." showLabel="Show API keys" hideLabel="Hide API keys"><ApiKeys /></Folded>}
      {can("admin") && <Folded title="Webhooks" about="Notify another system when runs and reports finish." showLabel="Show webhooks" hideLabel="Hide webhooks"><Webhooks /></Folded>}
      {can("admin") && <Folded title="Activity log" about="Who did what, and when: sign-ins, members, settings, runs." showLabel="Show activity log" hideLabel="Hide activity log"><Audit /></Folded>}
    </div>
  );
}

function MyPassword() {
  const empty = { current_password: "", new_password: "", again: "" };
  const [f, setF] = useState(empty);
  const { busy, run } = useAction();
  const mismatch = f.again !== "" && f.again !== f.new_password;
  return (
    <Card title="My password">
      <p className="mb-3 text-sm text-ink-muted">Changes the password of your own account. Your other signed-in sessions are signed out. If an administrator gave you a one-time password, replace it here.</p>
      <form className="grid gap-3 sm:grid-cols-3" onSubmit={(e) => { e.preventDefault(); run("pw", async () => { await api("/auth/password", { body: { current_password: f.current_password, new_password: f.new_password } }); setF(empty); }, "Password changed"); }}>
        <Field label="Current password"><Input type="password" autoComplete="current-password" required value={f.current_password} onChange={(e) => setF({ ...f, current_password: e.target.value })} /></Field>
        <Field label="New password" hint="At least 10 characters, mixing 3 of: lowercase, uppercase, digits, symbols."><Input type="password" autoComplete="new-password" required minLength={10} value={f.new_password} onChange={(e) => setF({ ...f, new_password: e.target.value })} /></Field>
        <Field label="New password again" hint={mismatch ? "The two new passwords are not the same." : undefined}><Input type="password" autoComplete="new-password" required minLength={10} value={f.again} onChange={(e) => setF({ ...f, again: e.target.value })} /></Field>
        <div><Button variant="primary" type="submit" busy={busy === "pw"} disabled={mismatch || !f.current_password || f.new_password.length < 10 || f.again !== f.new_password}>Change password</Button></div>
      </form>
    </Card>
  );
}

function Usage() {
  const { data } = useApi<any>("/usage");
  const costs = useAiCosts();
  if (!data) return <Spinner />;
  const L = data.limits, U = data.usage;
  const aiOver = L.ai_tokens > 0 && (U.ai_tokens || 0) > L.ai_tokens;
  const bar = (used: number, limit: number) => limit < 0 ? "unlimited" : <>
    <Progress value={(100 * used) / Math.max(1, limit)} label={`${used.toLocaleString()} / ${limit.toLocaleString()}`} />
    {used > limit ? <span className="font-medium text-critical">Over the plan&apos;s limit</span> : used >= 0.8 * limit ? <span className="text-amber-700">Close to the plan&apos;s limit</span> : null}</>;
  return (
    <Card title={<span>Usage & plan <Badge tone="info">{data.plan}</Badge></span>}>
      <div className="grid gap-3 md:grid-cols-4">
        <Stat label="Runs this month" value={U.run || 0} sub={bar(U.run || 0, L.runs)} />
        <Stat label="Discovery runs" value={U.discovery || 0} sub={bar(U.discovery || 0, L.discovery)} />
        <Stat label="AI tokens" value={(U.ai_tokens || 0).toLocaleString()} sub={bar(U.ai_tokens || 0, L.ai_tokens)} />
        <Stat label="Execution minutes" value={U.execution_minutes} sub={bar(U.execution_ms || 0, L.execution_ms)} />
      </div>
      <div className={cx("mt-3 rounded-md border px-3 py-2 text-sm", aiOver ? "border-red-200 bg-red-50 text-red-900" : "border-line bg-surface")}>
        <b>AI this month:</b> {(U.ai_tokens || 0).toLocaleString()} of {L.ai_tokens < 0 ? "unlimited" : L.ai_tokens.toLocaleString()} tokens
        {L.ai_tokens > 0 && ` (${Math.round((100 * (U.ai_tokens || 0)) / L.ai_tokens)}% of the plan's limit)`}, in {U.ai_calls || 0} AI calls.
        {costs.ready && costs.since && <> AI cost on record since {fmtDate(costs.since)}: <b>{usd(costs.sinceDate(costs.since > data.period_start ? costs.since : data.period_start))}</b>
          {costs.since > data.period_start && !costs.everything && <span className="text-ink-muted"> (the cost of earlier calls this month is no longer listed; the token count is complete)</span>}.</>}
      </div>
      <p className="mt-2 text-xs text-ink-muted">Period since {fmtDate(data.period_start)} · {U.tests_executed || 0} tests executed · {U.ai_calls || 0} AI calls · {U.projects} active projects (limit {L.projects < 0 ? "∞" : L.projects}).</p>
    </Card>
  );
}

function OrgGeneral({ onSaved }: { onSaved: () => void }) {
  const { data, reload } = useApi<any>("/org");
  const { can } = useMe();
  const [f, setF] = useState<any>(null);
  const { busy, run } = useAction();
  if (!data) return null;
  const v = f || data;
  return (
    <Card title="Organization" actions={can("admin") && <Button variant="primary" busy={busy === "s"} onClick={() => run("s", async () => { await api("/org", { method: "PATCH", body: { name: v.name, retention_days: +v.retention_days } }); reload(); onSaved(); }, "Saved")}>Save</Button>}>
      <div className="grid gap-3 md:grid-cols-2">
        <Field label="Name"><Input disabled={!can("admin")} value={v.name} onChange={(e) => setF({ ...v, name: e.target.value })} /></Field>
        <Field label="Default data retention (days)" hint="Applies to runs, evidence, discovery data and AI context unless a project overrides it."><Input disabled={!can("admin")} type="number" value={v.retention_days} onChange={(e) => setF({ ...v, retention_days: e.target.value })} /></Field>
      </div>
    </Card>
  );
}

function Members() {
  const { data, reload } = useApi<any[]>("/org/members");
  const { can, me } = useMe();
  const [f, setF] = useState({ email: "", role: "viewer", full_name: "" });
  const [created, setCreated] = useState<any>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  return (
    <Card title="Members & roles">
      <p className="mb-2 text-xs text-ink-muted">Owner: everything incl. owners · Admin: members, keys, authorization, destructive tests, deletion · Editor: configure, generate, approve, run · Viewer: read only.</p>
      <Table head={["Email", "Name", "Role", "Since", ""]}>
        {data?.map((m) => (
          <tr key={m.user_id} className="border-b border-line last:border-0">
            <td className="px-2 py-1.5">{m.email}</td><td className="px-2 py-1.5">{m.full_name}</td>
            <td className="px-2 py-1.5">{can("admin") && m.user_id !== me?.user?.id ? (
              <Select value={m.role} onChange={(e) => run("r" + m.user_id, () => api(`/org/members/${m.user_id}`, { method: "PATCH", body: { role: e.target.value } }).then(reload), "Role updated")}>{["viewer", "editor", "admin", "owner"].map((r) => <option key={r}>{r}</option>)}</Select>
            ) : m.role}</td>
            <td className="px-2 py-1.5 text-xs">{fmtDate(m.created_at)}</td>
            <td className="px-2 py-1.5 text-right">{can("admin") && m.user_id !== me?.user?.id && <Button size="sm" variant="ghost" onClick={async () => (await ask({ title: `Remove ${m.email}?`, body: "They lose access to every project of this organization at once.", confirmLabel: "Remove member" })) && run("x" + m.user_id, () => api(`/org/members/${m.user_id}`, { method: "DELETE" }).then(reload))}>Remove</Button>}</td>
          </tr>
        ))}
      </Table>
      {can("admin") && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <Field label="Email"><Input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
          <Field label="Name"><Input value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} /></Field>
          <Field label="Role"><Select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{["viewer", "editor", "admin"].map((r) => <option key={r}>{r}</option>)}</Select></Field>
          <Button hint="Give another person access; they get a one-time password" busy={busy === "add"} onClick={() => run("add", async () => { const r = await api("/org/members", { body: f }); setF({ email: "", role: "viewer", full_name: "" }); reload(); if (r.temporary_password) setCreated(r); }, "Member added")}>Add member</Button>
        </div>
      )}
      <Modal open={!!created} onClose={() => setCreated(null)} title="New user created">
        <p className="text-sm">Share this one-time temporary password with <b>{created?.email}</b> through a secure channel. It will not be shown again; ask them to change it after signing in.</p>
        <div className="mono mt-2 rounded bg-surface p-2">{created?.temporary_password}</div>
      </Modal>
    </Card>
  );
}

function ApiKeys() {
  const { data, reload } = useApi<any[]>("/api-keys");
  const [f, setF] = useState({ name: "", role: "editor", expires_in_days: "" as any });
  const [key, setKey] = useState<string | null>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  return (
    <div>
      <p className="mb-2 text-xs text-ink-muted">Use with the <span className="mono">X-API-Key</span> header for CI/CD and integrations. Full API reference at <span className="mono">/docs</span> on the API server.</p>
      <Table head={["Name", "Prefix", "Role", "Last used", "Expires", "Status", ""]} empty="No API keys.">
        {data?.map((k) => (
          <tr key={k.id} className="border-b border-line last:border-0">
            <td className="px-2 py-1.5">{k.name}</td><td className="mono px-2 py-1.5 text-xs">{k.prefix}…</td><td className="px-2 py-1.5">{k.role}</td>
            <td className="px-2 py-1.5 text-xs">{fmtDate(k.last_used_at)}</td><td className="px-2 py-1.5 text-xs">{fmtDate(k.expires_at)}</td>
            <td className="px-2 py-1.5">{k.revoked_at ? <Badge>revoked</Badge> : <Badge tone="good">active</Badge>}</td>
            <td className="px-2 py-1.5 text-right">{!k.revoked_at && <Button hint="Stop this key from working, immediately and for good" size="sm" variant="ghost" onClick={async () => (await ask({ title: "Revoke this API key?", body: "Anything that uses it (CI, scripts) stops working immediately. This cannot be undone.", confirmLabel: "Revoke key" })) && run("rv" + k.id, () => api(`/api-keys/${k.id}`, { method: "DELETE" }).then(reload))}>Revoke</Button>}</td>
          </tr>
        ))}
      </Table>
      <div className="mt-3 flex flex-wrap items-end gap-2">
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="CI pipeline" /></Field>
        <Field label="Role"><Select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{["viewer", "editor", "admin"].map((r) => <option key={r}>{r}</option>)}</Select></Field>
        <Field label="Expires in (days)"><Input type="number" value={f.expires_in_days} onChange={(e) => setF({ ...f, expires_in_days: e.target.value })} placeholder="never" /></Field>
        <Button hint="Create a key for scripts and CI to use the platform without a password" disabled={!f.name} busy={busy === "c"} onClick={() => run("c", async () => { const r = await api("/api-keys", { body: { ...f, expires_in_days: f.expires_in_days ? +f.expires_in_days : null } }); setKey(r.key); reload(); })}>Create key</Button>
      </div>
      <Modal open={!!key} onClose={() => setKey(null)} title="API key created"><p className="text-sm">Copy it now — it will not be shown again.</p><div className="mono mt-2 break-all rounded bg-surface p-2 text-sm">{key}</div></Modal>
    </div>
  );
}

function Webhooks() {
  const { data, reload } = useApi<any[]>("/webhooks");
  const integ = useApi<any>("/integrations");
  const [f, setF] = useState({ name: "", url: "", events: [] as string[] });
  const [secret, setSecret] = useState<string | null>(null);
  const [deliv, setDeliv] = useState<any[] | null>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  const events: string[] = integ.data?.webhooks.events || [];
  return (
    <div>
      <Table head={["Name", "URL", "Events", "Last delivery", ""]} empty="No webhooks.">
        {data?.map((w) => (
          <tr key={w.id} className="border-b border-line last:border-0">
            <td className="px-2 py-1.5">{w.name}</td><td className="mono px-2 py-1.5 text-xs">{w.url}</td><td className="px-2 py-1.5 text-xs">{w.events.join(", ") || "all"}</td>
            <td className="px-2 py-1.5 text-xs">{w.last_status || "—"}</td>
            <td className="whitespace-nowrap px-2 py-1.5 text-right">
              <Button hint="Send a test notification to this address now" size="sm" variant="ghost" onClick={() => run("t" + w.id, () => api(`/webhooks/${w.id}/test`, { method: "POST" }), "Test delivery queued")}>Send a test</Button>
              <Button hint="See the notifications sent to this address and whether they arrived" size="sm" variant="ghost" onClick={() => run("d" + w.id, async () => setDeliv(await api(`/webhooks/${w.id}/deliveries`)))}>Deliveries</Button>
              <Button size="sm" variant="ghost" onClick={() => run("a" + w.id, () => api(`/webhooks/${w.id}?is_active=${!w.is_active}`, { method: "PATCH" }).then(reload))}>{w.is_active ? "Pause" : "Resume"}</Button>
              <Button size="sm" variant="ghost" onClick={async () => (await ask({ title: "Delete this webhook?", body: "No more notifications are sent to its address.", confirmLabel: "Delete webhook" })) && run("x" + w.id, () => api(`/webhooks/${w.id}`, { method: "DELETE" }).then(reload))}>Delete</Button>
            </td>
          </tr>
        ))}
      </Table>
      <div className="mt-3 grid gap-2 md:grid-cols-4">
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="URL"><Input type="url" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} placeholder="https://hooks.example.com/qa" /></Field>
        <Field label="Events (none = all)"><Select multiple className="h-24" value={f.events} onChange={(e) => setF({ ...f, events: Array.from(e.target.selectedOptions).map((o) => o.value) })}>{events.map((x) => <option key={x}>{x}</option>)}</Select></Field>
        <div className="flex items-end"><Button hint="Send a notification to another system when runs and reports finish" disabled={!f.url} busy={busy === "c"} onClick={() => run("c", async () => { const r = await api("/webhooks", { body: f }); setSecret(r.signing_secret); setF({ name: "", url: "", events: [] }); reload(); })}>Add webhook</Button></div>
      </div>
      <Modal open={!!secret} onClose={() => setSecret(null)} title="Webhook signing secret"><p className="text-sm">Verify the <span className="mono">X-QA-Signature: sha256=…</span> header (HMAC-SHA256 of the raw body) with this secret. Shown once.</p><div className="mono mt-2 break-all rounded bg-surface p-2 text-sm">{secret}</div></Modal>
      <Modal open={!!deliv} onClose={() => setDeliv(null)} title="Recent deliveries" wide><Json value={deliv} maxHeight={500} /></Modal>
    </div>
  );
}

function Audit() {
  const { me } = useMe();
  const PAGE = 20;
  const [prefix, setPrefix] = useState("");
  const [rows, setRows] = useState<any[] | null>(null);
  const [more, setMore] = useState(true);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const projects = useApi<any[]>("/projects?include_archived=true");
  const nameOf = (id?: string | null) => projects.data?.find((p) => p.id === id)?.name;
  const load = async (offset: number, pre: string) => {
    setBusy(true); setError(null);
    try {
      const got = await api<any[]>(`/audit-logs?limit=${PAGE}&offset=${offset}${pre ? `&action=${encodeURIComponent(pre)}` : ""}`);
      setRows((cur) => (offset === 0 ? got : [...(cur || []), ...got]));
      setMore(got.length === PAGE);
    } catch (e: any) { setError(e.message || "The activity log could not be loaded"); } finally { setBusy(false); }
  };
  useEffect(() => { load(0, prefix); }, [prefix]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <label className="text-sm text-ink-muted" htmlFor="activity-filter">Show</label>
        <Select id="activity-filter" className="!w-auto" value={prefix} onChange={(e) => setPrefix(e.target.value)}>
          {ACTIVITY_FILTERS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
        </Select>
      </div>
      {error && <p className="text-sm text-critical">{error}</p>}
      {!rows ? <Spinner /> : rows.length === 0 ? <p className="py-4 text-sm text-ink-muted">Nothing recorded for this choice yet.</p> : (
        <ul className="divide-y divide-line">
          {rows.map((a) => (
            <li key={a.id} className="py-2">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
                <span className="min-w-0 flex-1 text-sm">{describeActivity(a, me?.user?.id, nameOf(a.project_id))}</span>
                <span className="whitespace-nowrap text-xs text-ink-muted">{fmtDate(a.created_at)}</span>
                <button type="button" aria-expanded={!!open[a.id]} className="text-xs text-brand hover:underline" onClick={() => setOpen((o) => ({ ...o, [a.id]: !o[a.id] }))}>{open[a.id] ? "Hide technical details" : "Technical details"}</button>
              </div>
              {open[a.id] && (
                <dl className="mt-2 grid gap-x-4 gap-y-1 rounded-md bg-surface p-3 text-xs sm:grid-cols-[9rem_1fr]">
                  <dt className="text-ink-muted">Recorded as</dt><dd className="mono break-all">{a.action}</dd>
                  <dt className="text-ink-muted">Done by</dt><dd className="break-all">{a.actor || "the platform"}{a.actor_api_key_id && " (API key)"}</dd>
                  {a.entity_type && <><dt className="text-ink-muted">Applies to</dt><dd className="mono break-all">{a.entity_type} {a.entity_id}</dd></>}
                  {a.project_id && <><dt className="text-ink-muted">Project</dt><dd className="break-all">{nameOf(a.project_id) || "—"} <span className="mono text-ink-muted">{a.project_id}</span></dd></>}
                  {a.ip && <><dt className="text-ink-muted">Network address</dt><dd className="mono">{a.ip}</dd></>}
                  {a.correlation_id && <><dt className="text-ink-muted">Request ID</dt><dd className="mono break-all">{a.correlation_id}</dd></>}
                  {a.details && Object.keys(a.details).length > 0 && <><dt className="text-ink-muted">Data</dt><dd><pre className="mono overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(a.details, null, 2)}</pre></dd></>}
                </dl>
              )}
            </li>
          ))}
        </ul>
      )}
      {rows && rows.length > 0 && more && <div className="mt-3"><Button busy={busy} onClick={() => load(rows.length, prefix)}>Load more</Button></div>}
      {rows && rows.length > 0 && !more && <p className="mt-3 text-xs text-ink-muted">That is everything recorded{prefix ? " for this choice" : ""}.</p>}
    </div>
  );
}
