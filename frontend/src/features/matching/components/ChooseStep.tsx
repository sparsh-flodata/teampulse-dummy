import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Clock3,
  Info,
  X,
} from "lucide-react";
import { Badge, FormError, SubmitButton } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import { useWorkspaceNavigation } from "@/features/workspace/navigation";
import { hasEverywhere } from "@/features/workspace/permissions";
import type { WorkspaceState } from "@/features/workspace/types";
import { newProjectSchema, selectPeople, staffingQuery } from "../api";
import type { MatchView } from "../types";
import type { Picked } from "./PeopleStep";

type Target = "new" | "existing";

/** Step 4: the chosen people per role, and the project they join. */
export function ChooseStep({
  match,
  state,
  picks,
  onRemove,
  onDone,
}: {
  match: MatchView;
  state: WorkspaceState;
  picks: Picked[];
  onRemove: (pick: Picked) => void;
  onDone: () => void;
}) {
  // Creating a project outside your own team needs the permission company-wide.
  const teams = hasEverywhere(state.permissions, "projects.create")
    ? state.teams
    : state.teams.filter((t) => t.id === state.user.team_id);
  const [target, setTarget] = useState<Target>("new");
  const [project, setProject] = useState(() => ({
    name: match.title,
    description: match.needs.summary.slice(0, 2000),
    team_id: String(
      (teams.find((t) => t.id === state.user.team_id) ?? teams[0])?.id ?? "",
    ),
  }));
  const [existing, setExisting] = useState("");
  const [error, setError] = useState("");
  const select = useWorkspaceMutation(selectPeople, "Your choice is saved.");
  // Once people were chosen, the match belongs to that project.
  const linked = match.project_id;
  const projectName = (id: number) =>
    state.projects.find((p) => p.id === id)?.name ?? "the project";
  const waiting = picks.filter((p) => p.needs_approval).length;

  const submit = async () => {
    setError("");
    try {
      const chosen = {
        id: match.id,
        picks: picks.map(({ role_id, employee_id }) => ({
          role_id,
          employee_id,
        })),
      };
      if (linked) await select.mutateAsync({ ...chosen, project_id: linked });
      else if (target === "existing") {
        if (!existing) return setError("Choose a project.");
        await select.mutateAsync({ ...chosen, project_id: Number(existing) });
      } else
        await select.mutateAsync({
          ...chosen,
          project: newProjectSchema.parse(project),
        });
      onDone();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <>
      {linked && (
        <Outcome
          projectId={linked}
          projectName={projectName(linked)}
          added={select.data?.added ?? []}
          nameOf={(id) =>
            state.directory.find((p) => p.id === id)?.name ?? "Someone"
          }
        />
      )}
      <section className="panel match-panel">
        <div className="panel-heading">
          <div>
            <h2>{linked ? "Add more people" : "Your choice"}</h2>
            <p>
              {linked
                ? `Tick people above to add them to ${projectName(linked)}.`
                : "Tick people above, then create the project or add them to one you have."}
            </p>
          </div>
        </div>
        <form
          className="form match-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <ul className="match-picks" aria-label="Chosen people per role">
            {match.roles.map((role) => {
              const mine = picks.filter((p) => p.role_id === role.role_id);
              const extra = mine.length - role.people_needed;
              return (
                <li
                  key={role.role_id}
                  className={mine.length && extra >= 0 ? "tone-green" : ""}
                >
                  <div className="match-pick-head">
                    <strong>{role.title}</strong>
                    <span>
                      {mine.length} of {role.people_needed} chosen
                      {extra > 0 ? `, ${extra} more than needed` : ""}
                    </span>
                  </div>
                  {mine.length > 0 && (
                    <div className="match-chips">
                      {mine.map((p) => (
                        <button
                          type="button"
                          className="filter-chip"
                          key={p.employee_id}
                          aria-label={`Remove ${p.name} from ${role.title}`}
                          onClick={() => onRemove(p)}
                        >
                          {p.name}
                          {p.needs_approval && <small>needs approval</small>}
                          <X size={12} aria-hidden="true" />
                        </button>
                      ))}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          {!linked && (
            <>
              <div
                className="segmented"
                role="group"
                aria-label="Which project they join"
              >
                {(
                  [
                    ["new", "New project"],
                    ["existing", "Existing project"],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={target === value ? "active" : ""}
                    aria-pressed={target === value}
                    onClick={() => {
                      setTarget(value);
                      setError("");
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {target === "new" ? (
                <>
                  <div className="form-grid">
                    <label>
                      Project name
                      <input
                        value={project.name}
                        minLength={2}
                        maxLength={120}
                        required
                        onChange={(e) =>
                          setProject({ ...project, name: e.target.value })
                        }
                      />
                    </label>
                    <label>
                      Team
                      <select
                        value={project.team_id}
                        required
                        onChange={(e) =>
                          setProject({ ...project, team_id: e.target.value })
                        }
                      >
                        {teams.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <label>
                    Purpose
                    <textarea
                      value={project.description}
                      maxLength={2000}
                      onChange={(e) =>
                        setProject({ ...project, description: e.target.value })
                      }
                    />
                  </label>
                </>
              ) : (
                <label>
                  Project
                  <select
                    value={existing}
                    required
                    onChange={(e) => setExisting(e.target.value)}
                  >
                    <option value="">Choose a project</option>
                    {state.projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </>
          )}
          {waiting > 0 && (
            <p className="match-note tone-amber">
              <Clock3 size={15} aria-hidden="true" />
              {waiting === 1
                ? "1 person joins only after their own manager approves."
                : `${waiting} people join only after their own managers approve.`}
            </p>
          )}
          <p className="match-note tone-info">
            <Info size={15} aria-hidden="true" />
            The scores are a suggestion. Who joins the project is your decision.
          </p>
          <FormError message={error} icon={<AlertCircle size={16} />} />
          <div className="form-actions">
            <SubmitButton busy={select.isPending} disabled={!picks.length}>
              {linked || target === "existing"
                ? "Add to the project"
                : "Create the project"}
            </SubmitButton>
          </div>
        </form>
      </section>
    </>
  );
}

/** What happened: who joined now, and whose approval the others wait for. */
function Outcome({
  projectId,
  projectName,
  added,
  nameOf,
}: {
  projectId: number;
  projectName: string;
  /** Known only right after choosing. */
  added: number[];
  nameOf: (id: number) => string;
}) {
  const nav = useWorkspaceNavigation();
  const { data } = useQuery(staffingQuery);
  const requests =
    data?.mine.filter(
      (r) => r.project_id === projectId && r.status !== "Cancelled",
    ) ?? [];
  return (
    <section
      className="panel match-panel match-outcome tone-green"
      role="status"
    >
      <div className="panel-heading">
        <div>
          <h2>
            <CheckCircle2 size={16} aria-hidden="true" />
            Staffing {projectName}
          </h2>
          <p>
            {added.length
              ? `Joined now: ${added.map(nameOf).join(", ")}.`
              : requests.some((r) => r.status === "Pending")
                ? "Some people are waiting for approval."
                : "Nobody is waiting for approval."}
          </p>
        </div>
        <button
          className="button small"
          onClick={() => void nav.openProject(projectId)}
        >
          Open project
          <ArrowUpRight size={13} aria-hidden="true" />
        </button>
      </div>
      {requests.length > 0 && (
        <ul className="match-waiting">
          {requests.map((r) => (
            <li key={r.id}>
              <span>
                <strong>{r.employee_name}</strong>
                {r.role_title ? `, ${r.role_title}` : ""}
              </span>
              {r.status === "Pending" ? (
                <Badge
                  value={`Waiting for ${r.approver_name ?? "an administrator"}`}
                  tone="amber"
                />
              ) : (
                <Badge
                  value={r.status}
                  tone={r.status === "Declined" ? "red" : "green"}
                />
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
