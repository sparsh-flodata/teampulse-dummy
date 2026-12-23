import { useId, useState } from "react";
import {
  AlertCircle,
  FileText,
  LockKeyhole,
  PencilLine,
  Upload,
} from "lucide-react";
import { FormError, SubmitButton } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { createMatch } from "../api";
import {
  fileProblem,
  fileSize,
  MAX_TEXT,
  MIN_TEXT,
  readBase64,
} from "../document";
import { useMatchMutation } from "../hooks";

type Source = "file" | "text" | "none";

/** Step 1: the new project's document, as a file or pasted text, or an empty list to fill in. */
export function DocumentStep({
  aiConnected,
  onCreated,
}: {
  aiConnected: boolean;
  onCreated: (matchId: number) => void;
}) {
  const [source, setSource] = useState<Source>("file");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const hintId = useId();
  const create = useMatchMutation(createMatch);

  const choose = (chosen: File | null) => {
    const problem = chosen ? fileProblem(chosen) : "";
    setError(problem);
    setFile(problem ? null : chosen);
  };

  const submit = async () => {
    setError("");
    if (source === "file" && !file) return setError("Choose a file first.");
    if (source === "text" && text.trim().length < MIN_TEXT)
      return setError(
        "Paste a little more: a few sentences about the project.",
      );
    if (source === "text" && text.trim().length > MAX_TEXT)
      return setError(
        "That is more than 60,000 characters. Paste the part about the work and the people it needs.",
      );
    try {
      const match = await create.mutateAsync(
        source === "file"
          ? {
              title: title.trim(),
              filename: file!.name.slice(-255),
              content_type: file!.type,
              data: await readBase64(file!),
            }
          : {
              title: title.trim(),
              text: source === "text" ? text.trim() : "",
            },
      );
      onCreated(match.id);
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <section className="panel match-panel">
      <div className="panel-heading">
        <div>
          <h2>Start with the project document</h2>
          <p>
            The roles and skills it asks for become a list you can correct
            before anyone is matched.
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
        <div className="segmented" role="group" aria-label="Document source">
          {(
            [
              ["file", "Upload a file", Upload],
              ["text", "Paste text", FileText],
              ["none", "Fill it in yourself", PencilLine],
            ] as const
          ).map(([value, label, Icon]) => (
            <button
              key={value}
              type="button"
              className={source === value ? "active" : ""}
              aria-pressed={source === value}
              onClick={() => {
                setSource(value);
                setError("");
              }}
            >
              <Icon size={13} aria-hidden="true" />
              {label}
            </button>
          ))}
        </div>
        {source === "file" && (
          <label>
            Project document
            <input
              type="file"
              accept=".pdf,.docx"
              aria-describedby={hintId}
              onChange={(e) => choose(e.target.files?.[0] ?? null)}
            />
            <small id={hintId}>
              {file
                ? `${file.name}, ${fileSize(file.size)}`
                : "PDF or Word (.docx), up to 10 MB. For a scan, paste the text instead."}
            </small>
          </label>
        )}
        {source === "text" && (
          <label>
            Project text
            <textarea
              className="match-text"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="What the project is, who it needs and which skills matter"
            />
          </label>
        )}
        <label>
          {source === "none" ? "Project title" : "Title (optional)"}
          <input
            value={title}
            maxLength={120}
            required={source === "none"}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={
              source === "none"
                ? "e.g. Store demand forecast"
                : "Taken from the document when left empty"
            }
          />
        </label>
        {source !== "none" && (
          <div className="form-note">
            <LockKeyhole size={16} aria-hidden="true" />
            {aiConnected
              ? "The text is read by the AI provider set up for this workspace. TeamPulse keeps the list of roles and skills, not the file or its text."
              : "No AI provider is set up for this workspace, so you will fill in the roles and skills yourself. The file is not kept."}
          </div>
        )}
        <FormError message={error} icon={<AlertCircle size={16} />} />
        <div className="form-actions">
          <SubmitButton busy={create.isPending}>
            {source === "none"
              ? "Start the list"
              : create.isPending
                ? "Reading the document…"
                : "Read the document"}
          </SubmitButton>
        </div>
      </form>
    </section>
  );
}
