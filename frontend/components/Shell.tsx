"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import React from "react";
import { logout } from "@/lib/api";
import { useMe } from "./AuthProvider";
import { Logo, LogoMark, PRODUCT_NAME } from "./Logo";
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
      <header className="sticky top-0 z-40 border-b border-line bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center gap-2 px-4 py-3 sm:gap-6">
          <Link href="/projects" aria-label={`${PRODUCT_NAME}, all projects`} className="shrink-0"><span className="sm:hidden"><LogoMark /></span><span className="hidden sm:block"><Logo /></span></Link>
          <nav className="flex gap-1">
            {nav.map((n) => (
              <Link key={n.href} href={n.href} className={cx("rounded px-3 py-1.5 text-sm", path.startsWith(n.href) ? "bg-brand-soft font-medium text-brand-dark" : "text-ink-soft hover:bg-surface")}>
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-3 text-sm">
            <span className="hidden text-right leading-tight md:block"><span className="block text-ink">{me.user?.email || me.org.name}</span><span className="block text-xs text-ink-muted">{me.org.name}, {me.role}</span></span>
            <button className="rounded px-2 py-1 text-ink-soft hover:bg-surface" onClick={async () => { await logout(); router.replace("/login"); }}>Sign out</button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6">{children}</main>
    </div>
  );
}
