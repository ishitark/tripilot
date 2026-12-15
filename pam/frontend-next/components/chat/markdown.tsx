"use client";

import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { linkPlaces } from "@/lib/places";
import { PlaceChip } from "./PlaceViews";
import { apiUrl } from "@/lib/api";

/* Shared markdown styling: chat answers (MarkdownTextPrimitive) and the Trip Canvas. */
type MdProps = { children?: React.ReactNode };

/** "Day 1 — Old Goa" style headings become itinerary day markers. */
function isDayHeading(children: React.ReactNode): boolean {
  const t = React.Children.toArray(children).map((c) => (typeof c === "string" ? c : "")).join("");
  return /^\s*day\s*\d+/i.test(t);
}

function DayHeading({ children }: MdProps) {
  return (
    <div className="mb-2 mt-6 border-t border-neutral-100 pt-5 font-display text-[18px] font-semibold leading-snug tracking-tight text-neutral-900 first:mt-0 first:border-0 first:pt-0 dark:border-white/10 dark:text-neutral-50">
      {children}
    </div>
  );
}

export const mdComponents = {
  p: ({ children }: MdProps) => <p className="mb-3 last:mb-0">{children}</p>,
  strong: ({ children }: MdProps) => (
    <strong className="font-semibold text-neutral-900 dark:text-neutral-50">{children}</strong>
  ),
  ul: ({ children }: MdProps) => <ul className="mb-3 list-disc space-y-1.5 pl-5 marker:text-orange-400">{children}</ul>,
  ol: ({ children }: MdProps) => <ol className="mb-3 list-decimal space-y-1.5 pl-5 marker:text-neutral-400">{children}</ol>,
  a: ({ children, href }: MdProps & { href?: string }) => href?.startsWith("#place=") ? (
    <PlaceChip name={decodeURIComponent(href.slice(7))} />
  ) : (
    <a
      href={href?.startsWith("/api/") ? apiUrl(href) : href}  // backend downloads (/export)
      target="_blank"
      rel="noreferrer"
      className="text-orange-600 underline decoration-orange-200 underline-offset-2 transition hover:decoration-orange-400 dark:text-orange-400 dark:decoration-orange-500/40"
    >
      {children}
    </a>
  ),
  code: ({ children }: MdProps) => (
    <code className="rounded-md bg-neutral-100 px-1.5 py-0.5 font-mono text-[13px] text-neutral-700 dark:bg-white/10 dark:text-neutral-200">
      {children}
    </code>
  ),
  pre: ({ children }: MdProps) => (
    <pre className="mb-3 overflow-x-auto rounded-2xl bg-neutral-950 p-4 text-[13px] text-neutral-100 shadow-sm">{children}</pre>
  ),
  h1: ({ children }: MdProps) => (
    <div className="mb-3 font-display text-[19px] font-bold tracking-tight text-neutral-900 dark:text-neutral-50">{children}</div>
  ),
  h2: ({ children }: MdProps) =>
    isDayHeading(children) ? <DayHeading>{children}</DayHeading> : (
      <div className="mb-2 mt-4 font-display text-[16px] font-semibold text-neutral-900 first:mt-0 dark:text-neutral-50">{children}</div>
    ),
  h3: ({ children }: MdProps) =>
    isDayHeading(children) ? <DayHeading>{children}</DayHeading> : (
      <div className="mb-1.5 mt-3 text-[14px] font-semibold text-neutral-800 first:mt-0 dark:text-neutral-100">{children}</div>
    ),
  em: ({ children }: MdProps) => <em className="text-neutral-500 dark:text-neutral-400">{children}</em>,
  hr: () => <hr className="my-4 border-neutral-100 dark:border-white/10" />,
  table: ({ children }: MdProps) => (
    <div className="mb-3 overflow-x-auto rounded-xl border border-neutral-100 dark:border-white/10">
      <table className="w-full border-collapse text-[13.5px]">{children}</table>
    </div>
  ),
  th: ({ children }: MdProps) => (
    <th className="border-b border-neutral-200 bg-neutral-50 px-3 py-2 text-left text-xs font-semibold uppercase tracking-wider text-neutral-500 dark:border-white/10 dark:bg-white/[0.04] dark:text-neutral-400">
      {children}
    </th>
  ),
  td: ({ children }: MdProps) => (
    <td className="border-b border-neutral-100 px-3 py-2 text-neutral-700 dark:border-white/10 dark:text-neutral-200">{children}</td>
  ),
  blockquote: ({ children }: MdProps) => (
    <blockquote className="mb-3 rounded-r-lg border-l-2 border-orange-300 bg-orange-50/60 py-2 pl-4 pr-3 italic text-neutral-600 dark:bg-orange-500/10 dark:text-neutral-300">
      {children}
    </blockquote>
  ),
};

export const remarkPlugins = [remarkGfm];


/** Plain markdown render (no message context) — used by the Trip Canvas. */
export function Markdown({ text, className = "" }: { text: string; className?: string }) {
  return (
    <div className={`text-[14px] leading-[1.7] text-neutral-800 dark:text-neutral-100 ${className}`}>
      <ReactMarkdown remarkPlugins={remarkPlugins} components={mdComponents}>{linkPlaces(text)}</ReactMarkdown>
    </div>
  );
}
