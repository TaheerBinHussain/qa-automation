"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useMe } from "@/components/AuthProvider";
import { useProject } from "@/components/ProjectContext";
import { Badge, Button, Callout, Card, ErrorBox, Field, Input, Json, Modal, PageIntro, Select, Spinner, StatusBadge, Table, Textarea, useAction, useConfirm } from "@/components/ui";

const KINDS: Record<string, [string, string]> = {
  prd: ["PRD / requirements document", ".pdf, .docx, .md, .txt, .html, .json"],
  user_stories: ["User stories / acceptance criteria", ".md, .txt, .docx, .pdf, .json"],
  openapi: ["API specification (OpenAPI / Swagger / Postman)", ".json, .yaml — generates executable API tests"],
  manual_tests: ["Existing test cases (Test Case | Input | Expected Result)", ".csv or .json — columns: Test Condition, Test Case, Input, Expected Result (Steps optional). The AI converts each row into executable steps."],
  code_zip: ["Source code (.zip)", "Routes, form fields and validation rules are extracted as context (read-only, never executed)"],
  other: ["Other context", "any text document"],
};

const RULE_KINDS = ["user_stories", "prd", "openapi", "code_zip", "other"];
const TEMPLATE_CSV = "Test Condition,Test Case,Input,Expected Result\nVerify login with valid credentials,Valid login,\"Email: ali@gmail.com, Password: 123456\",User successfully logs in\nVerify login with invalid credentials,Wrong password,Correct email + wrong password,Show \"Invalid password\"\nVerify required-field validation,Empty email,\"Email empty, password entered\",Show \"Email required\"\nVerify email format validation,Invalid email,ali@,Show \"Invalid email format\"\n";

/** One upload form: a file, an optional title and, for requirements, what kind of document it is. */
function UploadForm({ kinds, accept, onDone, extra }: { kinds: string[]; accept?: string; onDone: () => void; extra?: React.ReactNode }) {
  const { project } = useProject();
  const [kind, setKind] = useState(kinds[0]);
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [inputKey, setInputKey] = useState(0);
  const { busy, run } = useAction();
  return (
    <form className="space-y-3" onSubmit={async (e) => {
      e.preventDefault(); setError(null);
      if (!file) return setError("Choose a file first");
      const fd = new FormData(); fd.append("kind", kind); fd.append("title", title); fd.append("file", file);
      await run("up", async () => { await api(`/projects/${project.id}/requirements`, { form: fd }); setFile(null); setTitle(""); setInputKey((k) => k + 1); onDone(); }, "Uploaded");
    }}>
      {kinds.length > 1 && <Field label="What is it?" hint={KINDS[kind][1]}><Select value={kind} onChange={(e) => setKind(e.target.value)}>{kinds.map((k) => <option key={k} value={k}>{KINDS[k][0]}</option>)}</Select></Field>}
      <Field label="File" hint={kinds.length === 1 ? KINDS[kind][1] : undefined}><Input key={inputKey} type="file" accept={accept} onChange={(e) => setFile(e.target.files?.[0] || null)} /></Field>
      <Field label="Title (optional)"><Input value={title} placeholder="Defaults to the file name" onChange={(e) => setTitle(e.target.value)} /></Field>
      <ErrorBox error={error} />
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" busy={busy === "up"} type="submit" disabledReason={!file ? "choose a file first" : false}>Upload</Button>
        {extra}
      </div>
    </form>
  );
}

export default function Requirements() {
  const { project } = useProject();
  const { can } = useMe();
  const { data, reload } = useApi<any[]>(`/projects/${project.id}/requirements`);
  const [text, setText] = useState({ open: false, title: "", text: "" });
  const [view, setView] = useState<any>(null);
  const { busy, run } = useAction();
  const ask = useConfirm();
  const template = () => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([TEMPLATE_CSV], { type: "text/csv" })); a.download = "test-cases-template.csv"; a.click(); };
  return (
    <div className="space-y-4">
      <PageIntro title="Requirements">Optional. Without these the platform tests what it can see on the site. With them it also tests what the site is supposed to do.</PageIntro>
      {can("editor") ? (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Requirements and rules">
            <p className="mb-3 text-sm text-ink-muted">Documents that say what the site <b>should</b> do: requirements, user stories, an API specification. The platform designs tests from them and reports where the site behaves differently.</p>
            <UploadForm kinds={RULE_KINDS} onDone={reload}
              extra={<Button hint="Type or paste requirements instead of uploading a file" type="button" onClick={() => setText({ ...text, open: true })}>Paste text instead</Button>} />
          </Card>
          <Card title="Existing test cases">
            <p className="mb-3 text-sm text-ink-muted">A table of test cases you already have, one per row: test condition, test case, input, expected result. Each row is imported and turned into steps the platform can run.</p>
            <UploadForm kinds={["manual_tests"]} accept=".csv,.json" onDone={reload}
              extra={<Button hint="A CSV file with the right columns and three example rows" type="button" onClick={template}>Download CSV template</Button>} />
          </Card>
        </div>
      ) : <Callout>You have read-only access: you can see the documents, but not add any.</Callout>}
      <Card title={`Uploaded documents (${data?.length ?? 0})`}>
        {!data ? <Spinner /> : (
          <Table head={["Title", "Type", "Status", "Extracted", "Active", "Added", ""]} empty="Nothing uploaded yet.">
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
