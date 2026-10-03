"use client";
import { usePathname, useRouter } from "next/navigation";
import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, onAuthChange, refreshSession } from "@/lib/api";
import { Spinner } from "./ui";

export type Me = {
  user: { id: string; email: string; full_name: string } | null;
  org: { id: string; name: string; plan: string; retention_days: number };
  role: "owner" | "admin" | "editor" | "viewer";
  memberships: { org_id: string; org_name: string; role: string }[];
};
const RANK = { viewer: 1, editor: 2, admin: 3, owner: 4 };

const Ctx = createContext<{ me: Me | null; reload: () => Promise<void>; can: (r: keyof typeof RANK) => boolean }>({
  me: null, reload: async () => {}, can: () => false,
});
export const useMe = () => useContext(Ctx);

const PUBLIC = ["/login", "/signup"];

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [ready, setReady] = useState(false);
  const router = useRouter();
  const path = usePathname();

  const reload = useCallback(async () => {
    try {
      setMe(await api<Me>("/auth/me"));
    } catch {
      setMe(null);
    }
  }, []);

  useEffect(() => {
    (async () => {
      if (await refreshSession()) await reload();
      setReady(true);
    })();
    return onAuthChange((authed) => {
      if (!authed) setMe(null);
    }) as unknown as () => void;
  }, [reload]);

  useEffect(() => {
    if (!ready) return;
    const isPublic = PUBLIC.includes(path);
    if (!me && !isPublic) router.replace(`/login?next=${encodeURIComponent(path)}`);
    if (me && isPublic) router.replace("/projects");
  }, [ready, me, path, router]);

  const can = useCallback((r: keyof typeof RANK) => !!me && RANK[me.role] >= RANK[r], [me]);

  if (!ready || (!me && !PUBLIC.includes(path))) {
    return <div className="flex min-h-screen items-center justify-center text-ink-muted"><Spinner /></div>;
  }
  return <Ctx.Provider value={{ me, reload, can }}>{children}</Ctx.Provider>;
}
