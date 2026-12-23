import { useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { ArrowRight, KeyRound, Loader2 } from "lucide-react";
import { FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { finishSetup } from "../session";
import "@/features/onboarding/components/onboarding.css";

/** First run: the one-time code from the server log unlocks the first super-admin account. */
export function SetupWizard() {
  const navigate = useNavigate();
  const [value, setValue] = useState({
    code: "",
    company_name: "",
    allowed_domains: "",
    team_name: "Management",
    name: "",
    email: "",
    title: "Administrator",
    password: "",
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set =
    (key: keyof typeof value) => (e: React.ChangeEvent<HTMLInputElement>) =>
      setValue((v) => ({ ...v, [key]: e.target.value }));
  return (
    <form
      className="form setup-wizard"
      onSubmit={async (e) => {
        e.preventDefault();
        setError("");
        setBusy(true);
        try {
          await finishSetup({
            ...value,
            allowed_domains: value.allowed_domains
              .split(/[\s,]+/)
              .map((d) => d.trim())
              .filter(Boolean),
          });
          await navigate({ to: "/" });
        } catch (err) {
          setError(errorMessage(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="info-strip tone-info">
        <KeyRound size={16} />
        <p>
          This workspace is new. Enter the one-time setup code from the server
          log, then create the first super-admin account.
        </p>
      </div>
      <label>
        Setup code
        <input
          value={value.code}
          onChange={set("code")}
          placeholder="ABCD-1234"
          autoComplete="off"
          required
        />
      </label>
      <label>
        Company name
        <input
          value={value.company_name}
          onChange={set("company_name")}
          required
        />
      </label>
      <label>
        Allowed email domains
        <input
          value={value.allowed_domains}
          onChange={set("allowed_domains")}
          placeholder="company.com, company.co.uk"
        />
        <small>Only these addresses can be invited or sign up.</small>
      </label>
      <label>
        First team
        <input value={value.team_name} onChange={set("team_name")} />
      </label>
      <label>
        Your name
        <input
          value={value.name}
          onChange={set("name")}
          autoComplete="name"
          required
        />
      </label>
      <label>
        Your work email
        <input
          type="email"
          value={value.email}
          onChange={set("email")}
          autoComplete="username"
          required
        />
      </label>
      <label>
        Your job title
        <input value={value.title} onChange={set("title")} />
      </label>
      <label>
        Password
        <input
          type="password"
          value={value.password}
          onChange={set("password")}
          minLength={12}
          autoComplete="new-password"
          placeholder="At least 12 characters"
          required
        />
      </label>
      <FormError message={error} />
      <button className="button primary" disabled={busy}>
        {busy ? (
          <Loader2 className="spin" size={17} />
        ) : (
          <>
            Set up the workspace
            <ArrowRight size={17} />
          </>
        )}
      </button>
    </form>
  );
}
