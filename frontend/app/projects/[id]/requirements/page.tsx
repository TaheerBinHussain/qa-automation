"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Callout, Card, ErrorBox, Field, Input, Json, Modal, Select, Spinner, StatusBadge, Table, Textarea, useAction, useConfirm } from "@/components/ui";

const KINDS: Record<string, [string, string]> = {
  prd: ["PRD / requirements document", ".pdf, .docx, .md, .txt, .html, .json"],
  user_stories: ["User stories / acceptance criteria", ".md, .txt, .docx, .pdf, .json"],
  openapi: ["API specification (OpenAPI / Swagger / Postman)", ".json, .yaml — generates executable API tests"],
  manual_tests: ["Existing test cases (Test Case | Input | Expected Result)", ".csv or .json — columns: Test Condition, Test Case, Input, Expected Result (Steps optional). The AI converts each row into executable steps."],
  code_zip: ["Source code (.zip)", "Routes, form fields and validation rules are extracted as context (read-only, never executed)"],
  other: ["Other context", "any text document"],
};

export default function Requirements() {
  const { project } = useProject();
  const { can } = useMe();
  const { data, reload } = useApi<any[]>(`/projects/${project.id}/requirements`);
  const [kind, setKind] = useState("user_stories");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState({ open: false, title: "", text: "" });
  const [view, setView] = useState<any>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  return (
    <div className="space-y-4">
      <Card title="Add requirements & application context">
        <div className="mb-3 grid gap-2 text-sm md:grid-cols-2">
          <Callout title="Requirements, PRDs, user stories">Describe what the application <b>should</b> do. The AI uses them to design test conditions and test cases, and flags any conflict with what it observed on the site.</Callout>
          <Callout title="Test cases you already have">Upload your table (e.g. <i>Valid login | Email: ali@gmail.com, Password: 123456 | User successfully logs in</i>) as <b>Existing test cases</b>. Each row is imported and the AI turns it into executable browser steps.
            <button type="button" className="ml-1 underline" onClick={() => {
              const csv = "Test Condition,Test Case,Input,Expected Result\nVerify login with valid credentials,Valid login,\"Email: ali@gmail.com, Password: 123456\",User successfully logs in\nVerify login with invalid credentials,Wrong password,Correct email + wrong password,Show \"Invalid password\"\nVerify required-field validation,Empty email,\"Email empty, password entered\",Show \"Email required\"\nVerify email format validation,Invalid email,ali@,Show \"Invalid email format\"\n";
              const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = "test-cases-template.csv"; a.click();
            }}>Download CSV template</button></Callout>
        </div>
        {can("editor") ? (
          <form className="grid gap-3 md:grid-cols-4" onSubmit={async (e) => {
            e.preventDefault(); setError(null);
            if (!file) return setError("Choose a file");
            const fd = new FormData(); fd.append("kind", kind); fd.append("title", title); fd.append("file", file);
            await run("up", async () => { await api(`/projects/${project.id}/requirements`, { form: fd }); setFile(null); setTitle(""); reload(); }, "Uploaded");
          }}>
            <Field label="Type" hint={KINDS[kind][1]}><Select value={kind} onChange={(e) => setKind(e.target.value)}>{Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v[0]}</option>)}</Select></Field>
            <Field label="Title (optional)"><Input value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
            <Field label="File"><Input type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} /></Field>
            <div className="flex items-end gap-2"><Button hint="Upload the chosen file" variant="primary" busy={busy === "up"} type="submit">Upload</Button><Button hint="Type or paste requirements instead of uploading a file" type="button" onClick={() => setText({ ...text, open: true })}>Paste text</Button></div>
            <div className="md:col-span-4"><ErrorBox error={error} /></div>
          </form>
        ) : <p className="text-sm text-ink-muted">Viewer access: read only.</p>}
      </Card>
      <Card title="Documents">
        {!data ? <Spinner /> : (
          <Table head={["Title", "Type", "Status", "Extracted", "Active", "Added", ""]} empty="No requirements yet.">
            {data.map((r) => (
              <tr key={r.id} className="border-b border-line last:border-0">
                <td className="px-2 py-2 font-medium">{r.title}<div className="text-xs text-ink-muted">{r.filename} · {(r.size_bytes / 1024).toFixed(1)} KB</div></td>
                <td className="px-2 py-2">{KINDS[r.kind]?.[0] || r.kind}</td>
                <td className="px-2 py-2"><StatusBadge status={r.status} />{r.error && <div className="text-xs text-critical">{r.error}</div>}</td>
                <td className="px-2 py-2 text-xs">{summary(r)}</td>
                <td className="px-2 py-2">{r.is_active ? <Badge tone="good">✓ used</Badge> : <Badge>ignored</Badge>}</td>
                <td className="px-2 py-2 text-xs">{fmtDate(r.created_at)}</td>
                <td className="whitespace-nowrap px-2 py-2 text-right">
                  <Button hint="Open the details" size="sm" variant="ghost" onClick={() => setView(r)}>View</Button>
                  {can("editor") && <Button size="sm" variant="ghost" onClick={() => run("t" + r.id, () => api(`/requirements/${r.id}?is_active=${!r.is_active}`, { method: "PATCH" }).then(reload))}>{r.is_active ? "Disable" : "Enable"}</Button>}
                  {can("editor") && <Button size="sm" variant="ghost" onClick={async () => (await ask({ title: "Delete this document?", body: "Tests already generated from it are kept.", confirmLabel: "Delete document" })) && run("d" + r.id, () => api(`/requirements/${r.id}`, { method: "DELETE" }).then(reload))}>Delete</Button>}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      <Modal open={text.open} onClose={() => setText({ ...text, open: false })} title="Paste requirements / user stories" wide>
        <div className="space-y-3">
          <Field label="Title"><Input value={text.title} onChange={(e) => setText({ ...text, title: e.target.value })} /></Field>
          <Field label="Text" hint="e.g. “As a shopper, I want to …” or “REQ-12: Passwords must be at least 8 characters.”"><Textarea rows={12} value={text.text} onChange={(e) => setText({ ...text, text: e.target.value })} /></Field>
          <div className="flex justify-end"><Button variant="primary" busy={busy === "txt"} onClick={() => run("txt", async () => {
            await api(`/projects/${project.id}/requirements/text`, { body: { kind: "user_stories", title: text.title || "Pasted requirements", text: text.text } });
            setText({ open: false, title: "", text: "" }); reload();
          }, "Saved")}>Save</Button></div>
        </div>
      </Modal>
      <Modal open={!!view} onClose={() => setView(null)} title={view?.title || ""} wide>{view && <Json value={view.parsed} maxHeight={520} />}</Modal>
    </div>
  );
}

function summary(r: any) {
  const p = r.parsed || {};
  if (r.kind === "openapi") return `${p.endpoints?.length ?? 0} endpoints`;
  if (r.kind === "manual_tests") return `${p.count ?? 0} tests imported ${p.imported ? "(" + p.imported.slice(0, 4).join(", ") + (p.imported.length > 4 ? "…" : "") + ")" : ""}`;
  if (r.kind === "code_zip") return `${p.routes?.length ?? 0} routes · ${p.fields?.length ?? 0} fields · ${(p.frameworks || []).join(", ")}`;
  return `${p.item_count ?? p.items?.length ?? 0} requirement items`;
}
