import { useId, useState } from "react";
import { useForm } from "@tanstack/react-form";
import { useQuery } from "@tanstack/react-query";
import { FormError, Modal, SubmitButton } from "@/components/ui";
import { bind, errorMessage } from "@/lib/forms";
import { LEVELS, skillSchema, skillsQuery, type SkillInput } from "../api";

/** Level and years for one skill: used to add, edit, confirm and accept a suggestion. */
export function SkillDialog({
  title,
  subtitle,
  note,
  skill,
  nameLocked = false,
  levelRequired = false,
  submitLabel,
  onSubmit,
  onClose,
}: {
  title: string;
  subtitle?: string;
  note?: string;
  skill?: { name: string; level: number | null; years: number | null };
  nameLocked?: boolean;
  /** Confirming a skill means agreeing on its level. */
  levelRequired?: boolean;
  submitLabel: string;
  /** Rejects with the message to show; the dialog closes when it resolves. */
  onSubmit: (value: SkillInput) => Promise<unknown>;
  onClose: () => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const listId = useId();
  const known = useQuery({ ...skillsQuery, enabled: !nameLocked }).data;
  const form = useForm({
    defaultValues: {
      name: skill?.name ?? "",
      level: String(skill?.level ?? ""),
      years: String(skill?.years ?? ""),
    },
    onSubmit: async ({ value }) => {
      setError("");
      setBusy(true);
      try {
        await onSubmit(skillSchema.parse(value));
        onClose();
      } catch (e) {
        setError(errorMessage(e));
      } finally {
        setBusy(false);
      }
    },
  });
  return (
    <Modal title={title} subtitle={subtitle} onClose={onClose}>
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          void form.handleSubmit();
        }}
      >
        <label>
          Skill
          <form.Field name="name">
            {(f) => (
              <input
                {...bind(f)}
                list={listId}
                disabled={nameLocked}
                maxLength={80}
                required
                autoFocus={!nameLocked}
                autoComplete="off"
                placeholder="For example PostgreSQL"
              />
            )}
          </form.Field>
          <datalist id={listId}>
            {known?.map((s) => (
              <option key={s.id} value={s.name} />
            ))}
          </datalist>
        </label>
        <div className="form-grid">
          <label>
            Level
            <form.Field name="level">
              {(f) => (
                <select {...bind(f)} required={levelRequired}>
                  <option value="">
                    {levelRequired ? "Choose a level" : "Not stated"}
                  </option>
                  {LEVELS.map((name, i) => (
                    <option key={name} value={i + 1}>
                      {i + 1} · {name}
                    </option>
                  ))}
                </select>
              )}
            </form.Field>
          </label>
          <label>
            Years of use
            <form.Field name="years">
              {(f) => (
                <input
                  {...bind(f)}
                  type="number"
                  min={0}
                  max={60}
                  step="any"
                  placeholder="Not stated"
                />
              )}
            </form.Field>
          </label>
        </div>
        {note && <p className="form-note">{note}</p>}
        <FormError message={error} />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <SubmitButton busy={busy}>{submitLabel}</SubmitButton>
        </div>
      </form>
    </Modal>
  );
}
