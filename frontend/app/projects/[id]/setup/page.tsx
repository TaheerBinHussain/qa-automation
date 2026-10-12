"use client";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { RecordLogin } from "@/components/RecordLogin";
import { Badge, Button, Callout, Card, Check, ErrorBox, Field, Help, Input, Modal, PageIntro, Select, Spinner, Table, Textarea, useAction, useConfirm, Disclosure } from "@/components/ui";

export default function SetupPage() {
  return <Suspense><Setup /></Suspense>;
}

function Setup() {
  const { project } = useProject();
  const envs = useApi<any[]>(`/projects/${project.id}/environments`);
  const targets = useApi<any[]>(`/projects/${project.id}/targets`);
  const creds = useApi<any[]>(`/projects/${project.id}/credentials`);
  if (!envs.data || !targets.data || !creds.data) return <Spinner />;
  const reloadAll = () => { envs.reload(); targets.reload(); creds.reload(); };
  return (
    <div className="space-y-4">
      <PageIntro title="Setup & scope">Tell the platform what to test and where it may go: environments (base URLs), the target and its
        domain allowlist, your authorization to test, and login credentials. Testing a site that is not deployed yet? Upload its code below.</PageIntro>
      <UploadCode envs={envs.data} reload={reloadAll} />
      <Environments envs={envs.data} creds={creds.data} reload={reloadAll} />
      <Targets targets={targets.data} envs={envs.data} reload={reloadAll} />
      <Credentials creds={creds.data} envs={envs.data} reload={reloadAll} />
    </div>
  );
}

function UploadCode({ envs, reload }: { envs: any[]; reload: () => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const params = useSearchParams();
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState<string | null>(params.get("upload_error"));
  const [busy, setBusy] = useState(false);
  const hosted = envs.filter((e) => e.variables?.hosted_site_id);
  return (
    <Card title={<span>Website code (not deployed yet) <Help text="Upload a .zip of a static site or front-end build output (dist/, build/, out/). It is hosted in an isolated preview sandbox and becomes the default environment, so discovery and runs test it like a live site. Uploaded code is never executed." /></span>}>
      {hosted.length > 0 && (
        <ul className="mb-3 space-y-1 text-sm">{hosted.map((e) => (
          <li key={e.id}>📦 <b>{e.name}</b> {e.is_default && <Badge tone="info">default</Badge>} — preview:{" "}
            <a className="text-brand underline" href={e.variables.public_url} target="_blank" rel="noreferrer">{e.variables.public_url}</a></li>))}</ul>
      )}
      {error && <div className="mb-2"><Callout tone="bad" title="Upload not hosted">{error}</Callout></div>}
      {result && <div className="mb-2"><Callout tone="good" title="Website hosted and ready to test">
        Preview: <a className="underline" href={result.preview_url} target="_blank" rel="noreferrer">{result.preview_url}</a> · {result.files} files · root {result.root}
        {result.single_page_app && " · single-page app"}. It is now the default environment — go to Discovery to map it.
        {result.notes?.map((n: string, i: number) => <div key={i} className="text-xs">{n}</div>)}</Callout></div>}
      {can("editor") ? (
        <form className="flex flex-wrap items-end gap-2" onSubmit={async (e) => {
          e.preventDefault(); setError(null); setResult(null);
          if (!file) return setError("Choose a .zip file first");
          setBusy(true);
          const fd = new FormData(); fd.append("file", file);
          try { setResult(await api(`/projects/${project.id}/website-upload`, { form: fd })); reload(); }
          catch (err: any) { setError(err.message); } finally { setBusy(false); }
        }}>
          <Field label="Website .zip"><Input type="file" accept=".zip,application/zip" onChange={(e) => setFile(e.target.files?.[0] || null)} /></Field>
          <Button variant="primary" busy={busy} type="submit" hint="Host this code in the private preview sandbox and make it the default environment">Upload & host</Button>
        </form>
      ) : <p className="text-sm text-ink-muted">Editors can upload website code.</p>}
    </Card>
  );
}

function Environments({ envs, creds, reload }: { envs: any[]; creds: any[]; reload: () => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const [edit, setEdit] = useState<any | null>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  return (
    <Card title="Environments" actions={can("editor") && <Button hint="Add another copy of the site (for example staging) with its own address and login" size="sm" onClick={() => setEdit({ name: "", base_url: "", browser: "chromium", viewport_width: 1366, viewport_height: 768, is_default: envs.length === 0, credential_id: null })}>Add environment</Button>}>
      <Table head={["Name", "Base URL", "Browser / viewport", "Auth", ""]} empty="Add an environment (e.g. staging) with its base URL.">
        {envs.map((e) => (
          <tr key={e.id} className="border-b border-line last:border-0">
            <td className="px-2 py-2 font-medium">{e.name} {e.is_default && <Badge tone="info">default</Badge>}</td>
            <td className="mono px-2 py-2 text-xs">{e.base_url}</td>
            <td className="px-2 py-2">{e.browser} · {e.viewport_width}×{e.viewport_height}</td>
            <td className="px-2 py-2">{creds.find((c) => c.id === e.credential_id)?.name || <span className="text-ink-muted">none</span>}</td>
            <td className="px-2 py-2 text-right">
              {can("editor") && <Button size="sm" variant="ghost" onClick={() => setEdit(e)}>Edit</Button>}
              {can("admin") && <Button size="sm" variant="ghost" busy={busy === e.id} onClick={async () => (await ask({ title: `Delete environment ${e.name}?`, body: "Its targets and saved login go with it.", confirmLabel: "Delete environment" })) && run(e.id, () => api(`/environments/${e.id}`, { method: "DELETE" }).then(reload))}>Delete</Button>}
            </td>
          </tr>
        ))}
      </Table>
      {edit && <EnvForm env={edit} creds={creds} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} projectId={project.id} />}
    </Card>
  );
}

function EnvForm({ env, creds, onClose, onSaved, projectId }: any) {
  const [f, setF] = useState({ ...env });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Modal open onClose={onClose} title={env.id ? "Edit environment" : "Add environment"}>
      <form className="space-y-3" onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body = { name: f.name, base_url: f.base_url, browser: f.browser, viewport_width: +f.viewport_width, viewport_height: +f.viewport_height, is_default: f.is_default, credential_id: f.credential_id || null };
        try {
          if (env.id) await api(`/environments/${env.id}`, { method: "PATCH", body });
          else await api(`/projects/${projectId}/environments`, { body });
          onSaved();
        } catch (err: any) { setError(err.message); } finally { setBusy(false); }
      }}>
        <ErrorBox error={error} />
        <Field label="Name"><Input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="staging" /></Field>
        <Field label="Base URL"><Input required type="url" value={f.base_url} onChange={(e) => setF({ ...f, base_url: e.target.value })} /></Field>
        <div className="grid grid-cols-3 gap-2">
          <Field label="Browser"><Select value={f.browser} onChange={(e) => setF({ ...f, browser: e.target.value })}><option>chromium</option><option>firefox</option><option>webkit</option></Select></Field>
          <Field label="Width"><Input type="number" value={f.viewport_width} onChange={(e) => setF({ ...f, viewport_width: e.target.value })} /></Field>
          <Field label="Height"><Input type="number" value={f.viewport_height} onChange={(e) => setF({ ...f, viewport_height: e.target.value })} /></Field>
        </div>
        <Field label="Authentication"><Select value={f.credential_id || ""} onChange={(e) => setF({ ...f, credential_id: e.target.value })}>
          <option value="">None</option>{creds.map((c: any) => <option key={c.id} value={c.id}>{c.name} ({c.auth_type})</option>)}
        </Select></Field>
        <Check label="Default environment" checked={!!f.is_default} onChange={(v) => setF({ ...f, is_default: v })} />
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} type="submit">Save</Button></div>
      </form>
    </Modal>
  );
}

function Targets({ targets, envs, reload }: { targets: any[]; envs: any[]; reload: () => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const [edit, setEdit] = useState<any | null>(null);
  const [auth, setAuth] = useState<any | null>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  return (
    <Card title="Target URL, scope & authorization" actions={can("editor") && envs.length > 0 && <Button hint="Add another address to test in this project" size="sm" onClick={() => setEdit({ environment_id: envs[0].id, url: envs[0].base_url, target_type: "public_url", allowed_domains: [], excluded_paths: [], max_pages: 25, max_depth: 3, respect_robots: true, allow_form_probing: true, allow_destructive_discovery: false })}>Add target</Button>}>
      {targets.length === 0 && <p className="text-sm text-ink-muted">Add the URL to test. Only hosts in its allowlist can ever be contacted during discovery or runs.</p>}
      <div className="space-y-3">
        {targets.map((t) => (
          <div key={t.id} className="rounded-md border border-line p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="mono text-sm">{t.url}</span>
              <Badge>{t.target_type === "private_url" ? "private / staging" : "public"}</Badge>
              {t.authorization_confirmed ? <Badge tone="good">✓ Authorized</Badge> : <Badge tone="bad">✕ Authorization required</Badge>}
              {t.verified_at ? <Badge tone="good">✓ Ownership verified</Badge> : <Badge title="Optional: proves the site is yours by placing a small file on it">ownership not proven (optional)</Badge>}
            </div>
            <div className="mt-2 grid gap-1 text-xs text-ink-soft sm:grid-cols-2">
              <div>Allowed domains: <span className="mono">{t.allowed_domains.join(", ")}</span></div>
              <div>Excluded paths: <span className="mono">{t.excluded_paths.join(", ") || "—"}</span></div>
              <div>Crawl limits: {t.max_pages} pages, depth {t.max_depth}</div>
              <div>robots.txt: {t.respect_robots ? "respected" : "ignored"} · form validation probing: {t.allow_form_probing ? "on" : "off"} · destructive discovery: {t.allow_destructive_discovery ? "ALLOWED" : "off"}</div>
              {t.authorization_confirmed && <div className="sm:col-span-2">Authorized {fmtDate(t.authorization_confirmed_at)}: “{t.authorization_statement}”</div>}
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {can("editor") && <Button hint="Change the start address, allowed domains, page limits and excluded paths" size="sm" onClick={() => setEdit(t)}>Edit scope</Button>}
              {can("admin") && !t.authorization_confirmed && <Button hint="Confirm that you own this site or have written permission to test it. Nothing runs without it" size="sm" variant="primary" onClick={() => setAuth(t)}>Confirm authorization</Button>}
              {can("admin") && t.authorization_confirmed && <Button hint="Withdraw the permission: discovery and runs stop being possible" size="sm" variant="ghost" busy={busy === "rev" + t.id} onClick={async () => (await ask({ title: "Revoke the authorization to test this site?", body: "Discovery and runs stop being possible until someone confirms it again.", confirmLabel: "Revoke authorization" })) && run("rev" + t.id, () => api(`/targets/${t.id}/revoke-authorization`, { method: "POST" }).then(reload), "Authorization revoked")}>Revoke authorization</Button>}
              {can("editor") && <Button size="sm" variant="ghost" busy={busy === "ver" + t.id} onClick={() => run("ver" + t.id, async () => {
                const r = await api(`/targets/${t.id}/verify`, { method: "POST" });
                reload();
                if (!r.verified) throw new Error(`Not verified. Serve the token below at ${r.url}${r.error ? ` (${r.error})` : ""}`);
              }, "Ownership verified")}>Verify ownership</Button>}
            </div>
            {!t.verified_at && <Disclosure className="mt-2" title="How to prove the site is yours (optional)" hint="for your web developer">
              <p className="text-xs text-ink-muted">Put a text file on the site at <span className="mono break-all">/.well-known/qa-platform-verification.txt</span> containing exactly <span className="mono break-all">{t.verification_token}</span>, then click “Verify ownership”. Testing works without this step.</p>
            </Disclosure>}
          </div>
        ))}
      </div>
      {edit && <TargetForm target={edit} envs={envs} projectId={project.id} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
      {auth && <AuthorizeForm target={auth} onClose={() => setAuth(null)} onSaved={() => { setAuth(null); reload(); }} />}
    </Card>
  );
}

function TargetForm({ target, envs, projectId, onClose, onSaved }: any) {
  const [f, setF] = useState({ ...target, allowed: target.allowed_domains.join("\n"), excluded: target.excluded_paths.join("\n") });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lines = (s: string) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
  return (
    <Modal open onClose={onClose} title={target.id ? "Edit target scope" : "Add target"} wide>
      <form className="grid gap-3 md:grid-cols-2" onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body: any = { url: f.url, target_type: f.target_type, allowed_domains: lines(f.allowed), excluded_paths: lines(f.excluded), max_pages: +f.max_pages, max_depth: +f.max_depth, respect_robots: f.respect_robots, allow_form_probing: f.allow_form_probing, allow_destructive_discovery: f.allow_destructive_discovery };
        try {
          if (target.id) await api(`/targets/${target.id}`, { method: "PATCH", body });
          else await api(`/projects/${projectId}/targets`, { body: { ...body, environment_id: f.environment_id } });
          onSaved();
        } catch (err: any) { setError(err.message); } finally { setBusy(false); }
      }}>
        <div className="md:col-span-2"><ErrorBox error={error} /></div>
        {!target.id && <Field label="Environment"><Select value={f.environment_id} onChange={(e) => setF({ ...f, environment_id: e.target.value })}>{envs.map((e: any) => <option key={e.id} value={e.id}>{e.name}</option>)}</Select></Field>}
        <Field label="Start URL"><Input required type="url" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} /></Field>
        <Field label="Type"><Select value={f.target_type} onChange={(e) => setF({ ...f, target_type: e.target.value })}><option value="public_url">Public</option><option value="private_url">Private / staging</option></Select></Field>
        <Field label="Allowed domains (one per line)" hint="Strict allowlist. Requests to any other host are blocked. Use *.example.com for subdomains. Empty = the URL's host.">
          <Textarea rows={4} value={f.allowed} onChange={(e) => setF({ ...f, allowed: e.target.value })} />
        </Field>
        <Field label="Excluded paths (glob, one per line)" hint="e.g. /admin/*, /billing*"><Textarea rows={4} value={f.excluded} onChange={(e) => setF({ ...f, excluded: e.target.value })} /></Field>
        <Field label="Max pages"><Input type="number" min={1} max={500} value={f.max_pages} onChange={(e) => setF({ ...f, max_pages: e.target.value })} /></Field>
        <Field label="Max depth"><Input type="number" min={0} max={10} value={f.max_depth} onChange={(e) => setF({ ...f, max_depth: e.target.value })} /></Field>
        <div className="space-y-2 md:col-span-2">
          <Check label="Respect robots.txt" checked={f.respect_robots} onChange={(v) => setF({ ...f, respect_robots: v })} />
          <Check label="Probe form validation in the browser (no submission)" checked={f.allow_form_probing} onChange={(v) => setF({ ...f, allow_form_probing: v })} />
          <Check label="Allow destructive links/actions during discovery" hint="Off by default. Only enable for disposable test environments." checked={f.allow_destructive_discovery} onChange={(v) => setF({ ...f, allow_destructive_discovery: v })} />
          {target.id && <p className="text-xs text-amber-800">Changing the URL or allowlist requires authorization to be confirmed again.</p>}
        </div>
        <div className="flex justify-end gap-2 md:col-span-2"><Button type="button" onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} type="submit">Save</Button></div>
      </form>
    </Modal>
  );
}

function AuthorizeForm({ target, onClose, onSaved }: any) {
  const [ok, setOk] = useState(false);
  const [statement, setStatement] = useState("I confirm that I own this application or have written authorization from its owner to run automated tests against it within the configured scope.");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Modal open onClose={onClose} title="Confirm testing authorization">
      <div className="space-y-3 text-sm">
        <p>Automated testing sends real traffic to <span className="mono">{target.url}</span> and the allowed domains <span className="mono">{target.allowed_domains.join(", ")}</span>. Destructive tests stay disabled unless explicitly enabled.</p>
        <ErrorBox error={error} />
        <Field label="Authorization statement"><Textarea rows={4} value={statement} onChange={(e) => setStatement(e.target.value)} /></Field>
        <Check label="I confirm I am authorized to test this application" checked={ok} onChange={setOk} />
        <p className="text-xs text-ink-muted">Your name, time and IP address are recorded in the audit log.</p>
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button hint="Confirm that you own this site or have written permission to test it. Nothing runs without it" variant="primary" disabled={!ok} busy={busy} onClick={async () => {
            setBusy(true); setError(null);
            try { await api(`/targets/${target.id}/authorize`, { body: { confirm: true, statement } }); onSaved(); }
            catch (e: any) { setError(e.message); } finally { setBusy(false); }
          }}>Confirm authorization</Button>
        </div>
      </div>
    </Modal>
  );
}

const AUTH_TYPES: Record<string, string> = {
  form_login: "Login form (username + password)", http_basic: "HTTP Basic auth", bearer_token: "Bearer / API token header",
  cookies: "Session cookies", storage_state: "Playwright storage state (JSON)",
};
const AUTH_LABELS: Record<string, string> = { ...AUTH_TYPES, recorded: "Recorded login" };

function Credentials({ creds, envs, reload }: { creds: any[]; envs: any[]; reload: () => void }) {
  const { project } = useProject();
  const { can } = useMe();
  const [form, setForm] = useState<any | null>(null);
  const [recording, setRecording] = useState(false);
  const { busy, run } = useAction();
  const ask = useConfirm();
  const stale = creds.filter((c) => c.auth_type === "recorded" && c.last_verification_status === "needs re-recording");
  return (
    <Card title="Credentials" actions={can("editor") && <div className="flex gap-2"><Button hint="Sign in once in a browser shown here; the platform keeps the session and repeats your steps when it expires" size="sm" variant="primary" onClick={() => setRecording(true)}>Record login</Button><Button hint="Other ways to sign in: HTTP Basic, an API token, session cookies or a saved browser session" size="sm" onClick={() => setForm({})}>Add credential</Button></div>}>
      <p className="mb-3 text-xs text-ink-muted">Passwords are stored encrypted. They are never shown again, never written to logs and never sent to the AI.</p>
      <p className="mb-3 text-xs text-ink-muted"><b>Record login</b> is the recommended way to test signed-in pages: you sign in once in a browser shown here, and every run checks and, when needed, renews that session without guessing.</p>
      {stale.length > 0 && <Callout tone="bad" title="Record the login again" action={can("editor") && <Button hint="Sign in once in a browser shown here; the platform keeps the session and repeats your steps when it expires" size="sm" onClick={() => setRecording(true)}>Record login</Button>}>
        The recorded login &ldquo;{stale[0].name}&rdquo; no longer works: its session has ended and repeating the recorded steps did not sign in (the password or the login page may have changed). Runs that need a signed-in user are not valid until it is recorded again.</Callout>}
      <Table head={["Name", "Type", "Config", "Last verified", ""]} empty="No credentials. Record a login or add one to test signed-in areas.">
        {creds.map((c) => (
          <tr key={c.id} className="border-b border-line last:border-0">
            <td className="px-2 py-2 font-medium">{c.name}</td>
            <td className="px-2 py-2">{AUTH_LABELS[c.auth_type] || c.auth_type}</td>
            <td className="mono px-2 py-2 text-xs">{c.auth_type === "recorded"
              ? `${(c.config.steps || []).length} recorded step(s) · signed-in page ${c.config.check_url || "?"} · recorded ${fmtDate(c.config.recorded_at)}`
              : Object.entries(c.config).map(([k, v]) => `${k}=${v}`).join(" · ") || "—"}</td>
            <td className="px-2 py-2 text-xs">{c.last_verified_at ? <>{fmtDate(c.last_verified_at)} <Badge tone={c.last_verification_status.startsWith("ok") ? "good" : "bad"}>{c.last_verification_status}</Badge></> : "—"}</td>
            <td className="whitespace-nowrap px-2 py-2 text-right">
              {can("editor") && <Button size="sm" variant="ghost" busy={busy === "t" + c.id} onClick={() => run("t" + c.id, async () => {
                const r = await api(`/credentials/${c.id}/test`, { method: "POST" });
                reload();
                if (!r.ok) throw new Error(r.message);
                return r;
              }, "Credential works — session established")}>Test login</Button>}
              {can("editor") && (c.auth_type === "recorded"
                ? <Button hint="Replace the saved login by signing in once more" size="sm" variant="ghost" onClick={() => setRecording(true)}>Record again</Button>
                : <Button hint="Replace the stored secret with a new one" size="sm" variant="ghost" onClick={() => setForm({ rotate: c })}>Rotate</Button>)}
              {can("editor") && <Button size="sm" variant="ghost" busy={busy === "d" + c.id} onClick={async () => (await ask({ title: "Delete this login?", body: "Signed-in areas are not tested until a login is recorded again.", confirmLabel: "Delete login" })) && run("d" + c.id, () => api(`/credentials/${c.id}`, { method: "DELETE" }).then(reload))}>Delete</Button>}
            </td>
          </tr>
        ))}
      </Table>
      {recording && <Modal open onClose={() => setRecording(false)} title="Record login" wide>
        <RecordLogin projectId={project.id} envs={envs} onClose={() => setRecording(false)} onSaved={() => { setRecording(false); reload(); }} />
      </Modal>}
      {form && <CredForm rotate={form.rotate} envs={envs} projectId={project.id} onClose={() => setForm(null)} onSaved={() => { setForm(null); reload(); }} />}
    </Card>
  );
}

function CredForm({ rotate, envs, projectId, onClose, onSaved }: any) {
  const [f, setF] = useState<any>({ name: rotate?.name || "", auth_type: rotate?.auth_type || "form_login", ...(rotate?.config || {}), environment_id: rotate ? "" : envs[0]?.id || "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.value });
  const t = f.auth_type;
  return (
    <Modal open onClose={onClose} title={rotate ? `Rotate ${rotate.name}` : "Add credential"} wide>
      <form className="grid gap-3 md:grid-cols-2" autoComplete="off" onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        const body: any = { name: f.name, auth_type: t };
        for (const k of ["username", "password", "token", "login_url", "username_selector", "password_selector", "submit_selector", "success_url_contains", "success_selector", "header_name"]) if (f[k]) body[k] = f[k];
        try {
          if (t === "cookies") body.cookies = JSON.parse(f.cookies_json || "[]");
          if (t === "storage_state") { body.storage_state = JSON.parse(f.state_json || "{}"); if (f.check_url) body.check_url = f.check_url; }
          if (!rotate && f.environment_id) body.environment_id = f.environment_id;
          if (rotate) await api(`/credentials/${rotate.id}`, { method: "PUT", body });
          else await api(`/projects/${projectId}/credentials`, { body });
          onSaved();
        } catch (err: any) { setError(err instanceof SyntaxError ? "Invalid JSON" : err.message); } finally { setBusy(false); }
      }}>
        <div className="md:col-span-2"><ErrorBox error={error} /></div>
        <Field label="Name"><Input required value={f.name} onChange={set("name")} placeholder="QA test user" /></Field>
        <Field label="Type"><Select value={t} onChange={set("auth_type")}>{Object.entries(AUTH_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
        {(t === "form_login" || t === "http_basic") && <>
          <Field label="Username"><Input required value={f.username || ""} onChange={set("username")} autoComplete="off" /></Field>
          <Field label="Password"><Input required type="password" value={f.password || ""} onChange={set("password")} autoComplete="new-password" /></Field>
        </>}
        {t === "form_login" && <>
          <Field label="Login page URL"><Input required type="url" value={f.login_url || ""} onChange={set("login_url")} /></Field>
          <Field label="Success URL contains (optional)"><Input value={f.success_url_contains || ""} onChange={set("success_url_contains")} placeholder="/dashboard" /></Field>
          <Field label="Username selector (optional)" hint="Auto-detected when empty"><Input value={f.username_selector || ""} onChange={set("username_selector")} /></Field>
          <Field label="Password selector (optional)"><Input value={f.password_selector || ""} onChange={set("password_selector")} /></Field>
          <Field label="Submit selector (optional)"><Input value={f.submit_selector || ""} onChange={set("submit_selector")} /></Field>
          <Field label="Success element selector (optional)"><Input value={f.success_selector || ""} onChange={set("success_selector")} /></Field>
        </>}
        {t === "bearer_token" && <>
          <Field label="Token"><Input required type="password" value={f.token || ""} onChange={set("token")} /></Field>
          <Field label="Header name"><Input value={f.header_name || ""} onChange={set("header_name")} placeholder="Authorization" /></Field>
        </>}
        {t === "cookies" && <div className="md:col-span-2"><Field label="Cookies JSON" hint='[{"name":"session","value":"...","domain":"app.example.com"}]'><Textarea rows={5} className="mono" value={f.cookies_json || ""} onChange={set("cookies_json")} /></Field></div>}
        {t === "storage_state" && <div className="md:col-span-2"><Field label="Storage state JSON"><Textarea rows={6} className="mono" value={f.state_json || ""} onChange={set("state_json")} /></Field></div>}
        {t === "storage_state" && <Field label="Check page (optional)" hint="A page only signed-in users see. Before each run the saved session is opened there; if it shows a login form, signed-in tests are marked Blocked with that reason."><Input value={f.check_url || ""} onChange={set("check_url")} placeholder="https://app.example.com/account" /></Field>}
        {!rotate && <Field label="Use for environment"><Select value={f.environment_id} onChange={set("environment_id")}><option value="">— none —</option>{envs.map((e: any) => <option key={e.id} value={e.id}>{e.name}</option>)}</Select></Field>}
        <div className="flex justify-end gap-2 md:col-span-2"><Button type="button" onClick={onClose}>Cancel</Button><Button variant="primary" busy={busy} type="submit">{rotate ? "Rotate secret" : "Save"}</Button></div>
      </form>
    </Modal>
  );
}
