import type { Usage } from "./types";

export const dayLabel = (iso: string | null) =>
  iso
    ? new Date(iso).toLocaleDateString("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric",
      })
    : "";

export const timeLabel = (iso: string | null) =>
  iso
    ? new Date(iso).toLocaleString("en-IN", {
        day: "numeric",
        month: "short",
        hour: "numeric",
        minute: "2-digit",
      })
    : "";

/** "1 message", "1,280 messages" */
export const plural = (n: number, word: string) =>
  `${n.toLocaleString("en-IN")} ${word}${n === 1 ? "" : "s"}`;

/** 950 → "950", 1 250 → "1.3k", 310 000 → "310k", 2 400 000 → "2.4M". */
export const compact = (n: number) => {
  const scaled = (v: number, unit: string) =>
    (v < 10 ? v.toFixed(1).replace(/\.0$/, "") : Math.round(v).toString()) +
    unit;
  if (n < 1000) return String(n);
  if (n < 1_000_000) return scaled(n / 1000, "k");
  return scaled(n / 1_000_000, "M");
};

/** "124 calls · 310k tokens in · 42k out" */
export const usageLine = (u: Usage) =>
  `${plural(u.calls, "call")} · ${compact(u.tokens_in)} tokens in · ${compact(u.tokens_out)} out`;
