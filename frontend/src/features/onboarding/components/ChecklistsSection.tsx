import { useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ListChecks,
} from "lucide-react";
import { Badge, FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import {
  finishChecklist,
  tickItem,
  type ChecklistView,
  type OnboardingOverview,
} from "../api";

const due = (d: string | null) =>
  d
    ? new Date(d + "T00:00:00").toLocaleDateString(undefined, {
        day: "numeric",
        month: "short",
      })
    : "";

function ChecklistCard({ checklist }: { checklist: ChecklistView }) {
  const [open, setOpen] = useState(!checklist.completed_at);
  const [error, setError] = useState("");
  const tick = useWorkspaceMutation(tickItem);
  const finish = useWorkspaceMutation(finishChecklist, "Onboarding ended.");
  const today = new Date().toISOString().slice(0, 10);
  const late = checklist.items.some(
    (i) => !i.done && i.due_date && i.due_date < today,
  );
  const tone = checklist.completed_at ? "green" : late ? "red" : "neutral";
  const run = async (action: () => Promise<unknown>) => {
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  return (
    <li className={"checklist-card tone-" + tone}>
      <button className="checklist-head" onClick={() => setOpen((o) => !o)}>
        {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        <span>
          <strong>{checklist.employee_name}</strong>
          <small>{checklist.name}</small>
        </span>
        <span className="checklist-progress" aria-hidden="true">
          <span
            style={{
              width: `${checklist.total ? (100 * checklist.done) / checklist.total : 0}%`,
            }}
          />
        </span>
        <Badge
          value={
            checklist.completed_at
              ? checklist.ended_early
                ? "Ended early"
                : "Done"
              : !checklist.started_on
                ? "Starts when they join"
                : late
                  ? "Late items"
                  : `${checklist.done} of ${checklist.total}`
          }
          tone={tone}
        />
      </button>
      {open && (
        <div className="checklist-body">
          <ul>
            {checklist.items.map((item) => (
              <li
                key={item.id}
                className={
                  item.done
                    ? "done"
                    : item.due_date && item.due_date < today
                      ? "late"
                      : ""
                }
              >
                <label>
                  <input
                    type="checkbox"
                    checked={item.done}
                    disabled={!item.can_tick || tick.isPending}
                    onChange={(e) =>
                      run(() =>
                        tick.mutateAsync({
                          id: item.id,
                          done: e.target.checked,
                        }),
                      )
                    }
                  />
                  <span>{item.title}</span>
                </label>
                <small>
                  {item.owner}
                  {item.due_date && ` · due ${due(item.due_date)}`}
                </small>
              </li>
            ))}
          </ul>
          <FormError message={error} />
          {checklist.can_end && (
            <div className="row-actions">
              <button
                className="button small"
                disabled={finish.isPending}
                onClick={() => run(() => finish.mutateAsync(checklist.id))}
              >
                End onboarding now
              </button>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

export function ChecklistsSection({ data }: { data: OnboardingOverview }) {
  const tick = useWorkspaceMutation(tickItem, "Done. Thank you.");
  const active = data.checklists.filter((c) => !c.completed_at);
  const finished = data.checklists.filter((c) => c.completed_at);
  return (
    <>
      <section
        className={
          "panel onboarding-mine" + (data.mine.length ? " tone-amber" : "")
        }
      >
        <div className="panel-heading">
          <div>
            <h2>Your onboarding tasks</h2>
            <p>
              {data.mine.length
                ? "Items from onboarding checklists that are yours to do."
                : "Nothing to do for onboarding right now."}
            </p>
          </div>
          <CheckCircle2 size={18} />
        </div>
        {data.mine.length > 0 && (
          <ul className="onboarding-list">
            {data.mine.map((item) => (
              <li key={item.item_id}>
                <span>
                  <strong>{item.title}</strong>
                  <small>
                    For {item.employee_name}
                    {item.due_date && ` · due ${due(item.due_date)}`}
                  </small>
                </span>
                <button
                  className="button small"
                  disabled={tick.isPending}
                  onClick={() => tick.mutate({ id: item.item_id, done: true })}
                >
                  Mark done
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>Onboardings</h2>
            <p>
              New people and their checklists. When every item is done, the
              person becomes Active and daily check-ins start.
            </p>
          </div>
          <ListChecks size={18} />
        </div>
        {data.checklists.length === 0 ? (
          <p className="panel-empty">No onboardings to show.</p>
        ) : (
          <ul className="checklist-list">
            {[...active, ...finished.slice(0, 10)].map((c) => (
              <ChecklistCard key={c.id} checklist={c} />
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
