import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Loader2, Pencil } from "lucide-react";
import { FormError, Modal, SubmitButton } from "@/components/ui";
import { ApiError } from "@/lib/api/client";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import {
  EDITABLE_STATUSES,
  EMPLOYMENT_TYPES,
  RECORD_FIELDS,
  recordQuery,
  updateRecord,
  type CustomValue,
  type EmployeeRecord,
  type FieldName,
  type RecordInput,
  type RecordValue,
} from "../api";

const longDate = (day: string) =>
  new Date(day + "T12:00:00").toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });

function shown(name: FieldName, value: RecordValue): string {
  if (value === null || value === "") return "Not filled in";
  if (name === "employment_type")
    return (
      EMPLOYMENT_TYPES.find((t) => t.value === value)?.label ?? String(value)
    );
  return name.endsWith("_date") ? longDate(String(value)) : String(value);
}

/** Contact and HR details, limited by the server to what the viewer may see. */
export function RecordPanel({
  personId,
  name,
}: {
  personId: number;
  name: string;
}) {
  const { data, error } = useQuery(recordQuery(personId));
  const [editing, setEditing] = useState(false);

  // Someone who may see none of these fields gets no empty box about them.
  if (error instanceof ApiError && error.status === 403) return null;
  return (
    <section
      className="panel profile-capacity record-panel"
      aria-labelledby="record-heading"
    >
      <div className="split">
        <h3 id="record-heading">Employee record</h3>
        {data?.can_edit && (
          <button
            className="icon-button"
            aria-label="Edit employee record"
            title="Edit"
            onClick={() => setEditing(true)}
          >
            <Pencil size={14} />
          </button>
        )}
      </div>
      {error && <FormError message={errorMessage(error)} />}
      {!data && !error && (
        <p className="talent-loading" role="status">
          <Loader2 size={15} className="spin" />
          Loading…
        </p>
      )}
      {data && (
        <dl>
          {RECORD_FIELDS.map((f) => {
            const value = data.fields[f.name];
            if (value === undefined) return null;
            return (
              <div key={f.name}>
                <dt>{f.label}</dt>
                <dd
                  className={value === null || value === "" ? "is-empty" : ""}
                >
                  {shown(f.name, value)}
                </dd>
              </div>
            );
          })}
          {data.custom.map((c) => (
            <div key={c.field_id}>
              <dt>{c.label}</dt>
              <dd className={c.value ? "" : "is-empty"}>
                {c.value
                  ? c.kind === "date"
                    ? longDate(c.value)
                    : c.value
                  : "Not filled in"}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {editing && data && (
        <RecordDialog
          personId={personId}
          name={name}
          record={data}
          onClose={() => setEditing(false)}
        />
      )}
    </section>
  );
}

function CustomInput({
  field,
  value,
  onChange,
}: {
  field: CustomValue;
  value: string;
  onChange: (value: string) => void;
}) {
  if (field.kind === "choice")
    return (
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Not filled in</option>
        {/* An option that was removed later is still this person's answer. */}
        {[
          ...new Set([...field.options, ...(field.value ? [field.value] : [])]),
        ].map((o) => (
          <option key={o}>{o}</option>
        ))}
      </select>
    );
  return (
    <input
      type={field.kind}
      step={field.kind === "number" ? "any" : undefined}
      maxLength={field.kind === "text" ? 500 : undefined}
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

function RecordDialog({
  personId,
  name,
  record,
  onClose,
}: {
  personId: number;
  name: string;
  record: EmployeeRecord;
  onClose: () => void;
}) {
  const fields = RECORD_FIELDS.filter(
    (f) =>
      record.fields[f.name] !== undefined && record.editable.includes(f.tier),
  );
  const custom = record.custom.filter((c) => record.editable.includes(c.tier));
  const [values, setValues] = useState<Partial<Record<FieldName, string>>>(() =>
    Object.fromEntries(
      fields.map((f) => [f.name, String(record.fields[f.name] ?? "")]),
    ),
  );
  const [answers, setAnswers] = useState<Record<number, string>>(() =>
    Object.fromEntries(custom.map((c) => [c.field_id, c.value])),
  );
  const [error, setError] = useState("");
  const save = useWorkspaceMutation(updateRecord, "Employee record saved.");
  const set = (field: FieldName, value: string) =>
    setValues((all) => ({ ...all, [field]: value }));

  const submit = async () => {
    setError("");
    const { start_date: start, end_date: end } = values;
    if (start && end && end < start)
      return setError("The end date cannot be before the start date.");
    const body: RecordInput = {
      ...values,
      custom: custom.map((c) => ({
        field_id: c.field_id,
        value: answers[c.field_id],
      })),
    };
    try {
      await save.mutateAsync({ personId, ...body });
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <Modal title="Employee record" subtitle={name} onClose={onClose}>
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="form-grid">
          {fields.map((f) => {
            const value = values[f.name] ?? "";
            const stored = String(record.fields[f.name] ?? "");
            return (
              <label key={f.name}>
                {f.label}
                {f.kind === "employment" ? (
                  <select
                    value={value}
                    onChange={(e) => set(f.name, e.target.value)}
                  >
                    <option value="">Not filled in</option>
                    {EMPLOYMENT_TYPES.map((t) => (
                      <option key={t.value} value={t.value}>
                        {t.label}
                      </option>
                    ))}
                  </select>
                ) : f.kind === "status" ? (
                  <select
                    value={value}
                    onChange={(e) => set(f.name, e.target.value)}
                  >
                    {!EDITABLE_STATUSES.includes(stored) && (
                      <option>{stored}</option>
                    )}
                    {EDITABLE_STATUSES.map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                ) : (
                  <input
                    type={f.kind}
                    value={value}
                    maxLength={f.max}
                    min={f.kind === "number" ? 0 : undefined}
                    max={f.kind === "number" ? 60 : undefined}
                    step={f.kind === "number" ? "any" : undefined}
                    onChange={(e) => set(f.name, e.target.value)}
                  />
                )}
              </label>
            );
          })}
          {custom.map((c) => (
            <label key={c.field_id}>
              {c.label}
              <CustomInput
                field={c}
                value={answers[c.field_id]}
                onChange={(value) =>
                  setAnswers((all) => ({ ...all, [c.field_id]: value }))
                }
              />
            </label>
          ))}
        </div>
        <FormError message={error} />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <SubmitButton busy={save.isPending}>Save record</SubmitButton>
        </div>
      </form>
    </Modal>
  );
}
