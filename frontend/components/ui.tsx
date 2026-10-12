"use client";
import React, { createContext, useCallback, useContext, useEffect, useState } from "react";

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(" ");
}

type BtnProps = React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "danger" | "ghost"; busy?: boolean; size?: "sm" | "md";
  /** What the button does (shown on hover and to screen readers). */
  hint?: string;
  /** Why the button is disabled; shown on hover so users know what to do next. */
  disabledReason?: string | false | null;
};
export function Button({ variant = "secondary", busy, size = "md", className, children, disabled, hint, disabledReason, title, ...rest }: BtnProps) {
  const isDisabled = !!(disabled || busy || disabledReason);
  const tip = (disabledReason && typeof disabledReason === "string" ? `Unavailable: ${disabledReason}` : undefined) || hint || title;
  const styles = {
    primary: "bg-brand text-white hover:bg-brand-dark border-brand",
    secondary: "bg-white text-ink border-line hover:bg-surface",
    danger: "bg-white text-critical border-critical/40 hover:bg-red-50",
    ghost: "bg-transparent border-transparent text-ink-soft hover:bg-surface",
  }[variant];
  const button = (
    <button
      className={cx("inline-flex items-center gap-2 rounded-md border font-medium transition disabled:opacity-50 disabled:cursor-not-allowed",
        size === "sm" ? "px-2.5 py-1 text-xs" : "px-3.5 py-2 text-sm", styles, className)}
      disabled={isDisabled}
      aria-label={typeof children === "string" ? undefined : tip}
      aria-description={typeof children === "string" ? tip : undefined}
      {...rest}
    >
      {busy && <Spinner small />}
      {children}
    </button>
  );
  if (!tip) return button;
  return <Tip text={tip}>{button}</Tip>;
}

/** Shows `text` under its child at once, on hover and on keyboard focus, and keeps it inside the window. */
function Tip({ text, children }: { text: string; children: React.ReactNode }) {
  const [side, setSide] = useState<"center" | "left" | "right">("center");
  const place = (e: React.SyntheticEvent<HTMLSpanElement>) => {
    const r = e.currentTarget.getBoundingClientRect(), mid = r.left + r.width / 2;
    setSide(mid > window.innerWidth - 160 ? "right" : mid < 160 ? "left" : "center");
  };
  return (
    <span className="group/tip relative inline-flex" onMouseEnter={place} onFocus={place}>
      {children}
      <span role="tooltip" className={cx("pointer-events-none absolute top-full z-50 mt-1.5 hidden w-max max-w-[18rem] rounded-md bg-ink px-2.5 py-1.5 text-left text-xs font-normal leading-snug text-white shadow-lg",
        "group-hover/tip:block group-focus-within/tip:block", side === "center" ? "left-1/2 -translate-x-1/2" : side === "right" ? "right-0" : "left-0")}>
        {text}
      </span>
    </span>
  );
}

export function Spinner({ small }: { small?: boolean }) {
  return <span aria-hidden className={cx("inline-block animate-spin rounded-full border-2 border-current border-t-transparent", small ? "h-3 w-3" : "h-5 w-5")} />;
}

export function Card({ title, actions, children, className }: { title?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={cx("rounded-lg border border-line bg-white", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <h2 className="text-[15px] font-semibold">{title}</h2>
          <div className="flex flex-wrap gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function Field({ label, hint, children }: { label: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-ink-soft">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-ink-muted">{hint}</span>}
    </label>
  );
}

const inputCls = "w-full rounded-md border border-line bg-white px-3 py-2 text-sm focus:border-brand focus:outline-none";
export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(function Input(p, ref) {
  return <input ref={ref} {...p} className={cx(inputCls, p.className)} />;
});
export function Textarea(p: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea {...p} className={cx(inputCls, p.className)} />;
}
export function Select(p: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...p} className={cx(inputCls, p.className)} />;
}
export function Check({ label, checked, onChange, hint }: { label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string }) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" className="mt-0.5" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>
        {label}
        {hint && <span className="block text-xs text-ink-muted">{hint}</span>}
      </span>
    </label>
  );
}

const TONES: Record<string, string> = {
  good: "bg-green-50 text-green-800 border-green-200",
  bad: "bg-red-50 text-red-800 border-red-200",
  warn: "bg-amber-50 text-amber-900 border-amber-200",
  info: "bg-brand-soft text-brand-dark border-brand/20",
  ai: "bg-violet-50 text-violet-800 border-violet-200",
  neutral: "bg-surface text-ink-soft border-line",
};
export function Badge({ tone = "neutral", children, title }: { tone?: keyof typeof TONES | string; children: React.ReactNode; title?: string }) {
  return <span title={title} className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded border px-1.5 py-0.5 text-[11px] font-medium", TONES[tone] || TONES.neutral)}>{children}</span>;
}

const STATUS_TONE: Record<string, [string, string]> = {
  PASSED: ["good", "✓"], passed: ["good", "✓"], completed: ["good", "✓"], SUCCEEDED: ["good", "✓"], approved: ["good", "✓"], ready: ["good", "✓"], processed: ["good", "✓"],
  FAILED: ["bad", "✕"], failed: ["bad", "✕"], rejected: ["bad", "✕"],
  BLOCKED: ["warn", "!"], blocked: ["warn", "!"], partial: ["warn", "!"], RETRYING: ["warn", "↻"], cancelling: ["warn", "…"], CANCELLING: ["warn", "…"],
  SKIPPED: ["neutral", "–"], skipped: ["neutral", "–"], ENVIRONMENT: ["neutral", "≈"], cancelled: ["neutral", "–"], CANCELLED: ["neutral", "–"], draft: ["neutral", "✎"],
  running: ["info", "▶"], RUNNING: ["info", "▶"], queued: ["info", "…"], QUEUED: ["info", "…"], PENDING: ["info", "…"], executing: ["info", "▶"],
  normalizing: ["info", "▶"], analyzing: ["info", "▶"], reporting: ["info", "▶"], generating: ["info", "▶"],
};
/** Status is always icon + label, never color alone. */
export function StatusBadge({ status }: { status: string }) {
  const [tone, icon] = STATUS_TONE[status] || ["neutral", "•"];
  return <Badge tone={tone}><span aria-hidden>{icon}</span>{status}</Badge>;
}

const SEV: Record<string, string> = { Critical: "bg-critical text-white border-critical", High: "bg-serious text-white border-serious", Medium: "bg-amber-100 text-ink border-amber-300", Low: "bg-surface text-ink-soft border-line" };
export function SeverityBadge({ severity }: { severity: string }) {
  if (!severity) return null;
  return <span className={cx("rounded border px-1.5 py-0.5 text-[11px] font-semibold", SEV[severity])}>{severity}</span>;
}

export function Progress({ value, label }: { value: number; label?: string }) {
  const v = Math.max(0, Math.min(100, value));
  return (
    <div>
      <div className="h-2 w-full overflow-hidden rounded bg-line" role="progressbar" aria-valuenow={v} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded bg-brand transition-all" style={{ width: `${v}%` }} />
      </div>
      {label && <div className="mt-1 text-xs text-ink-muted">{label}</div>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-line bg-white px-6 py-10 text-center">
      <div className="font-medium">{title}</div>
      {children && <div className="mt-2 text-sm text-ink-muted">{children}</div>}
    </div>
  );
}

export function ErrorBox({ error }: { error?: string | null }) {
  if (!error) return null;
  return <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>;
}

export function Modal({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: React.ReactNode; wide?: boolean }) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/30 p-4" onMouseDown={onClose}>
      <div role="dialog" aria-modal aria-label={title} className={cx("mt-10 w-full rounded-lg bg-white shadow-xl", wide ? "max-w-4xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <h3 className="font-semibold">{title}</h3>
          <button aria-label="Close" className="text-ink-muted hover:text-ink" onClick={onClose}>✕</button>
        </div>
        <div className="p-4">{children}</div>
      </div>
    </div>
  );
}

export function Json({ value, maxHeight = 360 }: { value: unknown; maxHeight?: number }) {
  return <pre className="mono overflow-auto rounded-md bg-surface p-3 text-xs" style={{ maxHeight }}>{JSON.stringify(value, null, 2)}</pre>;
}

export function Stat({ label, value, sub, icon }: { label: string; value: React.ReactNode; sub?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-line bg-white px-4 py-3">
      <div className="flex items-center gap-1.5 text-[13px] text-ink-muted">{icon}{label}</div>
      <div className="mt-1 text-[26px] font-semibold leading-tight tabular-nums tracking-tight">{value}</div>
      {sub && <div className="text-xs text-ink-muted">{sub}</div>}
    </div>
  );
}

export function Table({ head, children, empty }: { head: React.ReactNode[]; children: React.ReactNode; empty?: string }) {
  const hasRows = React.Children.count(children) > 0;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-line text-left text-[13px] text-ink-muted">
            {head.map((h, i) => <th key={i} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
      {!hasRows && <div className="py-6 text-center text-sm text-ink-muted">{empty || "Nothing here yet."}</div>}
    </div>
  );
}

// ---- toasts ----
type Toast = { id: number; text: string; tone: "good" | "bad" | "info" };
const ToastCtx = createContext<(text: string, tone?: Toast["tone"]) => void>(() => {});
export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const push = useCallback((text: string, tone: Toast["tone"] = "info") => {
    const id = Date.now() + Math.random();
    setItems((x) => [...x, { id, text, tone }]);
    setTimeout(() => setItems((x) => x.filter((t) => t.id !== id)), 5000);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="fixed bottom-4 right-4 z-[60] flex max-w-sm flex-col gap-2" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={cx("rounded-md border px-3 py-2 text-sm shadow", TONES[t.tone === "bad" ? "bad" : t.tone === "good" ? "good" : "info"])}>{t.text}</div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}
export const useToast = () => useContext(ToastCtx);

/** Wrap an async action with busy state + error toast. */
export function useAction() {
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);
  const run = useCallback(async <T,>(key: string, fn: () => Promise<T>, success?: string): Promise<T | undefined> => {
    setBusy(key);
    try {
      const r = await fn();
      if (success) toast(success, "good");
      return r;
    } catch (e: any) {
      toast(e.message || "Action failed", "bad");
    } finally {
      setBusy(null);
    }
  }, [toast]);
  return { busy, run };
}

/** Small "i" help tip with an explanation on hover/focus. */
export function Help({ text, className }: { text: string; className?: string }) {
  return (
    <span className={cx("group relative inline-flex align-middle", className)}>
      <span tabIndex={0} aria-label={text} className="ml-1 grid h-4 w-4 cursor-help place-items-center rounded-full border border-line text-[10px] font-semibold text-ink-muted hover:border-brand hover:text-brand focus:border-brand">i</span>
      <span role="tooltip" className="pointer-events-none absolute left-1/2 top-5 z-50 hidden w-64 max-w-[70vw] -translate-x-1/2 rounded-md bg-ink px-2.5 py-1.5 text-xs font-normal normal-case leading-snug tracking-normal text-white shadow-lg group-hover:block group-focus-within:block">{text}</span>
    </span>
  );
}

/** Page heading with a one-line explanation of what the page is for. */
export function PageIntro({ title, children, actions }: { title: string; children?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div className="max-w-3xl">
        <h2 className="text-lg font-semibold">{title}</h2>
        {children && <p className="mt-0.5 text-sm text-ink-muted">{children}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

/** Callout used for guidance, warnings and next steps. */
export function Callout({ tone = "info", title, children, action }: { tone?: "info" | "warn" | "good" | "bad"; title?: string; children: React.ReactNode; action?: React.ReactNode }) {
  const styles = { info: "border-brand/20 bg-brand-soft text-brand-dark", warn: "border-amber-200 bg-amber-50 text-amber-900",
                   good: "border-green-200 bg-green-50 text-green-900", bad: "border-red-200 bg-red-50 text-red-900" }[tone];
  const icon = { info: "ℹ", warn: "!", good: "✓", bad: "✕" }[tone];
  return (
    <div className={cx("flex flex-wrap items-start gap-3 rounded-md border px-3 py-2 text-sm", styles)} role={tone === "bad" ? "alert" : "note"}>
      <span aria-hidden className="font-bold">{icon}</span>
      <div className="min-w-0 flex-1">{title && <div className="font-semibold">{title}</div>}{children}</div>
      {action}
    </div>
  );
}

/** A section that stays closed until asked for: a one-line summary with a count, details behind it. */
export function Disclosure({ title, count, tone = "neutral", hint, defaultOpen = false, open, onToggle, children, className }: {
  title: React.ReactNode; count?: number | string; tone?: "neutral" | "warn" | "bad" | "good" | "info" | "ai"; hint?: React.ReactNode;
  defaultOpen?: boolean; open?: boolean; onToggle?: (open: boolean) => void; children: React.ReactNode; className?: string }) {
  const [own, setOwn] = useState(defaultOpen);
  const isOpen = open ?? own;
  const toggle = () => { setOwn(!isOpen); onToggle?.(!isOpen); };
  return (
    <div className={cx("rounded-md border border-line bg-white", className)}>
      <button type="button" aria-expanded={isOpen} onClick={toggle}
        className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-surface">
        <span aria-hidden className={cx("inline-block w-3 text-ink-muted transition-transform", isOpen && "rotate-90")}>›</span>
        <span className="font-medium">{title}</span>
        {count !== undefined && <Badge tone={tone}>{count}</Badge>}
        {hint && <span className="ml-auto truncate text-xs text-ink-muted">{hint}</span>}
      </button>
      {isOpen && <div className="border-t border-line px-3 py-3">{children}</div>}
    </div>
  );
}

/** A "More" button that opens a short list of secondary actions. */
export function Menu({ label = "More", items }: { label?: string; items: ({ label: string; hint?: string; onClick: () => void; danger?: boolean; busy?: boolean } | false | null | undefined)[] }) {
  const [open, setOpen] = useState(false);
  const ref = React.useRef<HTMLDivElement>(null);
  const list = items.filter(Boolean) as { label: string; hint?: string; onClick: () => void; danger?: boolean; busy?: boolean }[];
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", away); window.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); window.removeEventListener("keydown", esc); };
  }, [open]);
  if (!list.length) return null;
  return (
    <div ref={ref} className="relative">
      <Button aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>{label} <span aria-hidden className="text-ink-muted">▾</span></Button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1 w-72 rounded-md border border-line bg-white py-1 shadow-lg">
          {list.map((it) => (
            <button key={it.label} role="menuitem" disabled={it.busy} onClick={() => { setOpen(false); it.onClick(); }}
              className={cx("block w-full px-3 py-2 text-left text-sm hover:bg-surface disabled:opacity-50", it.danger && "text-critical")}>
              <span className="font-medium">{it.label}</span>
              {it.hint && <span className="block text-xs text-ink-muted">{it.hint}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Asks before something that cannot be undone or that starts work on the tested site. */
export function Confirm({ open, title, children, confirmLabel, danger, busy, onConfirm, onClose }: {
  open: boolean; title: string; children?: React.ReactNode; confirmLabel: string; danger?: boolean; busy?: boolean; onConfirm: () => void; onClose: () => void }) {
  return (
    <Modal open={open} onClose={onClose} title={title}>
      {children && <div className="text-sm text-ink-soft">{children}</div>}
      <div className="mt-4 flex justify-end gap-2">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant={danger ? "danger" : "primary"} busy={busy} onClick={onConfirm}>{confirmLabel}</Button>
      </div>
    </Modal>
  );
}

type Ask = { title: string; body?: React.ReactNode; confirmLabel?: string; danger?: boolean };
const ConfirmCtx = createContext<(a: Ask) => Promise<boolean>>(async () => false);
/** One confirmation dialog for the whole app: `if (await ask({ title, body, confirmLabel })) …`. */
export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  const [st, setSt] = useState<(Ask & { resolve: (v: boolean) => void }) | null>(null);
  const ask = useCallback((a: Ask) => new Promise<boolean>((resolve) => setSt({ ...a, resolve })), []);
  const done = (v: boolean) => { st?.resolve(v); setSt(null); };
  return (
    <ConfirmCtx.Provider value={ask}>
      {children}
      <Confirm open={!!st} title={st?.title || ""} confirmLabel={st?.confirmLabel || "Confirm"} danger={st?.danger ?? true}
        onConfirm={() => done(true)} onClose={() => done(false)}>{st?.body}</Confirm>
    </ConfirmCtx.Provider>
  );
}
export const useConfirm = () => useContext(ConfirmCtx);

/** A whole section kept shut behind a named button ("Show activity log"). Its content is only loaded once opened. */
export function Folded({ title, about, showLabel, hideLabel, children }: { title: string; about?: React.ReactNode; showLabel: string; hideLabel: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="rounded-lg border border-line bg-white">
      <div className="flex flex-wrap items-center gap-3 px-4 py-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-[15px] font-semibold">{title}</h2>
          {about && <p className="text-sm text-ink-muted">{about}</p>}
        </div>
        <Button aria-expanded={open} onClick={() => setOpen(!open)}>{open ? hideLabel : showLabel}</Button>
      </div>
      {open && <div className="border-t border-line p-4">{children}</div>}
    </section>
  );
}
