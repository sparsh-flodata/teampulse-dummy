import { useState } from "react";
import { ArrowUpRight, CircleDot, LayoutGrid, ShieldCheck } from "lucide-react";
import { Avatar, Empty, Badge, healthTone } from "@/components/ui";
import { summarizeHealth } from "@/features/workspace/domain";
import { useWorkspace } from "@/features/workspace/hooks";
import { useWorkspaceNavigation } from "@/features/workspace/navigation";
import { HealthSignal } from "./HealthSignal";
import { TeamPulseGrid } from "./TeamPulseGrid";

type TeamView = "cards" | "pulse";
const VIEW_KEY = "teampulse.myTeamView";

function savedView(): TeamView {
  try {
    return localStorage.getItem(VIEW_KEY) === "pulse" ? "pulse" : "cards";
  } catch {
    return "cards";
  }
}

export function MyTeamPage() {
  const state = useWorkspace();
  const nav = useWorkspaceNavigation();
  const [direct, setDirect] = useState(false);
  const [view, setViewState] = useState<TeamView>(savedView);
  const setView = (v: TeamView) => {
    setViewState(v);
    try {
      localStorage.setItem(VIEW_KEY, v);
    } catch {
      /* per-browser convenience only */
    }
  };
  const people = state.employees.filter(
    (p) =>
      p.active &&
      state.report_ids.includes(p.id) &&
      (!direct || p.manager_id === state.user.id),
  );
  const health = summarizeHealth(
    state.work.filter((w) => people.some((p) => p.id === w.owner_id)),
  );
  return (
    <>
      <div className="team-page-summary">
        <HealthSignal health={health} />
        <div className="team-summary-number">
          <strong>{people.length}</strong>
          <span>{direct ? "direct reports" : "direct & indirect reports"}</span>
        </div>
      </div>
      <div className="section-toolbar">
        <div className="team-toolbar-controls">
          <div className="segmented">
            <button
              className={!direct ? "active" : ""}
              onClick={() => setDirect(false)}
            >
              All reports
            </button>
            <button
              className={direct ? "active" : ""}
              onClick={() => setDirect(true)}
            >
              Direct reports
            </button>
          </div>
          <div className="segmented" aria-label="View">
            <button
              className={view === "cards" ? "active" : ""}
              aria-pressed={view === "cards"}
              onClick={() => setView("cards")}
            >
              <LayoutGrid size={13} />
              Cards
            </button>
            <button
              className={view === "pulse" ? "active" : ""}
              aria-pressed={view === "pulse"}
              onClick={() => setView("pulse")}
            >
              <CircleDot size={13} />
              Pulse
            </button>
          </div>
        </div>
        <span className="muted">
          <ShieldCheck size={14} />
          Your own work remains in My workspace.
        </span>
      </div>
      {view === "pulse" && people.length > 0 && (
        <TeamPulseGrid
          people={people}
          work={state.work}
          today={state.today}
          onOpen={nav.openProfile}
        />
      )}
      {view === "cards" && (
        <div className="report-card-grid">
          {people.map((p) => {
            const works = state.work.filter((w) => w.owner_id === p.id),
              personHealth = summarizeHealth(works);
            return (
              <button
                className={"report-card tone-" + personHealth.tone}
                key={p.id}
                onClick={() => nav.openProfile(p.id)}
              >
                <div className="split">
                  <Avatar person={p} size={43} />
                  <Badge
                    value={personHealth.label}
                    tone={healthTone(personHealth.tone)}
                  />
                </div>
                <h3>{p.name}</h3>
                <p>{p.title}</p>
                <div className="report-card-work">
                  <strong>
                    {works.filter((w) => w.status !== "Completed").length}
                  </strong>{" "}
                  active commitments <span>·</span>{" "}
                  {p.capacity.available === null
                    ? "Capacity unconfirmed"
                    : p.capacity.available + "h available"}
                </div>
                <div className="report-card-footer">
                  <span>
                    {state.directory.find((d) => d.id === p.id)?.manager_id ===
                    state.user.id
                      ? "Direct report"
                      : "Reports to " +
                        state.directory
                          .find((d) => d.id === p.manager_id)
                          ?.name.split(" ")[0]}
                  </span>
                  <span>
                    Open profile
                    <ArrowUpRight size={14} />
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      )}
      {!people.length && (
        <Empty
          title="No reports in this view"
          description="Reporting relationships can be managed in Organization by your workspace administrator."
        />
      )}
    </>
  );
}
