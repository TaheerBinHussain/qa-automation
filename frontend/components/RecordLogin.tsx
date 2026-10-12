"use client";
// Record login: a live browser on the platform's server, shown here as images. The user signs in once; clicks,
// scrolling and typing on the image are sent to that browser. Saving keeps the signed-in session and the steps
// (encrypted); runs check the session first and replay the steps when it has expired.
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { Button, Callout, ErrorBox, Field, Input, Select } from "@/components/ui";

const SPECIAL = new Set(["Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"]);

export function RecordLogin({ projectId, envs, onSaved, onClose }: { projectId: string; envs: any[]; onSaved: () => void; onClose: () => void }) {
  const [envId, setEnvId] = useState<string>(envs.find((e) => e.is_default)?.id || envs[0]?.id || "");
  const [startUrl, setStartUrl] = useState("");
  const [rec, setRec] = useState<{ id: string; width: number; height: number } | null>(null);
  const [frame, setFrame] = useState<string | null>(null);
  const [pageUrl, setPageUrl] = useState("");
  const [steps, setSteps] = useState(0);
  const [name, setName] = useState("Recorded login");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const typed = useRef("");
  const flushTimer = useRef<any>(null);
  const live = useRef(true);

  // A dropdown's own option list opens outside the page and is not in the picture: its options are shown here instead.
  const [chooser, setChooser] = useState<{ x: number; y: number; options: { label: string; value: string; disabled: boolean }[] } | null>(null);

  const send = useCallback(async (ev: any) => {
    if (!rec) return;
    try {
      const r: any = await api(`/login-recordings/${rec.id}/input`, { body: ev });
      if (r && r.select) setChooser(r.select);
    } catch (e: any) {
      setError(e.message);
    }
  }, [rec]);

  // Frames: one request at a time, about three per second.
  useEffect(() => {
    if (!rec) return;
    live.current = true;
    let url: string | null = null;
    const loop = async () => {
      while (live.current) {
        try {
          const res = await api<Response>(`/login-recordings/${rec.id}/frame`, { raw: true });
          const next = URL.createObjectURL(await res.blob());
          setFrame(next);
          if (url) URL.revokeObjectURL(url);
          url = next;
          setPageUrl(res.headers.get("X-Page-Url") || "");
          setSteps(+(res.headers.get("X-Steps") || 0));
        } catch (e: any) {
          setError(e.message);
          live.current = false;
          break;
        }
        await new Promise((r) => setTimeout(r, 60));  // the next picture right away: one request at a time keeps the load even
      }
    };
    loop();
    return () => {
      live.current = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [rec]);

  // Closing the window without saving ends the recording on the server.
  useEffect(() => () => {
    if (rec) api(`/login-recordings/${rec.id}`, { method: "DELETE" }).catch(() => {});
  }, [rec]);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      setRec(await api(`/projects/${projectId}/login-recordings`, { body: { environment_id: envId || null, start_url: startUrl || null } }));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  const point = (e: React.MouseEvent<HTMLImageElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    return { x: ((e.clientX - box.left) * (rec!.width)) / box.width, y: ((e.clientY - box.top) * (rec!.height)) / box.height };
  };

  const flushTyped = () => {
    const text = typed.current;
    typed.current = "";
    if (text) send({ type: "type", text });
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.length === 1) {
      e.preventDefault();
      typed.current += e.key;
      clearTimeout(flushTimer.current);
      flushTimer.current = setTimeout(flushTyped, 150);
    } else if (SPECIAL.has(e.key) && e.key !== "Escape") {
      e.preventDefault();
      flushTyped();
      send({ type: "key", key: e.key });
    }
  };

  const [pasteBox, setPasteBox] = useState("");
  const onPaste = (e: React.ClipboardEvent) => {
    const text = e.clipboardData.getData("text");
    if (text) {
      e.preventDefault();
      flushTyped();
      send({ type: "type", text: text.slice(0, 500) });
    }
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      flushTyped();
      await api(`/login-recordings/${rec!.id}/save`, { body: { name } });
      live.current = false;
      setRec(null);
      onSaved();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  if (!rec) {
    return (
      <div className="space-y-3">
        <p className="text-sm">A browser opens on the platform&rsquo;s server and is shown here. Sign in once, exactly as a user would. The platform keeps the
          signed-in session and the steps you took, encrypted. Before every run it checks that the session still works; when it has expired it repeats
          your steps. If that fails too, it asks you to record again. No AI is used for signing in.</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Environment"><Select value={envId} onChange={(e) => setEnvId(e.target.value)}>{envs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}</Select></Field>
          <Field label="Start page (optional)" hint="A web address only. Leave empty to start at the target address. You type the login in the browser window, not here."><Input value={startUrl} onChange={(e) => setStartUrl(e.target.value)} placeholder="https://…/login" /></Field>
        </div>
        <ErrorBox error={error} />
        <div className="flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Cancel</Button><Button hint="Open the site in a browser shown here so you can sign in" variant="primary" busy={busy} onClick={start}>Open browser</Button></div>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 text-xs">
        <Button size="sm" variant="ghost" onClick={() => send({ type: "back" })}>← Back</Button>
        <span className="mono flex-1 truncate rounded bg-surface px-2 py-1">{pageUrl}</span>
        <span className="text-ink-muted">{steps} step(s) recorded</span>
      </div>
      <div tabIndex={0} onKeyDown={onKey} onPaste={onPaste} className="relative rounded border border-line outline-none focus:ring-2 focus:ring-brand" aria-label="Remote browser: click to use it, then type">
        {chooser && <div role="listbox" aria-label="Options of the dropdown you clicked"
          className="absolute z-10 max-h-72 w-72 overflow-y-auto rounded border-2 border-brand bg-white p-1 text-sm shadow-xl"
          style={{ left: `${Math.min(chooser.x / rec.width, 0.7) * 100}%`, top: `${Math.min(chooser.y / rec.height, 0.6) * 100}%` }}>
          <div className="px-2 py-1 text-xs font-medium text-ink-muted">Choose an option</div>
          {chooser.options.map((o, i) => <button key={i} type="button" disabled={o.disabled} role="option" aria-selected={false}
            className="block w-full rounded px-2 py-1 text-left hover:bg-brand-soft disabled:opacity-40"
            onClick={(e) => { e.stopPropagation(); send({ type: "select", x: chooser.x, y: chooser.y, value: o.value }); setChooser(null); }}>
            {o.label || "(empty)"}</button>)}
          <button type="button" className="mt-1 block w-full rounded px-2 py-1 text-left text-ink-muted hover:bg-surface"
            onClick={(e) => { e.stopPropagation(); setChooser(null); }}>Close</button>
        </div>}
        {frame ? <img src={frame} alt="The page in the recording browser" className="block w-full cursor-pointer select-none" draggable={false}
          onClick={(e) => { (e.currentTarget.parentElement as HTMLElement).focus(); flushTyped(); send({ type: "click", ...point(e) }); }}
          onWheel={(e) => send({ type: "scroll", dy: e.deltaY })} /> : <div className="p-8 text-center text-sm text-ink-muted">Opening the page…</div>}
      </div>
      <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (pasteBox) { flushTyped(); send({ type: "type", text: pasteBox.slice(0, 500) }); setPasteBox(""); } }}>
        <Field label="Type or paste text, then Send: it goes into the field you last clicked in the picture">
          <Input value={pasteBox} onChange={(e) => setPasteBox(e.target.value)} placeholder="e.g. a user name or password" autoComplete="off" />
        </Field>
        <Button hint="Type this text into the field you last clicked in the picture" type="submit" size="sm" disabled={!pasteBox}>Send</Button>
      </form>
      <Callout tone="info">Click a field in the picture, then type. When you see a page that only signed-in users see, save. Your typing goes straight to
        the browser on the server; passwords are stored encrypted and never shown again.</Callout>
      <ErrorBox error={error} />
      <div className="flex items-end justify-end gap-2">
        <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" busy={busy} onClick={save}>I am signed in: save login</Button>
      </div>
    </div>
  );
}
