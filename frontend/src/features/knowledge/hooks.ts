import { useEffect, useRef, useState, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { knowledgeSpacesQuery } from "./api";
import type { KnowledgeSpace } from "./types";

/**
 * Whether the section goes above the rest of the administrator panels: as soon as a request
 * waits. It then stays there until the page is left, so deciding the last request does not
 * move the section away from the person reading it.
 */
export function useRequestsFirst(allowed: boolean) {
  const { data } = useQuery({ ...knowledgeSpacesQuery(), enabled: allowed });
  const [first, setFirst] = useState(false);
  if (!first && data?.some((s) => s.recording === "requested")) setFirst(true);
  return first;
}

export type Arrival = {
  /** The address points at the section. */
  linked: boolean;
  /** Changes on every navigation, so following the same link twice arrives twice. */
  visit: string;
};

/** How long an arrival keeps the section in place while the page around it loads. */
const ARRIVING_MS = 10_000;

/**
 * Arriving from a link: focus the section's heading and bring the section into view. Panels
 * above it load late and the section itself can move up (`useRequestsFirst`), so it is put
 * back in place on every such change, until the person does something themselves.
 */
export function useArrival(
  section: RefObject<HTMLElement | null>,
  heading: RefObject<HTMLElement | null>,
  { linked, visit }: Arrival,
) {
  useEffect(() => {
    const el = section.current;
    const page = el?.parentElement;
    if (!linked || !el || !page) return;
    // Not smooth: the place it would glide to is out of date after the next change.
    const place = () =>
      el.scrollIntoView({ block: "start", behavior: "instant" });
    heading.current?.focus({ preventScroll: true });
    place();
    const resized = new ResizeObserver(place);
    resized.observe(page);
    const moved = new MutationObserver(place);
    moved.observe(page, { childList: true });
    const signs = ["wheel", "touchmove", "pointerdown", "keydown"] as const;
    const stop = () => {
      resized.disconnect();
      moved.disconnect();
      clearTimeout(timer);
      for (const s of signs) window.removeEventListener(s, stop);
    };
    const timer = setTimeout(stop, ARRIVING_MS);
    for (const s of signs) window.addEventListener(s, stop, { passive: true });
    return stop;
  }, [linked, visit, section, heading]);
}

/** Focus an element, but only when focus was lost (the button that had it is gone or disabled). */
export function focusIfLost(target: HTMLElement | null) {
  const at = document.activeElement;
  if (!at || at === document.body) target?.focus({ preventScroll: true });
}

/**
 * A row someone decided on leaves its list and takes the keyboard focus with it. Call the
 * returned function with the row's id when the decision is sent; focus then goes to `heading`.
 * This lives in the list because the row and its dialog are gone before they could do it.
 */
export function useFocusAfterDecision(
  spaces: KnowledgeSpace[],
  heading: RefObject<HTMLElement | null>,
) {
  const decided = useRef<number | null>(null);
  useEffect(() => {
    if (
      decided.current === null ||
      spaces.some((s) => s.id === decided.current)
    )
      return;
    decided.current = null;
    focusIfLost(heading.current);
  }, [spaces, heading]);
  return (id: number) => {
    decided.current = id;
  };
}
