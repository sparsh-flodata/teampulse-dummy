import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Loader2, Square, Trash2, X } from "lucide-react";
import { FormError, Modal } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import type { DirectoryPerson } from "@/features/workspace/types";
import { decideSpace, forgetPerson, personKeptQuery, stopSpace } from "../api";
import { plural } from "../format";
import type { Forgotten, KnowledgeSpace } from "../types";

const NOTE_LIMIT = 300;

function NoteField({
  label,
  hint,
  value,
  onChange,
  placeholder,
}: {
  label: string;
  /** Who reads the note. */
  hint: string;
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
}) {
  const hintId = useId();
  return (
    <div className="kb-note-field">
      <label>
        {label}
        <textarea
          value={value}
          maxLength={NOTE_LIMIT}
          rows={3}
          placeholder={placeholder}
          aria-describedby={hintId}
          onChange={(e) => onChange(e.target.value)}
        />
      </label>
      <div className="kb-note-foot">
        <small id={hintId}>{hint}</small>
        <small className="kb-counter">
          {value.length}/{NOTE_LIMIT}
        </small>
      </div>
    </div>
  );
}

/** Decline a request, with an optional reason for the person who asked. */
export function DeclineDialog({
  space,
  onDecide,
  onClose,
}: {
  space: KnowledgeSpace;
  /** Called when the decision is sent. */
  onDecide: (id: number) => void;
  onClose: () => void;
}) {
  const [note, setNote] = useState("");
  const asker = space.requested_by;
  const decline = useWorkspaceMutation(
    decideSpace,
    `Declined. ${asker ?? "The person who asked"} is told, and TeamPulse doesn’t read “${space.name}”.`,
  );
  return (
    <Modal
      title={`Decline recording “${space.name}”?`}
      subtitle={`TeamPulse won’t read this space. ${asker ?? "The person who asked"} and the space are told.`}
      onClose={onClose}
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          onDecide(space.id);
          decline.mutate(
            { id: space.id, approve: false, note: note.trim() },
            { onSuccess: onClose },
          );
        }}
      >
        <NoteField
          label={asker ? `Reason for ${asker} (optional)` : "Reason (optional)"}
          hint={`Only ${asker ?? "the person who asked"} and administrators see this.`}
          value={note}
          onChange={setNote}
          placeholder="For example: this space is for social chat."
        />
        <FormError
          message={decline.error ? errorMessage(decline.error) : ""}
          icon={<AlertCircle size={16} />}
        />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <button className="button primary" disabled={decline.isPending}>
            {decline.isPending ? (
              <Loader2 size={15} className="spin" aria-hidden="true" />
            ) : (
              <X size={15} aria-hidden="true" />
            )}
            Decline request
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Stop recording a space: nothing new is read; what was kept is deleted on schedule. */
export function StopDialog({
  space,
  retention,
  onDecide,
  onClose,
}: {
  space: KnowledgeSpace;
  retention?: number;
  /** Called when the decision is sent. */
  onDecide: (id: number) => void;
  onClose: () => void;
}) {
  const [note, setNote] = useState("");
  const stop = useWorkspaceMutation(
    stopSpace,
    `Stopped. TeamPulse no longer reads “${space.name}”.`,
  );
  return (
    <Modal
      title={`Stop recording “${space.name}”?`}
      subtitle="Recording can start again only if someone in the space asks and an administrator approves."
      onClose={onClose}
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          onDecide(space.id);
          stop.mutate(
            { id: space.id, note: note.trim() },
            { onSuccess: onClose },
          );
        }}
      >
        <ul className="kb-consequences">
          <li>
            TeamPulse stops reading new messages in this space right away.
          </li>
          <li>The space is told who stopped it.</li>
          <li>
            The text of messages already kept is deleted within{" "}
            {retention ? plural(retention, "day") : "the usual period"}, as
            usual. Short notes on what was decided, finished or blocked stay.
          </li>
          <li>
            To delete what one person said now, use “Delete a person’s recorded
            messages”.
          </li>
        </ul>
        <NoteField
          label="Reason (optional)"
          hint="Only administrators see this."
          value={note}
          onChange={setNote}
          placeholder="For example: the project ended."
        />
        <FormError
          message={stop.error ? errorMessage(stop.error) : ""}
          icon={<AlertCircle size={16} />}
        />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            Keep recording
          </button>
          <button className="button kb-danger" disabled={stop.isPending}>
            {stop.isPending ? (
              <Loader2 size={15} className="spin" aria-hidden="true" />
            ) : (
              <Square size={13} aria-hidden="true" />
            )}
            Stop recording
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** "140 recorded messages and 12 notes made from them will be deleted." */
function whatGoes({ kept, notes }: { kept: number; notes: number }) {
  if (!kept)
    return `${plural(notes, "note")} made from their messages will be deleted. The text of the messages is already gone.`;
  return `${plural(kept, "recorded message")}${
    notes
      ? ` and ${plural(notes, "note")} made from ${kept === 1 ? "it" : "them"}`
      : ""
  } will be deleted.`;
}

/** Confirm deleting what one person said, after counting what there is. */
export function ForgetDialog({
  person,
  onClose,
  onDone,
}: {
  person: DirectoryPerson;
  onClose: () => void;
  onDone: (removed: Forgotten) => void;
}) {
  const count = useQuery(personKeptQuery(person.id));
  // The panel behind the dialog keeps the result, so there is no toast as well.
  const forget = useWorkspaceMutation(forgetPerson);
  const nothing = count.data?.kept === 0 && count.data.notes === 0;
  return (
    <Modal
      title={`Delete ${person.name}’s recorded messages?`}
      subtitle={
        (person.title ? person.title + ". " : "") + "This can’t be undone."
      }
      onClose={onClose}
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          forget.mutate(person.id, { onSuccess: onDone });
        }}
      >
        <div
          className={
            "kb-count-line" + (nothing ? " tone-neutral" : " tone-red")
          }
          aria-live="polite"
        >
          {count.isPending ? (
            <p>
              <Loader2 size={15} className="spin" aria-hidden="true" />
              Counting {person.name}’s recorded messages…
            </p>
          ) : count.error ? (
            <FormError
              message={
                "Couldn’t count their messages: " +
                errorMessage(count.error) +
                " You can still delete them."
              }
              icon={<AlertCircle size={16} />}
            />
          ) : nothing ? (
            <p>
              Nothing to delete: {person.name} has no recorded messages or notes
              left.
            </p>
          ) : (
            <p>
              <strong>{whatGoes(count.data)}</strong>
            </p>
          )}
        </div>
        {!nothing && (
          <ul className="kb-consequences">
            <li>
              The text of every message {person.name} sent in a recorded space
              is deleted now, and every note made from those messages.
            </li>
            <li>
              Only that a message was sent, by whom and when, stays. Other
              people’s messages are not touched.
            </li>
            <li>The deletion is noted in the audit log.</li>
          </ul>
        )}
        <FormError
          message={forget.error ? errorMessage(forget.error) : ""}
          icon={<AlertCircle size={16} />}
        />
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>
            {nothing ? "Close" : "Cancel"}
          </button>
          <button
            className="button kb-danger"
            disabled={forget.isPending || count.isPending || nothing}
          >
            {forget.isPending ? (
              <Loader2 size={15} className="spin" aria-hidden="true" />
            ) : (
              <Trash2 size={13} aria-hidden="true" />
            )}
            Delete messages and notes
          </button>
        </div>
      </form>
    </Modal>
  );
}
