"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import React from "react";
import { logout } from "@/lib/api";
import { useMe } from "./AuthProvider";
import { cx } from "./ui";

export function Shell({ children }: { children: React.ReactNode }) {
  const { me } = useMe();
  const path = usePathname();
  const router = useRouter();
  if (!me) return <>{children}</>;
  const nav = [
    { href: "/projects", label: "Projects" },
    { href: "/settings", label: "Organization" },
  ];
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-40 border-b border-line bg-white">
        <div className="mx-auto flex max-w-7xl items-center gap-6 px-4 py-3">
          <Link href="/projects" className="flex items-center gap-2 font-semibold">
            <span className="grid h-7 w-7 place-items-center rounded bg-brand text-xs font-bold text-white">QA</span>
            <span className="hidden sm:inline">QA Automation</span>
          </Link>
          <nav className="flex gap-1">
            {nav.map((n) => (
              <Link key={n.href} href={n.href} className={cx("rounded px-3 py-1.5 text-sm", path.startsWith(n.href) ? "bg-brand-soft text-brand-dark" : "text-ink-soft hover:bg-surface")}>
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm">
            <span className="hidden text-ink-muted md:inline">{me.org.name} · {me.user?.email} · {me.role}</span>
            <button className="rounded px-2 py-1 text-ink-soft hover:bg-surface" onClick={async () => { await logout(); router.replace("/login"); }}>Sign out</button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6">{children}</main>
    </div>
  );
}
