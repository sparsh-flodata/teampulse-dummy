import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Check, Loader2, X } from "lucide-react";
import { Badge, Empty, FormError } from "@/components/ui";
import { ago } from "@/lib/format";
import { errorMessage } from "@/lib/forms";
import { useNow, useWorkspaceMutation } from "@/features/workspace/hooks";
import { cancelRequest, decideRequest, staffingQuery } from "../api";
import type { StaffingRequest } from "../types";

const RECENT = 5;

/** "as Data engineer", "for “Build the API”" or nothing. */
const purpose = (r: StaffingRequest) =>
  r.work_title
    ? ` for “${r.work_title}”`
    : r.role_title
      ? ` as ${r.role_title}`
      : "";

/** Requests waiting for this person's decision. Shown only when there are any. */
export function RequestsToDecide() {
  const { data } = useQuery(staffingQuery);
  if (!data?.to_decide.length) return null;
  return (
    <section className="panel match-panel match-decide tone-amber">
      <div className="panel-heading">
        <div>
          <h2>Waiting for your approval</h2>
          <p>
            Another manager wants these people on a project. They join only if
            you approve.
          </p>
        </div>
      </div>
      <ul className="match-requests">
        {data.to_decide.map((r) => (
          <DecideRow key={r.id} request={r} />
        ))}
      </ul>
    </section>
  );
}

function DecideRow({ request: r }: { request: StaffingRequest }) {
  const now = useNow();
  const [note, setNote] = useState("");
  const decide = useWorkspaceMutation(decideRequest, (_result, vars) =>
    vars.approve
      ? `${r.employee_name} joins ${r.project_name}.`
      : `Declined. ${r.requester_name} is told.`,
  );
  const answer = (approve: boolean) =>
    decide.mutate({ id: r.id, approve, note: note.trim() });
  const choosing = decide.isPending ? decide.variables.approve : null;
  return (
    <li>
      <p>
        <strong>{r.requester_name}</strong> wants{" "}
        <strong>{r.employee_name}</strong> on <strong>{r.project_name}</strong>
        {purpose(r)}.
      </p>
      {r.note && <p className="match-quote">{r.note}</p>}
      <small>{ago(r.created_at, now)}</small>
      {r.can_decide && (
        <div className="match-answer">
          <input
            value={note}
            maxLength={300}
            aria-label={`Note about ${r.employee_name} (optional)`}
            placeholder="Add a note (optional)"
            onChange={(e) => setNote(e.target.value)}
          />
          <button
            className="button small primary"
            disabled={decide.isPending}
            aria-label={`Approve ${r.employee_name} for ${r.project_name}`}
            onClick={() => answer(true)}
          >
            {choosing === true ? (
              <Loader2 size={13} className="spin" />
            ) : (
              <Check size={13} aria-hidden="true" />
            )}
            Approve
          </button>
          <button
            className="button small"
            disabled={decide.isPending}
            aria-label={`Decline ${r.employee_name} for ${r.project_name}`}
            onClick={() => answer(false)}
          >
            {choosing === false ? (
              <Loader2 size={13} className="spin" />
            ) : (
              <X size={13} aria-hidden="true" />
            )}
            Decline
          </button>
        </div>
      )}
      <FormError
        message={decide.error ? errorMessage(decide.error) : ""}
        icon={<AlertCircle size={16} />}
      />
    </li>
  );
}

/** The person's own requests and what became of them. */
export function MyRequests() {
  const { data, error, isPending, refetch } = useQuery(staffingQuery);
  const [all, setAll] = useState(false);
  const mine = [...(data?.mine ?? [])].sort(
    (a, b) =>
      Number(b.status === "Pending") - Number(a.status === "Pending") ||
      b.created_at.localeCompare(a.created_at),
  );
  return (
    <section className="panel match-panel">
      <div className="panel-heading">
        <div>
          <h2>Your requests</h2>
          <p>People you asked for from other reporting lines.</p>
        </div>
      </div>
      {isPending ? (
        <p className="match-loading">
          <Loader2 size={16} className="spin" aria-hidden="true" />
          Loading your requests…
        </p>
      ) : error && !data ? (
        <div className="match-inset">
          <FormError
            message={errorMessage(error)}
            icon={<AlertCircle size={16} />}
          />
          <button className="button small" onClick={() => void refetch()}>
            Try again
          </button>
        </div>
      ) : mine.length ? (
        <>
          <ul className="match-requests">
            {mine.slice(0, all ? undefined : RECENT).map((r) => (
              <MyRequestRow key={r.id} request={r} />
            ))}
          </ul>
          {mine.length > RECENT && (
            <div className="match-more">
              <button className="button small" onClick={() => setAll(!all)}>
                {all ? "Show fewer" : `Show all ${mine.length}`}
              </button>
            </div>
          )}
        </>
      ) : (
        <Empty
          title="No requests"
          description="When you choose someone outside your reporting line, their manager's answer shows here."
        />
      )}
    </section>
  );
}

function MyRequestRow({ request: r }: { request: StaffingRequest }) {
  const now = useNow();
  const cancel = useWorkspaceMutation(cancelRequest, "Request cancelled.");
  return (
    <li>
      <div className="match-request-head">
        <p>
          <strong>{r.employee_name}</strong> on{" "}
          <strong>{r.project_name}</strong>
          {purpose(r)}
        </p>
        {r.status === "Pending" ? (
          <Badge
            value={`Waiting for ${r.approver_name ?? "an administrator"}`}
            tone="amber"
          />
        ) : (
          <Badge
            value={r.status}
            tone={
              r.status === "Approved"
                ? "green"
                : r.status === "Declined"
                  ? "red"
                  : "neutral"
            }
          />
        )}
      </div>
      {r.decision_note && <p className="match-quote">{r.decision_note}</p>}
      <div className="match-request-head">
        <small>{ago(r.decided_at ?? r.created_at, now)}</small>
        {r.can_cancel && (
          <button
            className="text-button match-remove"
            disabled={cancel.isPending}
            aria-label={`Cancel the request for ${r.employee_name}`}
            onClick={() => cancel.mutate(r.id)}
          >
            Cancel request
          </button>
        )}
      </div>
      <FormError
        message={cancel.error ? errorMessage(cancel.error) : ""}
        icon={<AlertCircle size={16} />}
      />
    </li>
  );
}
