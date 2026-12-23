import { Badge, type BadgeTone } from "@/components/ui";
import type { Availability } from "../types";

/** In the order they read in a filter: most room first. */
export const AVAILABILITY_STATES = [
  "Available",
  "Partially available",
  "Fully allocated",
  "Overloaded",
  "Unknown",
];

const TONES: Record<string, BadgeTone> = {
  Available: "green",
  "Partially available": "green",
  "Fully allocated": "purple",
  Overloaded: "red",
};

export function AvailabilityBadge({
  availability,
}: {
  availability: Availability;
}) {
  return (
    <Badge
      value={availability.state}
      tone={TONES[availability.state] ?? "neutral"}
    />
  );
}

/** Unconfirmed hours are not a number to plan with, so none is shown. */
export const freeHours = (a: Availability) =>
  a.available_hours === null
    ? "Free hours not confirmed"
    : `${a.available_hours}h free in the next 5 workdays`;
