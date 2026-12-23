import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Building2, Mail, ShieldCheck } from "lucide-react";
import { FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import { hasEverywhere } from "@/features/workspace/permissions";
import {
  saveWorkspaceSettings,
  testEmail,
  workspaceSettingsQuery,
  type WorkspaceSettings,
} from "../api";
import "./onboarding.css";

function SettingsForm({
  current,
  canEdit,
}: {
  current: WorkspaceSettings;
  canEdit: boolean;
}) {
  const state = useWorkspace();
  const [value, setValue] = useState({
    ...current,
    allowed_domains: current.allowed_domains.join(", "),
    smtp_password: "",
  });
  const [error, setError] = useState("");
  const [testTo, setTestTo] = useState(state.user.email);
  const save = useWorkspaceMutation(
    saveWorkspaceSettings,
    "Workspace settings saved.",
  );
  const test = useWorkspaceMutation(testEmail, "Test email sent.");
  const set =
    (key: keyof typeof value) =>
    (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
      setValue((v) => ({ ...v, [key]: e.target.value }));
  return (
    <form
      className="workspace-settings"
      onSubmit={async (e) => {
        e.preventDefault();
        setError("");
        try {
          const { smtp_password, smtp_port, allowed_domains, ...rest } = value;
          await save.mutateAsync({
            company_name: rest.company_name,
            self_registration: rest.self_registration,
            google_signin: rest.google_signin,
            google_client_id: rest.google_client_id,
            smtp_host: rest.smtp_host,
            smtp_user: rest.smtp_user,
            smtp_from: rest.smtp_from,
            smtp_security: rest.smtp_security,
            smtp_port: Number(smtp_port) || 587,
            allowed_domains: allowed_domains.split(/[\s,]+/).filter(Boolean),
            ...(smtp_password ? { smtp_password } : {}),
          });
          setValue((v) => ({ ...v, smtp_password: "" }));
        } catch (err) {
          setError(errorMessage(err));
        }
      }}
    >
      <fieldset disabled={!canEdit}>
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2>Company and sign-up</h2>
              <p>Who can join this workspace, and how.</p>
            </div>
            <Building2 size={18} />
          </div>
          <div className="form-grid settings-body">
            <label>
              Company name
              <input
                value={value.company_name}
                onChange={set("company_name")}
              />
            </label>
            <label>
              Allowed email domains
              <input
                value={value.allowed_domains}
                onChange={set("allowed_domains")}
                placeholder="company.com"
              />
              <small>
                Only these addresses can be invited, imported or sign up.
              </small>
            </label>
            <label>
              New people join by
              <select
                value={value.self_registration}
                onChange={set("self_registration")}
              >
                <option value="off">Invitation only</option>
                <option value="approval">
                  Invitation, or signing up and waiting for approval
                </option>
              </select>
            </label>
          </div>
        </section>
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2>Sign in with Google</h2>
              <p>Optional. A password always works too.</p>
            </div>
            <ShieldCheck size={18} />
          </div>
          <div className="form-grid settings-body">
            <label>
              Google sign-in
              <select
                value={value.google_signin}
                onChange={set("google_signin")}
              >
                <option value="off">Off</option>
                <option value="on">On</option>
              </select>
            </label>
            <label>
              Google OAuth client ID
              <input
                value={value.google_client_id}
                onChange={set("google_client_id")}
                placeholder="….apps.googleusercontent.com"
              />
            </label>
          </div>
        </section>
        <section
          className={"panel" + (current.email_configured ? "" : " tone-amber")}
        >
          <div className="panel-heading">
            <div>
              <h2>Email (SMTP)</h2>
              <p>
                {current.email_configured
                  ? "Invitations are emailed through this server."
                  : "Not set up: invitations are links you copy and send yourself."}
              </p>
            </div>
            <Mail size={18} />
          </div>
          <div className="form-grid settings-body">
            <label>
              Server
              <input
                value={value.smtp_host}
                onChange={set("smtp_host")}
                placeholder="smtp.company.com"
              />
            </label>
            <label>
              Port
              <input
                value={value.smtp_port}
                onChange={set("smtp_port")}
                inputMode="numeric"
              />
            </label>
            <label>
              Security
              <select
                value={value.smtp_security}
                onChange={set("smtp_security")}
              >
                <option value="starttls">STARTTLS</option>
                <option value="ssl">SSL/TLS</option>
                <option value="none">None</option>
              </select>
            </label>
            <label>
              User name
              <input
                value={value.smtp_user}
                onChange={set("smtp_user")}
                autoComplete="off"
              />
            </label>
            <label>
              Password
              <input
                type="password"
                value={value.smtp_password}
                onChange={set("smtp_password")}
                autoComplete="new-password"
                placeholder={
                  current.smtp_password_set ? "Saved. Type to replace." : ""
                }
              />
            </label>
            <label>
              From address
              <input
                value={value.smtp_from}
                onChange={set("smtp_from")}
                placeholder="teampulse@company.com"
              />
            </label>
          </div>
          {current.email_configured && (
            <div className="row-actions settings-body">
              <input
                aria-label="Send a test email to"
                value={testTo}
                onChange={(e) => setTestTo(e.target.value)}
              />
              <button
                type="button"
                className="button small"
                disabled={test.isPending}
                onClick={async () => {
                  setError("");
                  try {
                    await test.mutateAsync(testTo);
                  } catch (err) {
                    setError(errorMessage(err));
                  }
                }}
              >
                Send a test email
              </button>
            </div>
          )}
        </section>
      </fieldset>
      <FormError message={error} />
      {canEdit && (
        <div className="row-actions">
          <button className="button primary small" disabled={save.isPending}>
            Save settings
          </button>
        </div>
      )}
    </form>
  );
}

export function WorkspaceSettingsPanel() {
  const state = useWorkspace();
  const query = useQuery(workspaceSettingsQuery());
  if (query.error) return <FormError message={errorMessage(query.error)} />;
  if (!query.data) return <p className="muted">Loading settings…</p>;
  return (
    <SettingsForm
      key={JSON.stringify(query.data)}
      current={query.data}
      canEdit={hasEverywhere(state.permissions, "settings.edit")}
    />
  );
}
