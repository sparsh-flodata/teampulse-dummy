import { useState } from "react";
import { useForm } from "@tanstack/react-form";
import { useQuery } from "@tanstack/react-query";
import { Archive, IdCard, Loader2, Plus, RotateCcw } from "lucide-react";
import { Badge, FormError } from "@/components/ui";
import { bind, errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import {
  archiveCustomField,
  createCustomField,
  customFieldSchema,
  customFieldsQuery,
  KIND_LABELS,
  TIER_LABELS,
} from "../api";

/** Extra fields a company adds to every employee record. For people who can edit the settings. */
export function CustomFieldsPanel() {
  const { data, error } = useQuery(customFieldsQuery);
  const [problem, setProblem] = useState("");
  const create = useWorkspaceMutation(createCustomField, "Field added.");
  const archive = useWorkspaceMutation(archiveCustomField, (_, v) =>
    v.archived
      ? "Field archived. Its values are kept."
      : "Field is in use again.",
  );
  const form = useForm({
    defaultValues: { label: "", kind: "text", options: "", tier: "hr" },
    onSubmit: async ({ value, formApi }) => {
      setProblem("");
      try {
        await create.mutateAsync(customFieldSchema.parse(value));
        formApi.reset();
      } catch (e) {
        setProblem(errorMessage(e));
      }
    },
  });
  const toggle = async (id: number, archived: boolean) => {
    setProblem("");
    try {
      await archive.mutateAsync({ id, archived });
    } catch (e) {
      setProblem(errorMessage(e));
    }
  };

  return (
    <section
      className="panel custom-fields"
      aria-labelledby="custom-fields-heading"
    >
      <div className="panel-heading">
        <div>
          <h2 id="custom-fields-heading">Employee record fields</h2>
          <p>
            Your own fields on every employee record. Profile fields show to
            people who can open the profile; HR fields only to people with HR
            access.
          </p>
        </div>
        <IdCard size={20} aria-hidden="true" />
      </div>
      {error && (
        <div className="skills-problem">
          <FormError message={errorMessage(error)} />
        </div>
      )}
      {!data && !error && (
        <p className="talent-loading" role="status">
          <Loader2 size={16} className="spin" />
          Loading fields…
        </p>
      )}
      {data &&
        (data.length ? (
          <ul className="custom-field-rows">
            {data.map((f) => (
              <li key={f.id} className={f.archived ? "is-off" : ""}>
                <div>
                  <strong>{f.label}</strong>
                  <small>
                    {KIND_LABELS[f.kind]}
                    {f.options.length > 0 && `: ${f.options.join(", ")}`}
                  </small>
                </div>
                <Badge
                  value={f.archived ? "Archived" : TIER_LABELS[f.tier]}
                  tone={f.archived ? "neutral" : "purple"}
                  plain
                />
                <button
                  className="button small"
                  disabled={archive.isPending}
                  onClick={() => void toggle(f.id, !f.archived)}
                >
                  {f.archived ? <RotateCcw size={13} /> : <Archive size={13} />}
                  {f.archived ? "Use again" : "Archive"}
                  <span className="talent-sr"> {f.label}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="talent-hint custom-field-none">
            No extra fields yet. Every record already has contact details,
            employment type, dates and status.
          </p>
        ))}
      <form
        className="form custom-field-form"
        onSubmit={(e) => {
          e.preventDefault();
          void form.handleSubmit();
        }}
      >
        <div className="form-grid">
          <label>
            Field name
            <form.Field name="label">
              {(f) => (
                <input
                  {...bind(f)}
                  maxLength={80}
                  required
                  placeholder="For example Laptop number"
                />
              )}
            </form.Field>
          </label>
          <label>
            Type
            <form.Field name="kind">
              {(f) => (
                <select {...bind(f)}>
                  {Object.entries(KIND_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              )}
            </form.Field>
          </label>
          <label>
            Who sees it
            <form.Field name="tier">
              {(f) => (
                <select {...bind(f)}>
                  <option value="hr">HR: people with HR access</option>
                  <option value="profile">
                    Profile: people who can open the profile
                  </option>
                </select>
              )}
            </form.Field>
          </label>
          <form.Subscribe selector={(s) => s.values.kind}>
            {(kind) =>
              kind === "choice" && (
                <label>
                  Options
                  <form.Field name="options">
                    {(f) => (
                      <input
                        {...bind(f)}
                        required
                        placeholder="Separate them with commas"
                      />
                    )}
                  </form.Field>
                </label>
              )
            }
          </form.Subscribe>
        </div>
        <FormError message={problem} />
        <div className="form-actions">
          <span className="muted">
            Type and visibility cannot be changed later.
          </span>
          <button className="button primary" disabled={create.isPending}>
            {create.isPending ? (
              <Loader2 size={15} className="spin" />
            ) : (
              <Plus size={15} />
            )}
            Add field
          </button>
        </div>
      </form>
    </section>
  );
}
