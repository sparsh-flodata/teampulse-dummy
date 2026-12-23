import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Award,
  BadgeCheck,
  Check,
  FileText,
  Lightbulb,
  Loader2,
  Pencil,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import { Badge, Empty, FormError, Modal } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import { useWorkspaceNavigation } from "@/features/workspace/navigation";
import { beyondOwn } from "@/features/workspace/permissions";
import {
  addSkill,
  confirmSkill,
  decideSuggestion,
  personSkillsQuery,
  personTalentQuery,
  removeSkill,
  updateSkill,
} from "../api";
import type { EmployeeSkill, SkillSuggestion } from "../types";
import { CvDialog } from "./CvDialog";
import { Score } from "./Score";
import { SkillDialog } from "./SkillDialog";
import { SkillLevel } from "./SkillLevel";
import { lastUsed, yearsLabel } from "./labels";

type Open =
  | { kind: "add" }
  | { kind: "cv" }
  | { kind: "edit" | "confirm" | "remove"; skill: EmployeeSkill }
  | { kind: "accept"; suggestion: SkillSuggestion };

/**
 * One person's skills on their profile. They edit their own; their manager confirms.
 * Skill scores show here, but never factors or the overall rating.
 */
export function SkillsPanel({
  personId,
  name,
}: {
  personId: number;
  name: string;
}) {
  const state = useWorkspace();
  const nav = useWorkspaceNavigation();
  const own = state.user.id === personId;
  const firstName = name.split(" ")[0];
  const { data, error } = useQuery(personSkillsQuery(personId));
  // Scores come from the model, so they load apart from the skills themselves.
  const scores = useQuery(personTalentQuery(personId));
  const [open, setOpen] = useState<Open | null>(null);
  const [problem, setProblem] = useState("");
  const close = () => setOpen(null);

  const add = useWorkspaceMutation(addSkill, "Skill added.");
  const update = useWorkspaceMutation(updateSkill, "Skill updated.");
  const confirm = useWorkspaceMutation(confirmSkill, "Skill confirmed.");
  const remove = useWorkspaceMutation(removeSkill, "Skill removed.");
  const decide = useWorkspaceMutation(decideSuggestion, (_, v) =>
    v.accept ? "Added to your skills." : "Dismissed. It won’t come up again.",
  );
  const busy = confirm.isPending || remove.isPending || decide.isPending;
  /** For one-click actions, whose errors show at the top of the panel. */
  const run = async (action: () => Promise<unknown>) => {
    setProblem("");
    try {
      await action();
      return true;
    } catch (e) {
      setProblem(errorMessage(e));
      return false;
    }
  };

  const scoreOf = (skillId: number) =>
    scores.data?.skills.find((s) => s.skill_id === skillId)?.score ?? null;
  const waiting = data?.skills.filter((s) => !s.manager_confirmed).length ?? 0;

  return (
    <section className="panel skills-panel" aria-labelledby="skills-heading">
      <div className="panel-heading">
        <div>
          <h2 id="skills-heading">Skills</h2>
          <p>
            {own
              ? "Keep your levels up to date. Your manager confirms them."
              : data?.can_confirm && waiting
                ? `${waiting} ${waiting === 1 ? "skill needs" : "skills need"} your confirmation.`
                : `What ${firstName} can do, and how well.`}
          </p>
        </div>
        <div className="skills-actions">
          {!own && beyondOwn(state.permissions, "ratings.view") && (
            <button
              className="button small"
              onClick={() => void nav.openTalent(personId)}
            >
              <Award size={13} />
              See rating
            </button>
          )}
          {data && (data.can_edit || data.can_confirm) && (
            <button
              className="button small"
              onClick={() => setOpen({ kind: "cv" })}
            >
              <FileText size={13} />
              Read from a CV
            </button>
          )}
          {data?.can_edit && (
            <button
              className="button small primary"
              onClick={() => setOpen({ kind: "add" })}
            >
              <Plus size={13} />
              Add skill
            </button>
          )}
        </div>
      </div>
      {(problem || error) && (
        <div className="skills-problem">
          <FormError message={problem || errorMessage(error)} />
        </div>
      )}
      {!data && !error && (
        <p className="talent-loading" role="status">
          <Loader2 size={16} className="spin" />
          Loading skills…
        </p>
      )}
      {data && data.suggestions.length > 0 && (
        <ul className="skill-suggestions" aria-label="Suggested skills">
          {data.suggestions.map((s) => (
            <li key={s.id}>
              <Lightbulb size={15} aria-hidden="true" />
              <span>
                You talked about <strong>{s.name}</strong> in a group chat. Add
                it to your skills?
              </span>
              <span className="skills-actions">
                <button
                  className="button small"
                  disabled={busy}
                  onClick={() => setOpen({ kind: "accept", suggestion: s })}
                >
                  <Check size={13} />
                  Add
                </button>
                <button
                  className="button small"
                  disabled={busy}
                  aria-label={`Dismiss ${s.name}`}
                  onClick={() =>
                    void run(() =>
                      decide.mutateAsync({ id: s.id, accept: false }),
                    )
                  }
                >
                  <X size={13} />
                  Dismiss
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      {data &&
        (data.skills.length ? (
          <ul className="skill-rows">
            {data.skills.map((s) => (
              <li
                key={s.skill_id}
                className={
                  data.can_confirm && !s.manager_confirmed ? "needs-look" : ""
                }
              >
                <div className="skill-main">
                  <strong>{s.name}</strong>
                  <SkillLevel level={s.level} />
                </div>
                <div className="skill-facts">
                  <span>{yearsLabel(s.years)}</span>
                  <span>{lastUsed(s.last_used)}</span>
                </div>
                <div className="skill-score">
                  {scores.isPending ? (
                    <span className="score is-empty">Scoring…</span>
                  ) : (
                    <Score
                      label={`${s.name} score`}
                      value={scoreOf(s.skill_id)}
                    />
                  )}
                </div>
                <Badge
                  value={s.manager_confirmed ? "Confirmed" : "Not confirmed"}
                  tone={
                    s.manager_confirmed
                      ? "green"
                      : data.can_confirm
                        ? "amber"
                        : "neutral"
                  }
                />
                <div className="skill-buttons">
                  {data.can_confirm && !s.manager_confirmed && (
                    <button
                      className="button small"
                      disabled={busy}
                      onClick={() =>
                        s.level === null
                          ? setOpen({ kind: "confirm", skill: s })
                          : void run(() =>
                              confirm.mutateAsync({
                                personId,
                                skill: s,
                              }),
                            )
                      }
                    >
                      <BadgeCheck size={13} />
                      Confirm
                      <span className="talent-sr"> {s.name}</span>
                    </button>
                  )}
                  {(data.can_edit || data.can_confirm) && (
                    <button
                      className="icon-button"
                      aria-label={`Change ${s.name}`}
                      title="Change level or years"
                      onClick={() =>
                        setOpen({
                          kind: data.can_confirm ? "confirm" : "edit",
                          skill: s,
                        })
                      }
                    >
                      <Pencil size={14} />
                    </button>
                  )}
                  {data.can_edit && (
                    <button
                      className="icon-button"
                      aria-label={`Remove ${s.name}`}
                      title="Remove"
                      onClick={() => setOpen({ kind: "remove", skill: s })}
                    >
                      <Trash2 size={14} />
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <Empty
            title="No skills yet"
            description={
              data.can_edit
                ? "Add them one by one, or read them from a CV and correct the result."
                : `${firstName} has not listed any skills.`
            }
          />
        ))}
      {data && data.skills.length > 0 && scores.isError && (
        <p className="skills-note" role="status">
          Skill scores are not available right now. The skills themselves are up
          to date.
        </p>
      )}

      {open?.kind === "cv" && data && (
        <CvDialog
          personId={personId}
          own={own}
          firstName={firstName}
          current={data.skills}
          onClose={close}
        />
      )}
      {open?.kind === "add" && (
        <SkillDialog
          title="Add a skill"
          submitLabel="Add skill"
          note={
            own
              ? "It shows as not confirmed until your manager confirms it."
              : undefined
          }
          onSubmit={(v) => add.mutateAsync({ personId, ...v })}
          onClose={close}
        />
      )}
      {open?.kind === "edit" && (
        <SkillDialog
          title={"Change " + open.skill.name}
          submitLabel="Save"
          skill={open.skill}
          nameLocked
          note={
            open.skill.manager_confirmed
              ? "This skill is confirmed. Changing it removes the confirmation until your manager confirms it again."
              : undefined
          }
          onSubmit={({ level, years }) =>
            update.mutateAsync({
              personId,
              skillId: open.skill.skill_id,
              level,
              years,
            })
          }
          onClose={close}
        />
      )}
      {open?.kind === "confirm" && (
        <SkillDialog
          title={"Confirm " + open.skill.name}
          subtitle="Adjust the level or years if you see it differently, then confirm."
          submitLabel="Confirm skill"
          skill={open.skill}
          nameLocked
          levelRequired
          onSubmit={({ level, years }) =>
            confirm.mutateAsync({
              personId,
              skill: open.skill,
              level,
              years,
            })
          }
          onClose={close}
        />
      )}
      {open?.kind === "accept" && (
        <SkillDialog
          title={`Add ${open.suggestion.name}`}
          subtitle="How well do you know it?"
          submitLabel="Add skill"
          skill={{ name: open.suggestion.name, level: null, years: null }}
          nameLocked
          onSubmit={({ level, years }) =>
            decide.mutateAsync({
              id: open.suggestion.id,
              accept: true,
              level,
              years,
            })
          }
          onClose={close}
        />
      )}
      {open?.kind === "remove" && (
        <Modal
          title={`Remove ${open.skill.name}?`}
          subtitle={
            open.skill.manager_confirmed
              ? "The manager’s confirmation is removed with it."
              : undefined
          }
          onClose={close}
        >
          <div className="form">
            <FormError message={problem} />
            <div className="form-actions">
              <button className="button" onClick={close}>
                Keep it
              </button>
              <button
                className="button primary"
                disabled={remove.isPending}
                onClick={() =>
                  void run(() =>
                    remove.mutateAsync({
                      personId,
                      skillId: open.skill.skill_id,
                    }),
                  ).then((done) => done && close())
                }
              >
                <Trash2 size={14} />
                Remove skill
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
