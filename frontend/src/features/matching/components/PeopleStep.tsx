import { useState } from "react";
import { CircleAlert, Info, Loader2, LockKeyhole, Users } from "lucide-react";
import { Avatar, Badge, Empty, type BadgeTone } from "@/components/ui";
import { MultiFilter } from "@/components/ui/MultiFilter";
import { TabPanel } from "@/components/ui/TabPanel";
import { hasEverywhere } from "@/features/workspace/permissions";
import type { WorkspaceState } from "@/features/workspace/types";
import { NO_FILTERS } from "../api";
import { skillName } from "./NeedsStep";
import type {
  Availability,
  Candidate,
  MatchFilters,
  MatchRole,
  MatchView,
  SkillMatch,
} from "../types";

/** Someone chosen for a role. Kept apart from the list, which filters can shorten. */
export type Picked = {
  role_id: string;
  employee_id: number;
  name: string;
  needs_approval: boolean;
};

const PAGE = 10;
const SCORES = [50, 70, 85];
const MATCH: Record<SkillMatch["match"], { label: string; tone: BadgeTone }> = {
  meets: { label: "meets the level", tone: "green" },
  below: { label: "below the level", tone: "amber" },
  missing: { label: "missing", tone: "red" },
};

const count = (n: number, one: string, many = one + "s") =>
  `${n} ${n === 1 ? one : many}`;

function room(a: Availability) {
  if (!a.confirmed || a.available_hours === null)
    return "not confirmed this week";
  return `${Math.round(a.available_hours * 10) / 10}h free in the next 5 workdays`;
}

const GROUPS = [
  { group: "skill", label: "Skills this project needs" },
  { group: "capability", label: "Capability" },
  { group: "delivery", label: "Delivery" },
];

/** Step 3: who fits each role, best first, with filters. */
export function PeopleStep({
  match,
  state,
  filters,
  onFilters,
  refreshing,
  picks,
  onToggle,
}: {
  match: MatchView;
  state: WorkspaceState;
  filters: MatchFilters;
  onFilters: (filters: MatchFilters) => void;
  /** New results are on their way; the current ones are still shown. */
  refreshing: boolean;
  picks: Picked[];
  onToggle: (role: MatchRole, candidate: Candidate) => void;
}) {
  const [roleId, setRoleId] = useState("");
  const [shown, setShown] = useState(PAGE);
  const role = match.roles.find((r) => r.role_id === roleId) ?? match.roles[0];
  if (!role)
    return (
      <section className="panel">
        <Empty
          title="No roles to match"
          description="Change the needs and add at least one role."
        />
      </section>
    );

  const set = (patch: Partial<MatchFilters>) => {
    onFilters({ ...filters, ...patch });
    setShown(PAGE);
  };
  const need = match.needs.roles.find((r) => r.role_id === role.role_id);
  const groups = GROUPS.map((g) => ({
    ...g,
    factors: match.factors.filter((f) => f.group === g.group),
  })).filter((g) => g.factors.length);
  const factor = match.factors.find((f) => f.key === filters.factor);
  const filtered =
    filters.team_ids.length > 0 || filters.available_only || !!filters.factor;
  const people = role.candidates; // already sorted: by the chosen factor, else by fit
  const teamName = (id: number) =>
    state.teams.find((t) => t.id === id)?.name ?? "";

  return (
    <section className="panel match-panel">
      <div className="panel-heading">
        <div>
          <h2>People who fit</h2>
          <p>
            {factor ? `Strongest in ${factor.label} first.` : "Best fit first."}{" "}
            Availability is shown beside the score and is never part of it.
          </p>
        </div>
        {refreshing && (
          <Loader2 size={16} className="spin" aria-label="Updating the list" />
        )}
      </div>
      {match.roles.length > 1 && (
        <div className="tabs match-tabs" role="group" aria-label="Role">
          {match.roles.map((r) => (
            <button
              key={r.role_id}
              className={r === role ? "active" : ""}
              aria-pressed={r === role}
              onClick={() => {
                setRoleId(r.role_id);
                setShown(PAGE);
              }}
            >
              {r.title}
              <span>
                {picks.filter((p) => p.role_id === r.role_id).length} of{" "}
                {r.people_needed}
              </span>
            </button>
          ))}
        </div>
      )}
      {need && need.skills.length > 0 && (
        <p className="match-needs">
          <strong>
            {role.title}, {count(role.people_needed, "person", "people")}
          </strong>
          {need.skills.map((s) => (
            <span key={s.skill}>
              {skillName(match, s.skill)}, level {s.min_level}
              {s.importance === "preferred" ? " (preferred)" : ""}
            </span>
          ))}
        </p>
      )}
      <div className="table-filters match-filters">
        <MultiFilter
          label="Teams"
          icon={<Users size={14} aria-hidden="true" />}
          options={state.teams.map((t) => ({ id: t.id, label: t.name }))}
          selected={filters.team_ids}
          onChange={(team_ids) => set({ team_ids })}
        />
        <label className="match-check">
          <input
            type="checkbox"
            checked={filters.available_only}
            onChange={(e) => set({ available_only: e.target.checked })}
          />
          Available only
        </label>
        <select
          aria-label="Filter by one skill or factor"
          value={filters.factor}
          onChange={(e) => set({ factor: e.target.value, min_score: null })}
        >
          <option value="">Any skill or factor</option>
          {groups.map((g) => (
            <optgroup key={g.group} label={g.label}>
              {g.factors.map((f) => (
                <option key={f.key} value={f.key}>
                  {f.label}
                </option>
              ))}
            </optgroup>
          ))}
          {!match.factors.some((f) => f.group !== "skill") && (
            <option disabled>
              Rating factors appear once ratings are calculated
            </option>
          )}
        </select>
        {filters.factor && (
          <select
            aria-label="Lowest score"
            value={filters.min_score ?? ""}
            onChange={(e) =>
              set({ min_score: e.target.value ? Number(e.target.value) : null })
            }
          >
            <option value="">Any score</option>
            {SCORES.map((s) => (
              <option key={s} value={s}>
                {s} or higher
              </option>
            ))}
          </select>
        )}
        {filtered && (
          <button className="text-button" onClick={() => set(NO_FILTERS)}>
            Clear filters
          </button>
        )}
      </div>
      {filters.factor && !hasEverywhere(state.permissions, "ratings.view") && (
        <p className="match-note tone-info">
          <Info size={15} aria-hidden="true" />
          This filter covers only people in your reporting line, because single
          scores are private to a person&apos;s own managers.
        </p>
      )}
      <TabPanel tabKey={role.role_id}>
        <p className="match-count" role="status">
          {count(people.length, "person", "people")} for {role.title}
          {filtered ? " with these filters" : ""}
        </p>
        {people.length ? (
          <ul className="match-list">
            {people.slice(0, shown).map((c) => (
              <CandidateRow
                key={c.employee_id}
                candidate={c}
                own={c.employee_id === state.user.id}
                factor={factor?.label}
                nameOf={(key) => skillName(match, key)}
                color={
                  state.directory.find((p) => p.id === c.employee_id)?.color ??
                  ""
                }
                team={teamName(c.team_id)}
                picked={picks.some(
                  (p) =>
                    p.employee_id === c.employee_id &&
                    p.role_id === role.role_id,
                )}
                elsewhere={
                  match.roles.find((r) =>
                    picks.some(
                      (p) =>
                        p.employee_id === c.employee_id &&
                        p.role_id === r.role_id &&
                        r.role_id !== role.role_id,
                    ),
                  )?.title
                }
                onToggle={() => onToggle(role, c)}
              />
            ))}
          </ul>
        ) : (
          <Empty
            title={filtered ? "No one matches these filters" : "No one to show"}
            description={
              filtered
                ? "Clear a filter to see more people."
                : need?.skills.length
                  ? "There are no active people to compare with this role."
                  : "This role lists no skills. Add one under “Change what it needs”."
            }
          />
        )}
        {people.length > shown && (
          <div className="match-more">
            <button
              className="button small"
              onClick={() => setShown(shown + PAGE)}
            >
              Show {Math.min(PAGE, people.length - shown)} more
            </button>
          </div>
        )}
      </TabPanel>
    </section>
  );
}

function CandidateRow({
  candidate: c,
  own,
  factor,
  nameOf,
  color,
  team,
  picked,
  elsewhere,
  onToggle,
}: {
  candidate: Candidate;
  /** The viewer's own row. */
  own: boolean;
  /** The skill or factor the list is filtered by. */
  factor?: string;
  nameOf: (skillKey: string) => string;
  color: string;
  team: string;
  picked: boolean;
  /** The other role this person is already chosen for. */
  elsewhere?: string;
  onToggle: () => void;
}) {
  const hasDetails = !!(c.skills?.length || c.reasons?.length);
  return (
    <li className={"match-person" + (picked ? " is-picked" : "")}>
      <label className="match-who">
        <input
          type="checkbox"
          checked={picked}
          disabled={!!elsewhere}
          onChange={onToggle}
        />
        <Avatar person={{ name: c.name, color }} size={34} />
        <span>
          <strong>{c.name}</strong>
          <small>
            {c.title}
            {team ? `, ${team}` : ""}
          </small>
          {elsewhere && <small>Chosen for {elsewhere}</small>}
        </span>
      </label>
      <div className="match-fit">
        {c.fit_score === null ? (
          <span>
            {own
              ? "Your own score is not shown to you"
              : "Not enough data for a score"}
          </span>
        ) : (
          <>
            <span>
              <strong>{Math.round(c.fit_score)}</strong> of 100 fit
            </span>
            <span className="match-meter" aria-hidden="true">
              <i style={{ width: `${c.fit_score}%` }} />
            </span>
            {c.confidence !== null && (
              <small>Model is {Math.round(c.confidence * 100)}% sure</small>
            )}
            {factor && c.factor_score !== null && (
              <small>
                {factor}: {Math.round(c.factor_score)}
              </small>
            )}
          </>
        )}
      </div>
      <div className="match-room">
        <Badge
          value={c.availability.state}
          tone={
            c.availability.state === "Partially available" ? "amber" : undefined
          }
        />
        <small>
          {room(c.availability)}, on {count(c.availability.projects, "project")}
        </small>
        {c.needs_approval && <Badge value="Needs approval" tone="amber" />}
      </div>
      {hasDetails ? (
        <details className="match-why">
          <summary>Why this score</summary>
          {!!c.skills?.length && (
            <ul className="match-why-skills" aria-label="Skills">
              {c.skills.map((s) => (
                <li key={s.skill}>
                  <span>{nameOf(s.skill)}</span>
                  <Badge
                    value={MATCH[s.match].label}
                    tone={MATCH[s.match].tone}
                    plain
                  />
                  {s.score !== null && <small>{Math.round(s.score)}</small>}
                </li>
              ))}
            </ul>
          )}
          {!!c.reasons?.length && (
            <ul className="match-reasons" aria-label="Reasons">
              {c.reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          )}
        </details>
      ) : (
        <p className="match-why match-private">
          {c.skills === null ? (
            <>
              <LockKeyhole size={12} aria-hidden="true" />
              Skill details are visible only to this person&apos;s own managers.
            </>
          ) : (
            <>
              <CircleAlert size={12} aria-hidden="true" />
              The model gave no details for this score.
            </>
          )}
        </p>
      )}
    </li>
  );
}
