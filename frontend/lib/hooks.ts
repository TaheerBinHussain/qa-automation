"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/** Load a resource; optional polling interval (ms) while `pollWhile(data)` is true. */
export function useApi<T = any>(path: string | null, opts: { interval?: number; pollWhile?: (d: T) => boolean } = {}) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!!path);
  const optsRef = useRef(opts);
  optsRef.current = opts;

  const reload = useCallback(async () => {
    if (!path) return;
    try {
      const d = await api<T>(path);
      setData(d);
      setError(null);
      return d;
    } catch (e: any) {
      setError(e.message || "Request failed");
    } finally {
      setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    let timer: any;
    let alive = true;
    const tick = async () => {
      const d = await reload();
      const { interval, pollWhile } = optsRef.current;
      if (alive && interval && d !== undefined && (!pollWhile || pollWhile(d as T))) timer = setTimeout(tick, interval);
    };
    setLoading(true);
    tick();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [reload]);

  return { data, error, loading, reload, setData };
}

export const ACTIVE_JOB = ["PENDING", "QUEUED", "RUNNING", "RETRYING", "CANCELLING"];
export const ACTIVE_RUN = ["queued", "running", "normalizing", "analyzing", "reporting", "cancelling"];

export function fmtDate(v?: string | null) {
  if (!v) return "—";
  return new Date(v).toLocaleString();
}

export function fmtMs(ms?: number) {
  if (!ms) return "—";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`;
}
