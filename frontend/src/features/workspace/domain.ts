import type {
  Dependency,
  DirectoryPerson,
  HealthSummary,
  Person,
  Project,
  Tone,
  Work,
} from "./types";

export const openDependency = (d: Dependency) =>
  !["Verified", "Cancelled"].includes(d.status);

/** UX-only: the person's role can lead a team. The backend enforces every permission. */
export const isManager = (p: Pick<Person, "can_lead">) => p.can_lead;

export function summarizeHealth(works: Work[]): HealthSummary {
  const active = works.filter((w) => w.status !== "Completed");
  const counts = { green: 0, amber: 0, red: 0, neutral: 0 };
  active.forEach((w) => counts[w.tone]++);
  const tone: Tone = counts.red
    ? "red"
    : counts.amber
      ? "amber"
      : counts.neutral || !works.length
        ? "neutral"
        : "green";
  return {
    tone,
    label: {
      green: "On track",
      amber: "Needs review",
      red: "Action needed",
      neutral: "Confirmation needed",
    }[tone],
    counts,
    active: active.length,
    completed: works.length - active.length,
  };
}

/**
 * A person's delivery pulse, for the My team grid. Missed deadlines win over
 * everything else: one is light red, two or more strong red. Otherwise all
 * done is green, any reported progress pale green, nothing started grey.
 */
export type PulseLevel =
  "late-strong" | "late" | "waiting" | "moving" | "done" | "none";

export const PULSE_ORDER: PulseLevel[] = [
  "late-strong",
  "late",
  "waiting",
  "moving",
  "done",
  "none",
];

export function personPulse(works: Work[], today: string) {
  const open = works.filter((w) => w.status !== "Completed");
  const missed = open.filter((w) => w.due_date && w.due_date < today).length;
  const tracked = open.filter((w) => w.progress > 0).length;
  const level: PulseLevel = !works.length
    ? "none"
    : missed >= 2
      ? "late-strong"
      : missed === 1
        ? "late"
        : !open.length
          ? "done"
          : tracked
            ? "moving"
            : "waiting";
  return {
    level,
    open: open.length,
    completed: works.length - open.length,
    missed,
    tracked,
  };
}

export function isProjectParticipant(
  person: Pick<DirectoryPerson, "id" | "team_id" | "active">,
  project?: Project,
) {
  return (
    !!project &&
    person.active &&
    (person.team_id === project.team_id ||
      project.member_ids.includes(person.id))
  );
}
