"use client";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useApi } from "@/lib/hooks";
import { Project, ProjectCtx } from "@/components/ProjectContext";
import { cx, ErrorBox, Spinner } from "@/components/ui";

const TABS = [
  ["", "Overview"], ["setup", "Setup & scope"], ["requirements", "Requirements"], ["discovery", "Discovery"],
  ["tests", "Test cases"], ["runs", "Runs"], ["reports", "Reports"], ["settings", "Settings"],
];

export default function ProjectLayout({ children }: { children: React.ReactNode }) {
  const { id } = useParams<{ id: string }>();
  const path = usePathname();
  const { data, error, reload } = useApi<Project>(`/projects/${id}`);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Spinner />;
  const base = `/projects/${id}`;
  return (
    <ProjectCtx.Provider value={{ project: data, reload }}>
      <div className="mb-4">
        <div className="text-xs text-ink-muted"><Link href="/projects" className="hover:underline">Projects</Link> /</div>
        <h1 className="text-xl font-semibold">{data.name}</h1>
      </div>
      <nav className="mb-5 flex gap-1 overflow-x-auto border-b border-line" aria-label="Project sections">
        {TABS.map(([slug, label]) => {
          const href = slug ? `${base}/${slug}` : base;
          const active = slug ? path.startsWith(href) : path === base;
          return (
            <Link key={slug} href={href} className={cx("-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm", active ? "border-brand font-medium text-brand-dark" : "border-transparent text-ink-soft hover:text-ink")}>
              {label}
            </Link>
          );
        })}
      </nav>
      {children}
    </ProjectCtx.Provider>
  );
}
