import React from "react";

export function AuthCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm rounded-lg border border-line bg-white p-6">
        <div className="mb-5 flex items-center gap-2">
          <span className="grid h-8 w-8 place-items-center rounded bg-brand text-xs font-bold text-white">QA</span>
          <div>
            <div className="font-semibold">QA Automation Platform</div>
            <div className="text-xs text-ink-muted">{title}</div>
          </div>
        </div>
        {children}
      </div>
    </div>
  );
}
