import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Loader2, RefreshCw } from "lucide-react";
import { Badge, Empty, FormError, Modal } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceNavigation } from "@/features/workspace/navigation";
import { refreshTalent, talentQuery } from "../api";
import type { FactorScore, TalentRow } from "../types";
import { AvailabilityBadge, freeHours } from "./AvailabilityBadge";
import { confidenceLabel, Score } from "./Score";
import { SkillLevel } from "./SkillLevel";
import { dateTime, lastUsed, yearsLabel } from "./labels";

const MIN_TASKS = 5;

const GROUPS = [
  { key: "capability", title: "Capability" },
  { key: "delivery", title: "Delivery" },
] as const;

function FactorRow({ factor, done }: { factor: FactorScore; done: number }) {
  // Only delivery waits for finished tasks; a capability is unscored for the reason the model gives.
  const tooFewTasks = factor.group === "delivery" && done < MIN_TASKS;
  return (
    <li className={factor.enough_data ? "" : "no-data"}>
      <div className="factor-line">
        <strong>{factor.label}</strong>
        <Score
          label={factor.label}
          value={factor.enough_data ? factor.score : null}
          empty={tooFewTasks ? "Not enough data" : "Not scored"}
        />
      </div>
      {!tooFewTasks ? (
        <>
          {factor.score !== null && (
            <small>{confidenceLabel(factor.confidence)}</small>
          )}
          {factor.reasons.length > 0 && (
            <ul className="factor-reasons">
              {factor.reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <small>
          Needs {MIN_TASKS} finished tasks in the last 12 months. There{" "}
          {done === 1 ? "is" : "are"} {done} so far.
        </small>
      )}
    </li>
  );
}

/** Why a person is rated the way they are. */
export function PersonTalentDialog({
  row,
  team,
  onClose,
}: {
  /** undefined: not in the viewer's pool (an old or shared link). */
  row?: TalentRow;
  team: string;
  onClose: () => void;
}) {
  const nav = useWorkspaceNavigation();
  const queryClient = useQueryClient();
  const refresh = useMutation({
    // The API rates a whole team at a time; the saved results then fill the list.
    mutationFn: (teamId: number) => refreshTalent(teamId),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: talentQuery.queryKey }),
  });
  if (!row)
    return (
      <Modal title="Talent pool" onClose={onClose}>
        <Empty
          title="This person is not in your talent pool"
          description="You see ratings for people below you in the reporting line."
        />
      </Modal>
    );
  const { rating, availability: a } = row;
  return (
    <Modal
      wide
      title={row.name}
      subtitle={[row.title, team].filter(Boolean).join(" · ")}
      onClose={onClose}
    >
      <div className="talent-detail">
        <section aria-label="Availability" className="talent-detail-top">
          <AvailabilityBadge availability={a} />
          <span>{freeHours(a)}</span>
          <span>
            {a.projects} {a.projects === 1 ? "project" : "projects"},{" "}
            {a.open_tasks} open {a.open_tasks === 1 ? "task" : "tasks"}
          </span>
          <button
            className="text-button"
            onClick={() => void nav.openProfile(row.employee_id)}
          >
            Open profile
            <ArrowUpRight size={13} />
          </button>
        </section>

        <section aria-labelledby="talent-rating-heading">
          <div className="split">
            <h3 id="talent-rating-heading">Overall rating</h3>
            <button
              className="button small"
              disabled={refresh.isPending}
              onClick={() => refresh.mutate(row.team_id)}
            >
              {refresh.isPending ? (
                <Loader2 size={13} className="spin" />
              ) : (
                <RefreshCw size={13} />
              )}
              {refresh.isPending ? "Rating…" : "Refresh"}
            </button>
          </div>
          <FormError
            message={refresh.error ? errorMessage(refresh.error) : ""}
          />
          {rating ? (
            <>
              <div className="talent-overall">
                <Score label="Overall rating" value={rating.overall} />
                <span>{confidenceLabel(rating.confidence)}</span>
                {rating.limited && (
                  <Badge value="Limited data" tone="neutral" plain />
                )}
              </div>
              <p
                className={"talent-stamp" + (rating.outdated ? " is-old" : "")}
              >
                {rating.outdated
                  ? `The scoring model is not available. This rating is from ${dateTime(rating.rated_at)}.`
                  : `Rated ${dateTime(rating.rated_at)} by model ${rating.model_version}.`}
              </p>
            </>
          ) : (
            <p className="talent-stamp is-old">
              No rating yet. The scoring model may not have been available; use
              Refresh to try again.
            </p>
          )}
        </section>

        {rating &&
          GROUPS.map((g) => {
            const factors = rating.factors.filter((f) => f.group === g.key);
            return factors.length ? (
              <section key={g.key} aria-labelledby={`talent-${g.key}`}>
                <h3 id={`talent-${g.key}`}>{g.title}</h3>
                {g.key === "delivery" && (
                  <p className="talent-hint">
                    Delays caused by someone else’s blocked work do not count.
                  </p>
                )}
                <ul className="factor-rows">
                  {factors.map((f) => (
                    <FactorRow
                      key={f.key}
                      factor={f}
                      done={rating.completed_tasks}
                    />
                  ))}
                </ul>
              </section>
            ) : null;
          })}

        <section aria-labelledby="talent-skills-heading">
          <h3 id="talent-skills-heading">Skills</h3>
          {row.skills.length ? (
            <ul className="talent-skill-rows">
              {row.skills.map((s) => (
                <li key={s.skill_id}>
                  <div className="skill-main">
                    <strong>{s.name}</strong>
                    <SkillLevel level={s.level} />
                  </div>
                  <div className="skill-facts">
                    <span>{yearsLabel(s.years)}</span>
                    <span>{lastUsed(s.last_used)}</span>
                  </div>
                  <Badge
                    value={s.manager_confirmed ? "Confirmed" : "Not confirmed"}
                    tone={s.manager_confirmed ? "green" : "amber"}
                  />
                  <Score label={`${s.name} score`} value={s.score} />
                </li>
              ))}
            </ul>
          ) : (
            <p className="talent-hint">No skills listed yet.</p>
          )}
        </section>
      </div>
    </Modal>
  );
}
