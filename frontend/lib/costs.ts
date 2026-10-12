"use client";
import { useApi } from "./hooks";

/** AI spend, read from the usage records the platform already keeps (one record per AI call, with its cost).
 *  The API returns the newest 1,000 records of the organization, so a total is exact only for a project whose whole
 *  life falls inside that window; otherwise it is a lower bound and `complete` is false. Nothing here is estimated. */
export type AiCosts = {
  ready: boolean;
  /** Start of the window the records cover (ISO date), or null when there are none. */
  since: string | null;
  /** True when the window reaches back as far as the API can show (fewer than 1,000 records in all). */
  everything: boolean;
  total: number;
  project: (id: string, createdAt?: string) => { total: number; calls: number; complete: boolean; lastRun: number | null; lastRunId: string | null };
  run: (id: string) => number | null;
  sinceDate: (iso: string) => number;
};

const LIMIT = 1000;

export function useAiCosts(): AiCosts {
  const { data } = useApi<any[]>(`/usage/records?limit=${LIMIT}`);
  const rows = (data || []).filter((r) => r.kind === "ai_tokens");
  const cost = (r: any) => Number(r.meta?.cost_usd) || 0;
  const since = data && data.length ? data[data.length - 1].created_at : null;
  const everything = !!data && data.length < LIMIT;
  return {
    ready: !!data, since, everything,
    total: rows.reduce((a, r) => a + cost(r), 0),
    project: (id, createdAt) => {
      const mine = rows.filter((r) => r.project_id === id);  // newest first
      const last = mine.find((r) => r.run_id);
      return {
        total: mine.reduce((a, r) => a + cost(r), 0), calls: mine.length,
        complete: everything || (!!since && !!createdAt && createdAt >= since),
        lastRunId: last?.run_id ?? null,
        lastRun: last ? mine.filter((r) => r.run_id === last.run_id).reduce((a, r) => a + cost(r), 0) : null,
      };
    },
    run: (id) => { const mine = rows.filter((r) => r.run_id === id); return mine.length ? mine.reduce((a, r) => a + cost(r), 0) : null; },
    sinceDate: (iso) => rows.filter((r) => r.created_at >= iso).reduce((a, r) => a + cost(r), 0),
  };
}

/** $0.0046 → "$0.005"; small amounts keep enough digits to mean something, and zero is said plainly. */
export function usd(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n === 0) return "$0";
  if (n < 0.01) return `$${n.toFixed(4).replace(/0+$/, "").replace(/\.$/, "")}`;
  const t = n.toFixed(n < 1 ? 3 : 2);
  return `$${n < 1 ? t.replace(/0$/, "") : t}`;  // $0.25, $0.005, $0.349, $12.40
}
