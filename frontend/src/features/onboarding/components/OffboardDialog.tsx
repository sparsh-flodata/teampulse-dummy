import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FormError, Modal } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import { offboard, offboardingQuery } from "../api";
import "./onboarding.css";

/** Guided offboarding: choose who takes the work and the reports, then mark the person as Left. */
export function OffboardDialog({
  personId,
  onClose,
}: {
  personId: number;
  onClose: () => void;
}) {
  const state = useWorkspace();
  const query = useQuery(offboardingQuery(personId));
  const [endDate, setEndDate] = useState(state.today);
  const [reason, setReason] = useState("");
  const [owner, setOwner] = useState<number | null>(null);
  const [manager, setManager] = useState<number | null>(null);
  const [error, setError] = useState("");
  const leave = useWorkspaceMutation(
    offboard,
    "Offboarding done. Their history stays in TeamPulse.",
  );
  const data = query.data;
  const people = state.directory.filter((p) => p.active && p.id !== personId);
  const leaders = people.filter((p) => p.can_lead);
  const workOwner = owner ?? data?.suggested_owner_id ?? null;
  const newManager = manager ?? data?.suggested_owner_id ?? null;
  const needsOwner =
    !!data && (data.open_work.length > 0 || data.open_dependencies.length > 0);
  const needsManager = !!data && data.direct_reports.length > 0;
  return (
    <Modal
      title={data ? `Offboard ${data.name}` : "Offboard"}
      subtitle="Their sign-in stops and check-ins end. Their record and history stay."
      onClose={onClose}
      wide
    >
      {query.error && <FormError message={errorMessage(query.error)} />}
      {data && (
        <form
          className="form offboard-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setError("");
            try {
              await leave.mutateAsync({
                id: personId,
                end_date: endDate,
                reason,
                work_owner_id: needsOwner ? workOwner : null,
                reports_manager_id: needsManager ? newManager : null,
              });
              onClose();
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
        >
          <div className="form-grid">
            <label>
              Last day
              <input
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                required
              />
            </label>
            <label>
              Reason (optional)
              <input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={300}
              />
            </label>
          </div>
          <section
            className={"panel " + (needsOwner ? "tone-amber" : "tone-green")}
          >
            <div className="panel-heading">
              <div>
                <h2>Open work</h2>
                <p>
                  {needsOwner
                    ? `${data.open_work.length} open commitment(s) and ${data.open_dependencies.length} open dependency(ies) move to one person. They confirm each commitment again.`
                    : "Nothing open to move."}
                </p>
              </div>
            </div>
            {needsOwner && (
              <div className="settings-body">
                <ul className="offboard-list">
                  {data.open_work.map((w) => (
                    <li key={w.id}>
                      {w.title}{" "}
                      <small>
                        · {w.project} · {w.status}
                      </small>
                    </li>
                  ))}
                  {data.open_dependencies.map((d) => (
                    <li key={"d" + d.id}>
                      Dependency: {d.deliverable} <small>· {d.status}</small>
                    </li>
                  ))}
                </ul>
                <label>
                  New owner
                  <select
                    value={workOwner ?? ""}
                    onChange={(e) => setOwner(Number(e.target.value) || null)}
                    required
                  >
                    <option value="">Choose a person…</option>
                    {people.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} · {p.title}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            )}
          </section>
          <section
            className={"panel " + (needsManager ? "tone-amber" : "tone-green")}
          >
            <div className="panel-heading">
              <div>
                <h2>Direct reports</h2>
                <p>
                  {needsManager
                    ? data.direct_reports.map((r) => r.name).join(", ")
                    : "No direct reports."}
                </p>
              </div>
            </div>
            {needsManager && (
              <div className="settings-body">
                <label>
                  New manager
                  <select
                    value={newManager ?? ""}
                    onChange={(e) => setManager(Number(e.target.value) || null)}
                    required
                  >
                    <option value="">Choose a manager…</option>
                    {leaders.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} · {p.title}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            )}
          </section>
          <FormError message={error} />
          <div className="row-actions">
            <button type="button" className="button small" onClick={onClose}>
              Cancel
            </button>
            <button
              className="button primary small danger"
              disabled={leave.isPending}
            >
              Offboard {data.name}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}
