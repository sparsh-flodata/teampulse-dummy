import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Info, Plus, Trash2, Users } from "lucide-react";
import { FormError, SubmitButton } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { showToast } from "@/lib/ui-store";
import { needsSchema, saveAndRun, saveNeeds, skillsQuery } from "../api";
import { useMatchMutation } from "../hooks";
import type { Importance, MatchView } from "../types";

const LEVELS = [
  "1 · Beginner",
  "2 · Basic",
  "3 · Works independently",
  "4 · Advanced",
  "5 · Expert",
];

/** Rows being edited: strings, as form inputs hold them, and a key that outlives reordering. */
type SkillDraft = {
  uid: number;
  skill: string;
  min_level: string;
  importance: Importance;
};
type RoleDraft = {
  uid: number;
  role_id: string;
  title: string;
  people_needed: string;
  skills: SkillDraft[];
};

const nextUid = (rows: { uid: number }[]) =>
  rows.reduce((max, r) => Math.max(max, r.uid), 0) + 1;

/** A skill's name as people write it; needs hold its key. */
export const skillName = (match: MatchView, key: string) =>
  match.factors.find((f) => f.group === "skill" && f.key === key)?.label ?? key;

const toDrafts = (match: MatchView): RoleDraft[] =>
  match.needs.roles.map((role, i) => ({
    uid: i + 1,
    role_id: role.role_id,
    title: role.title,
    people_needed: String(role.people_needed),
    skills: role.skills.map((s, j) => ({
      uid: j + 1,
      skill: skillName(match, s.skill),
      min_level: String(s.min_level),
      importance: s.importance,
    })),
  }));

const blankSkill = (rows: SkillDraft[]): SkillDraft => ({
  uid: nextUid(rows),
  skill: "",
  min_level: "3",
  importance: "required",
});

function blankRole(rows: RoleDraft[]): RoleDraft {
  let n = rows.length + 1;
  while (rows.some((r) => r.role_id === `r${n}`)) n++;
  return {
    uid: nextUid(rows),
    role_id: `r${n}`,
    title: "",
    people_needed: "1",
    skills: [blankSkill([])],
  };
}

/** Step 2: what the project needs. The manager corrects what was read, or fills an empty list. */
export function NeedsStep({
  match,
  onMatched,
  onCancel,
}: {
  match: MatchView;
  onMatched: () => void;
  /** Set when results already exist: leave them as they are. */
  onCancel?: () => void;
}) {
  const [title, setTitle] = useState(match.title);
  const [summary, setSummary] = useState(match.needs.summary);
  const [roles, setRoles] = useState(() => toDrafts(match));
  const [error, setError] = useState("");
  const listId = useId();
  const skills = useQuery(skillsQuery);
  const save = useMatchMutation(saveNeeds);
  const run = useMatchMutation(saveAndRun);
  const busy = save.isPending || run.isPending;

  const setRole = (uid: number, patch: Partial<RoleDraft>) =>
    setRoles((rows) =>
      rows.map((r) => (r.uid === uid ? { ...r, ...patch } : r)),
    );
  const setSkill = (role: RoleDraft, uid: number, patch: Partial<SkillDraft>) =>
    setRole(role.uid, {
      skills: role.skills.map((s) => (s.uid === uid ? { ...s, ...patch } : s)),
    });

  const submit = async (find: boolean) => {
    setError("");
    try {
      const vars = {
        id: match.id,
        ...needsSchema.parse({ title, needs: { summary, roles } }),
      };
      const bare = vars.needs.roles.find((r) => !r.skills.length);
      if (find && bare)
        return setError(`Add at least one skill to “${bare.title}”.`);
      if (find) {
        await run.mutateAsync(vars);
        onMatched();
      } else {
        await save.mutateAsync(vars);
        showToast("The list is saved.");
      }
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <section className="panel match-panel">
      <div className="panel-heading">
        <div>
          <h2>What the project needs</h2>
          <p>
            Check the list before matching. People are compared with exactly
            what is written here.
          </p>
        </div>
      </div>
      <form
        className="form match-form"
        onSubmit={(e) => {
          e.preventDefault();
          void submit(true);
        }}
      >
        {match.note && (
          <p className="match-note tone-amber">
            <Info size={15} aria-hidden="true" />
            {match.note}
          </p>
        )}
        <label>
          Project title
          <input
            value={title}
            maxLength={120}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label>
          Summary
          <textarea
            value={summary}
            maxLength={4000}
            onChange={(e) => setSummary(e.target.value)}
            placeholder="One or two sentences about the work"
          />
        </label>
        <datalist id={listId}>
          {skills.data?.map((s) => (
            <option key={s.id} value={s.name} />
          ))}
        </datalist>
        {roles.map((role, i) => {
          const name = role.title.trim() || `Role ${i + 1}`;
          return (
            <fieldset className="match-role" key={role.uid}>
              <legend>
                <Users size={14} aria-hidden="true" />
                {name}
              </legend>
              <div className="match-role-head">
                <label>
                  Role
                  <input
                    value={role.title}
                    maxLength={120}
                    required
                    placeholder="e.g. Data engineer"
                    onChange={(e) =>
                      setRole(role.uid, { title: e.target.value })
                    }
                  />
                </label>
                <label>
                  People needed
                  <input
                    type="number"
                    min={1}
                    max={50}
                    step={1}
                    required
                    value={role.people_needed}
                    onChange={(e) =>
                      setRole(role.uid, { people_needed: e.target.value })
                    }
                  />
                </label>
              </div>
              <ul className="match-skills" aria-label={`Skills for ${name}`}>
                {role.skills.map((s, j) => {
                  const label = s.skill.trim() || `skill ${j + 1}`;
                  return (
                    <li key={s.uid}>
                      <label>
                        Skill
                        <input
                          list={listId}
                          value={s.skill}
                          maxLength={80}
                          required
                          placeholder="e.g. Python"
                          onChange={(e) =>
                            setSkill(role, s.uid, { skill: e.target.value })
                          }
                        />
                      </label>
                      <label>
                        Minimum level
                        <select
                          value={s.min_level}
                          onChange={(e) =>
                            setSkill(role, s.uid, { min_level: e.target.value })
                          }
                        >
                          {LEVELS.map((text, n) => (
                            <option key={text} value={n + 1}>
                              {text}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Importance
                        <select
                          value={s.importance}
                          onChange={(e) =>
                            setSkill(role, s.uid, {
                              importance: e.target.value as Importance,
                            })
                          }
                        >
                          <option value="required">Required</option>
                          <option value="preferred">Preferred</option>
                        </select>
                      </label>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={`Remove ${label} from ${name}`}
                        onClick={() =>
                          setRole(role.uid, {
                            skills: role.skills.filter((x) => x.uid !== s.uid),
                          })
                        }
                      >
                        <Trash2 size={14} />
                      </button>
                    </li>
                  );
                })}
              </ul>
              <div className="match-role-actions">
                <button
                  type="button"
                  className="button small"
                  disabled={role.skills.length >= 30}
                  onClick={() =>
                    setRole(role.uid, {
                      skills: [...role.skills, blankSkill(role.skills)],
                    })
                  }
                >
                  <Plus size={13} aria-hidden="true" />
                  Add a skill
                </button>
                <button
                  type="button"
                  className="text-button match-remove"
                  aria-label={`Remove the role ${name}`}
                  onClick={() =>
                    setRoles((rows) => rows.filter((r) => r.uid !== role.uid))
                  }
                >
                  <Trash2 size={13} aria-hidden="true" />
                  Remove role
                </button>
              </div>
            </fieldset>
          );
        })}
        {!roles.length && (
          <p className="match-note tone-amber">
            <Info size={15} aria-hidden="true" />
            No roles yet. Add the first one to describe who the project needs.
          </p>
        )}
        <button
          type="button"
          className="button small match-add-role"
          disabled={roles.length >= 20}
          onClick={() => setRoles((rows) => [...rows, blankRole(rows)])}
        >
          <Plus size={13} aria-hidden="true" />
          {roles.length ? "Add another role" : "Add a role"}
        </button>
        {match.status !== "Draft" && (
          <p className="match-note tone-info">
            <Info size={15} aria-hidden="true" />
            Saving a changed list clears the current results.
          </p>
        )}
        <FormError message={error} icon={<AlertCircle size={16} />} />
        <div className="form-actions">
          {run.isPending && (
            <span className="muted" role="status">
              Scoring everyone can take up to a minute.
            </span>
          )}
          {onCancel && (
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={onCancel}
            >
              Keep the current list
            </button>
          )}
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => void submit(false)}
          >
            Save for later
          </button>
          <SubmitButton busy={busy}>
            {run.isPending ? "Finding people…" : "Find people"}
          </SubmitButton>
        </div>
      </form>
    </section>
  );
}
