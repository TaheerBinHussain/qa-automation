"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { usd, useAiCosts } from "@/lib/costs";
import { useMe } from "@/components/AuthProvider";
import { Badge, Button, Empty, ErrorBox, Field, Input, Modal, Spinner, Textarea } from "@/components/ui";

export default function ProjectsPage() {
  const [showArchived, setShowArchived] = useState(false);
  const { data, error, loading, reload } = useApi<any[]>(showArchived ? "/projects?include_archived=true" : "/projects");
  const [open, setOpen] = useState(false);
  const { can } = useMe();
  const costs = useAiCosts();
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Projects</h1>
          <p className="text-sm text-ink-muted">Each project tests one website.</p>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <label className="flex items-center gap-1.5 text-sm text-ink-muted"><input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} /> Show archived</label>
          {can("editor") && <Button hint="Set up testing for another website" variant="primary" onClick={() => setOpen(true)}>New project</Button>}
        </div>
      </div>
      <ErrorBox error={error} />
      {loading && <Spinner />}
      {data && data.length === 0 && <Empty title="No projects yet">Create a project for a live website you are authorized to test, or upload website code that is not deployed yet.
        {can("editor") && <div className="mt-3"><Button variant="primary" onClick={() => setOpen(true)}>Create your first project</Button></div>}</Empty>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {data?.map((p) => (
          <Link key={p.id} href={`/projects/${p.id}`} className="rounded-lg border border-line bg-white p-4 hover:border-brand">
            <div className="flex items-start justify-between gap-2">
              <div className="font-medium">{p.name}</div>
              {p.mode === "requirements_context" && <Badge tone="info">with requirements</Badge>}
            </div>
            {p.description && <p className="mt-1 line-clamp-2 text-sm text-ink-muted">{p.description}</p>}
            {costs.ready && (() => { const c = costs.project(p.id, p.created_at); return (
              <div className="mt-3 text-xs text-ink-soft">AI cost: <b className="tabular-nums">{c.calls === 0 ? (c.complete ? "$0" : "not listed any more") : `${c.complete ? "" : "at least "}${usd(c.total)}`}</b>
                {c.lastRun != null && <span className="text-ink-muted"> · last run {usd(c.lastRun)}</span>}</div>); })()}
            <div className="mt-2 flex items-center justify-between text-xs text-ink-muted">Created {fmtDate(p.created_at)}
              {p.archived && <span className="flex items-center gap-2"><Badge>Archived</Badge>
                {can("editor") && <button className="text-brand underline" onClick={async (e) => { e.preventDefault();
                  await api(`/projects/${p.id}`, { method: "PATCH", body: { archived: false } }); reload(); }}>Restore</button>}</span>}</div>
          </Link>
        ))}
      </div>
      <NewProject open={open} onClose={() => setOpen(false)} />
    </div>
  );
}

function NewProject({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [mode, setMode] = useState<"url" | "zip">("url");
  const [f, setF] = useState({ name: "", url: "", description: "" });
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const router = useRouter();
  return (
    <Modal open={open} onClose={onClose} title="New project">
      <form className="space-y-3" onSubmit={async (e) => {
        e.preventDefault();
        setError(null);
        if (mode === "zip" && !file) return setError("Choose the .zip file with your website code");
        try {
          setBusy("Creating project…");
          const p = await api("/projects", { body: { name: f.name, description: f.description, url: mode === "url" ? f.url || null : null } });
          if (mode === "zip" && file) {
            setBusy("Uploading and hosting your website in the preview sandbox…");
            const fd = new FormData();
            fd.append("file", file);
            try {
              const r = await api(`/projects/${p.id}/website-upload`, { form: fd });
              router.push(`/projects/${p.id}?hosted=${encodeURIComponent(r.preview_url)}`);
            } catch (err: any) {
              router.push(`/projects/${p.id}/setup?upload_error=${encodeURIComponent(err.message)}`);
            }
            return;
          }
          router.push(`/projects/${p.id}/setup`);
        } catch (err: any) {
          setError(err.message);
        } finally {
          setBusy(null);
        }
      }}>
        <ErrorBox error={error} />
        <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label="What do you want to test?">
          {([["url", "🌐 Live website", "The site is already online (public, staging or internal URL)."],
             ["zip", "📦 Website code (.zip)", "Not deployed yet? Upload the code or build output and we host a private preview to test."]] as const).map(([k, t, d]) => (
            <button type="button" key={k} role="radio" aria-checked={mode === k} onClick={() => setMode(k)}
              className={"rounded-lg border p-3 text-left transition " + (mode === k ? "border-brand bg-brand-soft ring-1 ring-brand" : "border-line hover:border-brand/50")}>
              <div className="font-medium">{t}</div><div className="mt-0.5 text-xs text-ink-muted">{d}</div>
            </button>
          ))}
        </div>
        <Field label="Project name"><Input required minLength={2} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. Company website" /></Field>
        {mode === "url" ? (
          <Field label="Application URL" hint="Its domain becomes the testing allowlist — nothing outside it is ever contacted.">
            <Input type="url" required placeholder="https://staging.example.com" value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} />
          </Field>
        ) : (
          <Field label="Website code (.zip)" hint={<>Static sites (HTML/CSS/JS) or front-end build output (<code>dist/</code>, <code>build/</code>, <code>out/</code>). Un-built source and server apps (PHP, Node, Python) are not executed — deploy those to a staging URL instead.</>}>
            <Input type="file" accept=".zip,application/zip" onChange={(e) => setFile(e.target.files?.[0] || null)} />
          </Field>
        )}
        <Field label="Description (optional)"><Textarea rows={2} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field>
        {busy && <p className="text-sm text-ink-muted" aria-live="polite">{busy}</p>}
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={!!busy} type="submit" hint={mode === "zip" ? "Create the project and host your code for testing" : "Create the project, then configure scope and authorization"}>
            {mode === "zip" ? "Create & upload" : "Create project"}</Button></div>
      </form>
    </Modal>
  );
}
