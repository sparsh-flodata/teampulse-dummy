import { useEffect, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { Activity } from "lucide-react";
import {
  PULSE_ORDER,
  personPulse,
  type PulseLevel,
} from "@/features/workspace/domain";
import type { Person, Work } from "@/features/workspace/types";

const LEGEND: Record<PulseLevel, string> = {
  "late-strong": "2+ deadlines missed",
  late: "1 deadline missed",
  waiting: "Not started",
  moving: "In progress",
  done: "All done",
  none: "No work",
};

/** One task's state, as the hover card shows it. */
type TaskState = "late" | "waiting" | "moving" | "done";
const TASK_ORDER: TaskState[] = ["late", "waiting", "moving", "done"];
const TASK_LABEL: Record<TaskState, string> = {
  done: "Done",
  moving: "In progress",
  waiting: "Not started",
  late: "Late",
};
const MAX_TASKS = 6;
const CARD_WIDTH = 330;

const taskState = (w: Work, today: string): TaskState =>
  w.status === "Completed"
    ? "done"
    : w.due_date && w.due_date < today
      ? "late"
      : w.progress > 0
        ? "moving"
        : "waiting";

const percent = (w: Work) =>
  w.status === "Completed" ? 100 : Math.max(0, Math.min(100, w.progress));

function deadline(w: Work, state: TaskState, today: string) {
  if (state === "done") return "Done";
  if (!w.due_date) return "No deadline";
  const days = Math.round(
    (Date.parse(w.due_date) - Date.parse(today)) / 86_400_000,
  );
  if (days < 0) return -days + "d late";
  return days === 0 ? "Due today" : days + "d left";
}

const initials = (name: string) =>
  name
    .split(" ")
    .map((n) => n[0])
    .slice(0, 2)
    .join("");

type Row = {
  person: Person;
  works: Work[];
  pulse: ReturnType<typeof personPulse>;
};

/** GitHub-contributors-style grid: one circle per person, tinted by pulse. */
export function TeamPulseGrid({
  people,
  work,
  today,
  onOpen,
}: {
  people: Person[];
  work: Work[];
  today: string;
  onOpen: (id: number) => void;
}) {
  const [hover, setHover] = useState<{ id: number; rect: DOMRect } | null>(
    null,
  );
  useEffect(() => {
    if (!hover) return;
    const clear = () => setHover(null);
    window.addEventListener("scroll", clear, true);
    window.addEventListener("resize", clear);
    return () => {
      window.removeEventListener("scroll", clear, true);
      window.removeEventListener("resize", clear);
    };
  }, [hover]);

  const rows: Row[] = people
    .map((person) => {
      const works = work.filter((w) => w.owner_id === person.id);
      return { person, works, pulse: personPulse(works, today) };
    })
    .sort(
      (a, b) =>
        PULSE_ORDER.indexOf(a.pulse.level) -
          PULSE_ORDER.indexOf(b.pulse.level) ||
        b.pulse.missed - a.pulse.missed ||
        a.person.name.localeCompare(b.person.name),
    );
  const counts = Object.fromEntries(
    PULSE_ORDER.map((l) => [l, rows.filter((r) => r.pulse.level === l).length]),
  ) as Record<PulseLevel, number>;
  const hovered = hover && rows.find((r) => r.person.id === hover.id);

  return (
    <section className="panel team-pulse">
      <div className="panel-heading">
        <h2>
          <Activity size={15} />
          Team pulse
          <span className="team-pulse-count">{rows.length}</span>
        </h2>
        <span className="muted">Most behind first · hover for detail</span>
      </div>
      <ul className="team-pulse-legend" aria-label="Legend">
        {PULSE_ORDER.filter((l) => counts[l]).map((l) => (
          <li key={l}>
            <i className={"pulse-swatch pulse-" + l} aria-hidden />
            {LEGEND[l]}
            <strong>{counts[l]}</strong>
          </li>
        ))}
      </ul>
      <div className="team-pulse-grid">
        {rows.map(({ person, pulse }) => {
          const show = (el: HTMLElement) =>
            setHover({ id: person.id, rect: el.getBoundingClientRect() });
          return (
            <button
              key={person.id}
              className={"pulse-dot pulse-" + pulse.level}
              onClick={() => onOpen(person.id)}
              onMouseEnter={(e) => show(e.currentTarget)}
              onFocus={(e) => show(e.currentTarget)}
              onMouseLeave={() => setHover(null)}
              onBlur={() => setHover(null)}
              aria-label={
                person.name +
                ": " +
                LEGEND[pulse.level] +
                (pulse.level === "none"
                  ? ""
                  : ", " +
                    pulse.completed +
                    " of " +
                    (pulse.open + pulse.completed) +
                    " done")
              }
            >
              {initials(person.name)}
            </button>
          );
        })}
      </div>
      {hover &&
        hovered &&
        createPortal(
          <PulseCard row={hovered} today={today} anchor={hover.rect} />,
          document.body,
        )}
    </section>
  );
}

function PulseCard({
  row,
  today,
  anchor,
}: {
  row: Row;
  today: string;
  anchor: DOMRect;
}) {
  const { person, works, pulse } = row;
  const tasks = works
    .map((w) => ({ w, state: taskState(w, today) }))
    .sort(
      (a, b) =>
        TASK_ORDER.indexOf(a.state) - TASK_ORDER.indexOf(b.state) ||
        (a.w.due_date || "9999").localeCompare(b.w.due_date || "9999"),
    );
  const byState = Object.fromEntries(
    TASK_ORDER.map((s) => [s, tasks.filter((t) => t.state === s).length]),
  ) as Record<TaskState, number>;
  const overall = works.length
    ? Math.round(works.reduce((n, w) => n + percent(w), 0) / works.length)
    : 0;

  // Centre under the circle, clamped to the window; open on whichever side
  // has room, and never taller than that side.
  const width = Math.min(CARD_WIDTH, window.innerWidth - 24);
  const left = Math.min(
    Math.max(12, anchor.left + anchor.width / 2 - width / 2),
    window.innerWidth - width - 12,
  );
  const spaceBelow = window.innerHeight - anchor.bottom - 20;
  const spaceAbove = anchor.top - 20;
  const below = spaceBelow >= 380 || spaceBelow >= spaceAbove;
  const style: CSSProperties = below
    ? { left, width, top: anchor.bottom + 8, maxHeight: spaceBelow }
    : {
        left,
        width,
        bottom: window.innerHeight - anchor.top + 8,
        maxHeight: spaceAbove,
      };

  return (
    <div className="pulse-card" role="tooltip" style={style}>
      <div className="pulse-card-head">
        <div>
          <strong>{person.name}</strong>
          <span>{person.title}</span>
        </div>
        <span className={"pulse-card-level pulse-" + pulse.level}>
          {LEGEND[pulse.level]}
        </span>
      </div>
      {works.length === 0 ? (
        <p className="pulse-card-empty">No commitments assigned.</p>
      ) : (
        <>
          <div className="pulse-card-total">
            <strong>{overall}%</strong>
            <span>
              overall complete · {byState.done} of {works.length} tasks done
            </span>
          </div>
          <div className="pulse-stack" aria-hidden>
            {TASK_ORDER.slice()
              .reverse()
              .filter((s) => byState[s])
              .map((s) => (
                <i
                  key={s}
                  className={"task-" + s}
                  style={{ flexGrow: byState[s] }}
                />
              ))}
          </div>
          <ul className="pulse-stack-legend">
            {TASK_ORDER.slice()
              .reverse()
              .filter((s) => byState[s])
              .map((s) => (
                <li key={s}>
                  <i className={"task-" + s} aria-hidden />
                  {TASK_LABEL[s]} <strong>{byState[s]}</strong>
                </li>
              ))}
          </ul>
          <ul className="pulse-tasks">
            {tasks.slice(0, MAX_TASKS).map(({ w, state }) => (
              <li key={w.id}>
                <div className="pulse-task-line">
                  <span className="pulse-task-title">{w.title}</span>
                  <span className={"pulse-task-due due-" + state}>
                    {deadline(w, state, today)}
                  </span>
                </div>
                <div className="pulse-task-bar">
                  <span className="pulse-track">
                    <i
                      className={"task-" + state}
                      style={{ width: percent(w) + "%" }}
                    />
                  </span>
                  <span className="pulse-task-pct">{percent(w)}%</span>
                </div>
              </li>
            ))}
          </ul>
          {tasks.length > MAX_TASKS && (
            <p className="pulse-card-more">
              +{tasks.length - MAX_TASKS} more · click to open profile
            </p>
          )}
        </>
      )}
    </div>
  );
}
