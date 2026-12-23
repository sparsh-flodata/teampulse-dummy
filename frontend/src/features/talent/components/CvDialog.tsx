import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { FileText, Loader2, ShieldCheck } from "lucide-react";
import { FormError, Modal, SubmitButton } from "@/components/ui";
import { DOCUMENT_ACCEPT, documentProblem, readDocument } from "@/lib/files";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import { applyCv, cvSchema, LEVELS, levelLabel, readCv } from "../api";
import type { CvContents, EmployeeSkill } from "../types";

type Row = {
  keep: boolean;
  name: string;
  level: string;
  years: string;
  /** What the profile already says about this skill. */
  existing?: EmployeeSkill;
};

const same = (a: string, b: string) =>
  a.trim().replace(/\s+/g, " ").toLowerCase() ===
  b.trim().replace(/\s+/g, " ").toLowerCase();

/** Skills already on the profile start unticked, so a CV never overwrites them by accident. */
const toRows = (cv: CvContents, current: EmployeeSkill[]): Row[] =>
  cv.skills.map((s) => {
    const existing = current.find((c) => same(c.name, s.name));
    return {
      keep: !existing || existing.level === null,
      name: s.name,
      level: String(s.level ?? ""),
      years: String(s.years ?? ""),
      existing,
    };
  });

/** Upload a CV, correct what was read from it, then save. Nothing is saved before that. */
export function CvDialog({
  personId,
  own,
  firstName,
  current,
  onClose,
}: {
  personId: number;
  own: boolean;
  firstName: string;
  current: EmployeeSkill[];
  onClose: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [rows, setRows] = useState<Row[] | null>(null);
  const [experience, setExperience] = useState("");
  const [error, setError] = useState("");
  const read = useMutation({
    mutationFn: async (chosen: File) =>
      readCv({ personId, ...(await readDocument(chosen)) }),
    onSuccess: (cv) => {
      setRows(toRows(cv, current));
      setExperience(
        cv.can_set_experience ? String(cv.total_experience_years ?? "") : "",
      );
    },
  });
  const save = useWorkspaceMutation(applyCv, "Skills saved from the CV.");
  const kept = rows?.filter((r) => r.keep) ?? [];
  const patch = (index: number, change: Partial<Row>) =>
    setRows(
      (all) =>
        all?.map((r, i) => (i === index ? { ...r, ...change } : r)) ?? null,
    );

  const submitFile = () => {
    setError("");
    if (!file) return setError("Choose a file first.");
    read.mutate(file, { onError: (e) => setError(errorMessage(e)) });
  };
  const submitSkills = async () => {
    setError("");
    try {
      await save.mutateAsync({
        personId,
        ...cvSchema.parse({ skills: kept, total_experience_years: experience }),
      });
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  if (!rows)
    return (
      <Modal
        title={
          own
            ? "Read skills from your CV"
            : `Read skills from ${firstName}’s CV`
        }
        subtitle="You check everything before it is saved."
        onClose={onClose}
      >
        <form
          className="form"
          onSubmit={(e) => {
            e.preventDefault();
            submitFile();
          }}
        >
          <label>
            CV
            <input
              type="file"
              accept={DOCUMENT_ACCEPT}
              disabled={read.isPending}
              onChange={(e) => {
                const chosen = e.target.files?.[0] ?? null;
                setFile(chosen);
                setError(chosen ? (documentProblem(chosen) ?? "") : "");
              }}
            />
            <small>PDF, Word (.docx) or text, up to 10 MB.</small>
          </label>
          <p className="form-note">
            <ShieldCheck size={15} />
            The text goes to your company’s AI provider to find the skills. The
            file itself is not kept.
          </p>
          <FormError message={error} />
          <div className="form-actions">
            <button type="button" className="button" onClick={onClose}>
              Cancel
            </button>
            <button
              className="button primary"
              disabled={
                read.isPending || !file || documentProblem(file) !== null
              }
            >
              {read.isPending ? (
                <Loader2 size={15} className="spin" />
              ) : (
                <FileText size={15} />
              )}
              {read.isPending ? "Reading the CV…" : "Read CV"}
            </button>
          </div>
        </form>
      </Modal>
    );

  return (
    <Modal
      wide
      title="Check what was read"
      subtitle={file?.name}
      onClose={onClose}
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          void submitSkills();
        }}
      >
        <p className="form-note" role="status">
          {rows.length
            ? `Found ${rows.length} ${rows.length === 1 ? "skill" : "skills"}. Correct anything that is wrong and untick what should not be saved.`
            : "No skills were found in this file. You can still save the total experience, or add skills by hand."}
        </p>
        {rows.length > 0 && (
          <ul className="cv-rows">
            {rows.map((row, i) => (
              <li key={i} className={row.keep ? "" : "is-off"}>
                <input
                  type="checkbox"
                  aria-label={`Save ${row.name || "this skill"}`}
                  checked={row.keep}
                  onChange={(e) => patch(i, { keep: e.target.checked })}
                />
                <input
                  aria-label={`Skill ${i + 1}`}
                  value={row.name}
                  maxLength={80}
                  disabled={!row.keep}
                  required={row.keep}
                  onChange={(e) => patch(i, { name: e.target.value })}
                />
                <select
                  aria-label={`Level of ${row.name}`}
                  value={row.level}
                  disabled={!row.keep}
                  onChange={(e) => patch(i, { level: e.target.value })}
                >
                  <option value="">Level not stated</option>
                  {LEVELS.map((name, n) => (
                    <option key={name} value={n + 1}>
                      {n + 1} · {name}
                    </option>
                  ))}
                </select>
                <input
                  type="number"
                  aria-label={`Years of ${row.name}`}
                  value={row.years}
                  min={0}
                  max={60}
                  step="any"
                  placeholder="Years"
                  disabled={!row.keep}
                  onChange={(e) => patch(i, { years: e.target.value })}
                />
                {row.existing && (
                  <small>
                    Already on the profile:{" "}
                    {levelLabel(row.existing.level).toLowerCase()}
                    {row.existing.manager_confirmed
                      ? ", confirmed by a manager, so it stays as it is."
                      : "."}
                  </small>
                )}
              </li>
            ))}
          </ul>
        )}
        {read.data?.can_set_experience ? (
          <label>
            Total work experience (years)
            <input
              type="number"
              value={experience}
              min={0}
              max={60}
              step="any"
              placeholder="Not stated"
              onChange={(e) => setExperience(e.target.value)}
            />
          </label>
        ) : (
          <p className="form-note">
            Total work experience is already on record. HR can change it.
          </p>
        )}
        <FormError message={error} />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            Discard
          </button>
          <SubmitButton
            busy={save.isPending}
            disabled={!kept.length && !experience.trim()}
          >
            {kept.length
              ? `Save ${kept.length} ${kept.length === 1 ? "skill" : "skills"}`
              : "Save experience"}
          </SubmitButton>
        </div>
      </form>
    </Modal>
  );
}
