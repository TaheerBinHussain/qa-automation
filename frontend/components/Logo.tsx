import React from "react";

/** The product name shown in the header, on the sign-in page and in the browser tab. Change it here only. */
export const PRODUCT_NAME = "QA Automation";

/** The mark: a page being checked. A tick that ends on the line it has verified. */
export function LogoMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden focusable="false">
      <rect width="32" height="32" rx="7" fill="#0b5c75" />
      <path d="M8 16.5l5 5L24 10.5" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M8 25.5h16" stroke="#9fd0de" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

export function Logo({ size = 28, tagline }: { size?: number; tagline?: string }) {
  return (
    <span className="flex items-center gap-2.5">
      <LogoMark size={size} />
      <span className="leading-tight">
        <span className="block font-semibold tracking-tight text-ink">{PRODUCT_NAME}</span>
        {tagline && <span className="block text-xs text-ink-muted">{tagline}</span>}
      </span>
    </span>
  );
}
