import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, Mail, UserCheck, UserPlus } from "lucide-react";
import { Badge, FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { showToast } from "@/lib/ui-store";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import { hasEverywhere } from "@/features/workspace/permissions";
import {
  approveSignup,
  createInvite,
  declineSignup,
  invitesQuery,
  resendInvite,
  revokeInvite,
  suggestTemplate,
  type ChecklistTemplate,
  type InviteResult,
  type Signup,
} from "../api";

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    showToast("Invitation link copied.");
  } catch {
    window.prompt("Copy the invitation link:", text);
  }
}

/** Team, manager, role and checklist pickers shared by the invite form and sign-up approval. */
function PlacementFields({
  value,
  onChange,
  templates,
}: {
  value: {
    team_id: number;
    manager_id: number | null;
    role: string;
    template_id: number | null;
  };
  onChange: (next: Partial<typeof value>) => void;
  templates: ChecklistTemplate[];
}) {
  const state = useWorkspace();
  const everywhere = hasEverywhere(state.permissions, "employees.create");
  const leaders = state.directory.filter((p) => p.active && p.can_lead);
  const roles = state.roles.filter((r) => r.assignable);
  const { team_id, role } = value;
  useEffect(() => {
    if (!team_id) return;
    let live = true;
    suggestTemplate(team_id, role)
      .then((s) => live && onChange({ template_id: s.template_id }))
      .catch(() => undefined);
    return () => {
      live = false;
    };
    // Suggest again only when team or role change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [team_id, role]);
  return (
    <>
      <label>
        Team
        <select
          value={value.team_id || ""}
          disabled={!everywhere}
          onChange={(e) => onChange({ team_id: Number(e.target.value) })}
        >
          {state.teams.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Manager
        <select
          value={value.manager_id ?? ""}
          disabled={!everywhere}
          onChange={(e) =>
            onChange({ manager_id: Number(e.target.value) || null })
          }
        >
          <option value="">No manager</option>
          {leaders.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Role
        <select
          value={value.role}
          disabled={!everywhere}
          onChange={(e) => onChange({ role: e.target.value })}
        >
          {roles.map((r) => (
            <option key={r.key} value={r.key}>
              {r.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Onboarding checklist
        <select
          value={value.template_id ?? ""}
          onChange={(e) =>
            onChange({ template_id: Number(e.target.value) || null })
          }
        >
          <option value="">No checklist</option>
          {templates
            .filter((t) => !t.archived)
            .map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
        </select>
      </label>
    </>
  );
}

function InviteForm({ templates }: { templates: ChecklistTemplate[] }) {
  const state = useWorkspace();
  const everywhere = hasEverywhere(state.permissions, "employees.create");
  const blank = {
    name: "",
    email: "",
    title: "",
    team_id: state.user.team_id,
    manager_id: everywhere ? null : state.user.id,
    role: "employee",
    template_id: null as number | null,
    send: true,
  };
  const [value, setValue] = useState(blank);
  const [result, setResult] = useState<InviteResult | null>(null);
  const [error, setError] = useState("");
  const invite = useWorkspaceMutation(createInvite, (r) =>
    r.emailed ? "Invitation sent." : "Invitation created. Copy the link.",
  );
  return (
    <section className="panel">
      <div className="panel-heading">
        <div>
          <h2>Invite someone</h2>
          <p>
            They get a link to set their password. Until then they have no
            access. Links work for 7 days.
          </p>
        </div>
        <UserPlus size={18} />
      </div>
      <form
        className="form-grid invite-form"
        onSubmit={async (e) => {
          e.preventDefault();
          setError("");
          try {
            setResult(await invite.mutateAsync(value));
            setValue(blank);
          } catch (err) {
            setError(errorMessage(err));
          }
        }}
      >
        <label>
          Full name
          <input
            value={value.name}
            onChange={(e) => setValue({ ...value, name: e.target.value })}
            required
          />
        </label>
        <label>
          Work email
          <input
            type="email"
            value={value.email}
            onChange={(e) => setValue({ ...value, email: e.target.value })}
            required
          />
        </label>
        <label>
          Job title
          <input
            value={value.title}
            onChange={(e) => setValue({ ...value, title: e.target.value })}
          />
        </label>
        <PlacementFields
          value={value}
          templates={templates}
          onChange={(next) => setValue((v) => ({ ...v, ...next }))}
        />
        <label className="checkbox">
          <input
            type="checkbox"
            checked={value.send}
            onChange={(e) => setValue({ ...value, send: e.target.checked })}
          />
          Email the invitation now
        </label>
        <div className="row-actions">
          <button className="button primary small" disabled={invite.isPending}>
            Invite
          </button>
        </div>
      </form>
      <FormError message={error} />
      {result && (
        <div
          className={
            "info-strip " + (result.emailed ? "tone-green" : "tone-amber")
          }
          role="status"
        >
          <Mail size={16} />
          <p>
            {result.emailed
              ? "The invitation email is on its way."
              : result.email_error || "The invitation was not emailed."}{" "}
            <button
              type="button"
              className="text-button"
              onClick={() => copy(result.invite_url)}
            >
              Copy the link
            </button>
          </p>
        </div>
      )}
    </section>
  );
}

function SignupRow({
  signup,
  templates,
}: {
  signup: Signup;
  templates: ChecklistTemplate[];
}) {
  const [value, setValue] = useState({
    team_id: signup.team_id,
    manager_id: null as number | null,
    role: signup.role,
    template_id: null as number | null,
  });
  const [error, setError] = useState("");
  const approve = useWorkspaceMutation(
    approveSignup,
    `${signup.name} can sign in now.`,
  );
  const decline = useWorkspaceMutation(declineSignup, "Sign-up declined.");
  const run = async (action: () => Promise<unknown>) => {
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  return (
    <li className="signup-row tone-amber">
      <div>
        <strong>{signup.name}</strong>
        <small>{signup.email}</small>
      </div>
      <div className="form-grid">
        <PlacementFields
          value={value}
          templates={templates}
          onChange={(next) => setValue((v) => ({ ...v, ...next }))}
        />
      </div>
      <FormError message={error} />
      <div className="row-actions">
        <button
          className="button small"
          disabled={decline.isPending}
          onClick={() => run(() => decline.mutateAsync(signup.employee_id))}
        >
          Decline
        </button>
        <button
          className="button primary small"
          disabled={approve.isPending}
          onClick={() =>
            run(() => approve.mutateAsync({ id: signup.employee_id, ...value }))
          }
        >
          Approve
        </button>
      </div>
    </li>
  );
}

export function InvitesSection({
  templates,
}: {
  templates: ChecklistTemplate[];
}) {
  const state = useWorkspace();
  const query = useQuery(invitesQuery());
  const resend = useWorkspaceMutation(resendInvite);
  const revoke = useWorkspaceMutation(revokeInvite, "Invitation withdrawn.");
  const [error, setError] = useState("");
  const teams = new Map(state.teams.map((t) => [t.id, t.name]));
  const run = async (action: () => Promise<unknown>) => {
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  const data = query.data;
  return (
    <>
      <InviteForm templates={templates} />
      {data && data.signups.length > 0 && (
        <section className="panel tone-amber">
          <div className="panel-heading">
            <div>
              <h2>Waiting for approval</h2>
              <p>People who asked to join. They cannot sign in yet.</p>
            </div>
            <UserCheck size={18} />
          </div>
          <ul className="signup-list">
            {data.signups.map((s) => (
              <SignupRow key={s.employee_id} signup={s} templates={templates} />
            ))}
          </ul>
        </section>
      )}
      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>Open invitations</h2>
            <p>Invited people who have not joined yet.</p>
          </div>
          <Mail size={18} />
        </div>
        <FormError
          message={error || (query.error ? errorMessage(query.error) : "")}
        />
        {!data || data.invites.length === 0 ? (
          <p className="panel-empty">No open invitations.</p>
        ) : (
          <ul className="invite-list">
            {data.invites.map((inv) => (
              <li
                key={inv.employee_id}
                className={
                  inv.expired ? "tone-red" : inv.email_error ? "tone-amber" : ""
                }
              >
                <span>
                  <strong>{inv.name}</strong>
                  <small>
                    {inv.email} · {inv.role_name} ·{" "}
                    {teams.get(inv.team_id) ?? ""}
                    {inv.invited_by && ` · by ${inv.invited_by}`}
                  </small>
                </span>
                <Badge
                  value={
                    inv.expired
                      ? "Expired"
                      : inv.emailed
                        ? "Emailed"
                        : "Link only"
                  }
                  tone={inv.expired ? "red" : inv.emailed ? "green" : "amber"}
                />
                <span className="row-actions">
                  <button
                    className="button small"
                    title="Makes a new link; the old one stops working"
                    onClick={() =>
                      run(async () => {
                        const r = await resend.mutateAsync({
                          id: inv.employee_id,
                          send: false,
                        });
                        await copy(r.invite_url);
                      })
                    }
                  >
                    <Copy size={13} /> New link
                  </button>
                  <button
                    className="button small"
                    onClick={() =>
                      run(async () => {
                        const r = await resend.mutateAsync({
                          id: inv.employee_id,
                          send: true,
                        });
                        showToast(
                          r.emailed
                            ? "Invitation emailed again."
                            : r.email_error,
                        );
                      })
                    }
                  >
                    <Mail size={13} /> Email again
                  </button>
                  <button
                    className="button small danger"
                    onClick={() =>
                      run(() => revoke.mutateAsync(inv.employee_id))
                    }
                  >
                    Withdraw
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
