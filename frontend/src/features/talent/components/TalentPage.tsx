import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  FlaskConical,
  Loader2,
  RefreshCw,
  Search,
  TriangleAlert,
  Users,
} from "lucide-react";
import { Avatar, Badge, Empty, FormError } from "@/components/ui";
import { MultiFilter } from "@/components/ui/MultiFilter";
import { errorMessage } from "@/lib/forms";
import { useWorkspace } from "@/features/workspace/hooks";
import {
  useWorkspaceNavigation,
  useWorkspaceSearch,
} from "@/features/workspace/navigation";
import { beyondOwn } from "@/features/workspace/permissions";
import { levelLabel, refreshTalent, talentQuery } from "../api";
import {
  factorOf,
  skillKinds,
  skillOf,
  sortPeople,
  topSkills,
  validSort,
  type SortKey,
} from "../sort";
import type { TalentPool, TalentRow } from "../types";
import {
  AVAILABILITY_STATES,
  AvailabilityBadge,
  freeHours,
} from "./AvailabilityBadge";
import { PersonTalentDialog } from "./PersonTalentDialog";
import { confidenceLabel, Score } from "./Score";
import { dateTime } from "./labels";

export type TalentSearch = {
  availability?: string;
  sort?: string;
  person?: number;
  q?: string;
  teams?: number[];
};

const TOP = 3;

/** The factor or skill the list is sorted by, shown on every row so the order explains itself. */
function SortedBy({
  row,
  sort,
  pool,
}: {
  row: TalentRow;
  sort: SortKey;
  pool: TalentPool;
}) {
  if (sort.startsWith("factor:")) {
    const key = sort.slice(7);
    const factor = factorOf(row, key);
    const label = pool.factors.find((f) => f.key === key)?.label ?? key;
    return (
      <div className="talent-cell">
        <small>{label}</small>
        <Score
          label={label}
          value={factor?.enough_data ? factor.score : null}
          empty={
            factor?.group === "delivery" && !factor.enough_data
              ? "Not enough data"
              : "Not scored"
          }
        />
      </div>
    );
  }
  const skill = skillOf(row, sort.slice(6));
  return (
    <div className="talent-cell">
      <small>{skill?.name ?? "This skill"}</small>
      {skill ? (
        <>
          <Score label={skill.name} value={skill.score} />
          <small>{levelLabel(skill.level)}</small>
        </>
      ) : (
        <span className="score is-empty">Not listed</span>
      )}
    </div>
  );
}

function PersonRow({
  row,
  sort,
  pool,
  team,
  color,
  onOpen,
}: {
  row: TalentRow;
  sort: SortKey;
  pool: TalentPool;
  team: string;
  color: string;
  onOpen: () => void;
}) {
  const { rating, availability: a } = row;
  const skills = topSkills(row);
  const detail = sort.includes(":");
  return (
    <li
      className={
        "talent-row" +
        (detail ? " has-detail" : "") +
        (a.state === "Overloaded" ? " tone-red" : "")
      }
    >
      <div className="talent-person">
        <Avatar person={{ name: row.name, color }} size={34} />
        <div>
          <button
            className="talent-open"
            aria-haspopup="dialog"
            onClick={onOpen}
          >
            {row.name}
          </button>
          <small>{[row.title, team].filter(Boolean).join(" · ")}</small>
        </div>
      </div>
      <div className="talent-cell">
        <small>Overall rating</small>
        <Score
          label="Overall rating"
          value={rating?.overall ?? null}
          empty="Not rated"
        />
        {rating && (
          <small className="talent-confidence">
            {confidenceLabel(rating.confidence)}
            {rating.limited && (
              <Badge value="Limited data" tone="neutral" plain />
            )}
          </small>
        )}
        {rating?.outdated && (
          <small className="talent-old">From {dateTime(rating.rated_at)}</small>
        )}
      </div>
      {detail && <SortedBy row={row} sort={sort} pool={pool} />}
      <div className="talent-cell">
        <small>Availability</small>
        <AvailabilityBadge availability={a} />
        <small>{freeHours(a)}</small>
      </div>
      <div className="talent-cell">
        <small>Projects</small>
        <strong>{a.projects}</strong>
        <small>
          {a.open_tasks} open {a.open_tasks === 1 ? "task" : "tasks"}
        </small>
      </div>
      <div className="talent-cell talent-top">
        <small>Top skills</small>
        {skills.length ? (
          <div className="skill-tags">
            {skills.slice(0, TOP).map((s) => (
              <span key={s.skill_id}>{s.name}</span>
            ))}
            {skills.length > TOP && <span>+{skills.length - TOP}</span>}
          </div>
        ) : (
          <span className="score is-empty">None listed</span>
        )}
      </div>
    </li>
  );
}

export function TalentPage(props: {
  availability?: string;
  sort?: string;
  person?: number;
  onSearch: (patch: TalentSearch) => void;
}) {
  const state = useWorkspace();
  if (!beyondOwn(state.permissions, "ratings.view"))
    return (
      <section className="panel">
        <Empty
          title="The talent pool is for managers"
          description="It opens for people whose role lets them see ratings of their reports. Your own skills are on your profile."
        />
      </section>
    );
  return <Pool {...props} />;
}

function Pool({
  availability,
  sort: wanted,
  person,
  onSearch,
}: Parameters<typeof TalentPage>[0]) {
  const state = useWorkspace();
  const nav = useWorkspaceNavigation();
  const { q = "", teams = [] } = useWorkspaceSearch();
  const { data, error, isPending, refetch } = useQuery(talentQuery);
  const queryClient = useQueryClient();
  const refresh = useMutation({
    mutationFn: () => refreshTalent(),
    onSuccess: (fresh) => queryClient.setQueryData(talentQuery.queryKey, fresh),
  });
  const teamName = (id: number) =>
    state.teams.find((t) => t.id === id)?.name ?? "";

  if (isPending)
    return (
      <section className="panel">
        <p className="talent-loading" role="status">
          <Loader2 size={18} className="spin" />
          Rating your people. The first time can take a minute.
        </p>
      </section>
    );
  if (!data)
    return (
      <section className="panel">
        <Empty
          title="The talent pool could not be loaded"
          description={errorMessage(error)}
          action={
            <button className="button" onClick={() => void refetch()}>
              <RefreshCw size={14} />
              Try again
            </button>
          }
        />
      </section>
    );

  const { factors, model } = data;
  // The API lists the viewer too, without a rating unless their role shows them their own.
  const people = data.people.filter(
    (p) => p.employee_id !== state.user.id || p.rating,
  );
  const outdated = people.filter((p) => p.rating?.outdated).length;
  const skills = skillKinds(people);
  const sort = validSort(wanted, factors, skills);
  const needle = q.trim().toLowerCase();
  const shown = sortPeople(
    people.filter(
      (p) =>
        (!teams.length || teams.includes(p.team_id)) &&
        (!availability || p.availability.state === availability) &&
        (!needle ||
          [p.name, p.title, teamName(p.team_id), ...p.skills.map((s) => s.name)]
            .join(" ")
            .toLowerCase()
            .includes(needle)),
    ),
    sort,
  );
  const filtered = Boolean(needle || availability || teams.length);
  const clear = () =>
    onSearch({ availability: undefined, q: undefined, teams: undefined });
  const teamOptions = state.teams
    .map((t) => ({
      id: t.id,
      label: t.name,
      count: people.filter((p) => p.team_id === t.id).length,
    }))
    .filter((t) => t.count || teams.includes(t.id))
    .map((t) => ({ id: t.id, label: t.label, hint: String(t.count) }));

  return (
    <div className="talent-page">
      {model.placeholder && (
        <p className="talent-notice tone-amber" role="note">
          <FlaskConical size={17} aria-hidden="true" />
          <span>
            <strong>These are trial scores.</strong> They come from a simple
            built-in formula until the ML team’s model is connected. Do not base
            decisions on them.
          </span>
        </p>
      )}
      {outdated > 0 && (
        <p className="talent-notice tone-red" role="status">
          <TriangleAlert size={17} aria-hidden="true" />
          <span>
            <strong>The scoring model is not available.</strong>{" "}
            {outdated === people.length
              ? "You see everyone’s last rating."
              : `${outdated} of ${people.length} people show an earlier rating.`}{" "}
            Its date is on each of them. Availability is current.
          </span>
        </p>
      )}
      <section className="panel" aria-labelledby="talent-heading">
        <div className="panel-heading">
          <div>
            <h2 id="talent-heading">Your people</h2>
            <p role="status">
              {filtered
                ? `${shown.length} of ${people.length} people`
                : `${people.length} ${people.length === 1 ? "person" : "people"}`}
              . Ratings help you staff projects; the decision stays yours.
            </p>
          </div>
          <button
            className="button small"
            disabled={refresh.isPending || !people.length}
            onClick={() => refresh.mutate()}
          >
            {refresh.isPending ? (
              <Loader2 size={13} className="spin" />
            ) : (
              <RefreshCw size={13} />
            )}
            {refresh.isPending ? "Rating…" : "Refresh ratings"}
          </button>
        </div>
        <div className="table-filters talent-filters">
          <label className="talent-search">
            <Search size={15} aria-hidden="true" />
            <input
              type="search"
              value={q}
              placeholder="Name, title or skill"
              aria-label="Search the talent pool"
              onChange={(e) =>
                void nav.patchSearch({ q: e.target.value || undefined }, true)
              }
            />
          </label>
          <div className="filter-selects talent-selects">
            <MultiFilter
              label="Teams"
              icon={<Users size={14} aria-hidden="true" />}
              options={teamOptions}
              selected={teams}
              onChange={(next) =>
                void nav.patchSearch(
                  { teams: next.length ? next : undefined },
                  true,
                )
              }
            />
            <select
              aria-label="Filter by availability"
              value={availability ?? ""}
              onChange={(e) =>
                onSearch({ availability: e.target.value || undefined })
              }
            >
              <option value="">Any availability</option>
              {AVAILABILITY_STATES.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
            <select
              aria-label="Sort people by"
              value={sort}
              onChange={(e) =>
                onSearch({
                  sort:
                    e.target.value === "overall" ? undefined : e.target.value,
                })
              }
            >
              <option value="overall">Sort: overall rating</option>
              <option value="free">Sort: most free hours</option>
              <option value="name">Sort: name</option>
              {factors.length > 0 && (
                <optgroup label="One factor">
                  {factors.map((f) => (
                    <option key={f.key} value={`factor:${f.key}`}>
                      {f.label}
                    </option>
                  ))}
                </optgroup>
              )}
              {skills.length > 0 && (
                <optgroup label="One skill">
                  {skills.map((s) => (
                    <option key={s.key} value={`skill:${s.key}`}>
                      {s.name}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>
        </div>
        {(refresh.error || error) && (
          <div className="skills-problem">
            <FormError message={errorMessage(refresh.error ?? error)} />
          </div>
        )}
        {shown.length ? (
          <ul className="talent-list">
            {shown.map((row) => (
              <PersonRow
                key={row.employee_id}
                row={row}
                sort={sort}
                pool={data}
                team={teamName(row.team_id)}
                color={
                  state.directory.find((p) => p.id === row.employee_id)
                    ?.color ?? "var(--color-muted)"
                }
                onOpen={() => onSearch({ person: row.employee_id })}
              />
            ))}
          </ul>
        ) : (
          <Empty
            title={
              filtered ? "Nobody matches these filters" : "Nobody to rate yet"
            }
            description={
              filtered
                ? "Try another team, availability or search."
                : "People below you in the reporting line appear here."
            }
            action={
              filtered ? (
                <button className="button" onClick={clear}>
                  Clear filters
                </button>
              ) : undefined
            }
          />
        )}
      </section>
      {person !== undefined && (
        <PersonTalentDialog
          key={person}
          row={people.find((p) => p.employee_id === person)}
          team={teamName(
            people.find((p) => p.employee_id === person)?.team_id ?? 0,
          )}
          onClose={() => onSearch({ person: undefined })}
        />
      )}
    </div>
  );
}
