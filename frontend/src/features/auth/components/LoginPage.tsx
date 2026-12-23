import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useForm } from "@tanstack/react-form";
import { useNavigate } from "@tanstack/react-router";
import {
  Sparkles,
  ArrowRight,
  Activity,
  Check,
  ShieldCheck,
  Loader2,
} from "lucide-react";
import { z } from "zod";
import { FormError, Logo } from "@/components/ui";
import { bind, errorMessage } from "@/lib/forms";
import { useSelector } from "@tanstack/react-store";
import { Link } from "@tanstack/react-router";
import { authOptions } from "../api";
import { signIn, signInWithGoogle } from "../session";
import { authStore } from "../store";
import { AcceptInvite } from "./AcceptInvite";
import { GoogleButton } from "./GoogleButton";
import { RegisterForm } from "./RegisterForm";
import { SetupWizard } from "./SetupWizard";

const loginSchema = z.object({
  email: z.email("Enter your work email."),
  password: z.string().min(1, "Enter your password."),
});

const intro = {
  signin: "Sign in to find your team's rhythm.",
  add: "Add another account. You stay signed in to the others.",
  expired: "Your session ended. Sign in again to continue.",
};

export function LoginPage({
  mode = "signin",
  email,
  invite,
}: {
  mode?: "signin" | "add" | "expired";
  email?: string;
  /** Token from an invitation link. */
  invite?: string;
}) {
  const navigate = useNavigate();
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const options = useQuery({
    queryKey: ["auth", "options"],
    queryFn: authOptions,
    retry: false,
  }).data;
  const view = invite
    ? "invite"
    : options?.setup_needed
      ? "setup"
      : creating
        ? "creating"
        : "signin";
  const company = options?.company_name || "TeamPulse";
  const signedIn = useSelector(
    authStore,
    (s) => Object.keys(s.accounts).length > 0,
  );
  const form = useForm({
    defaultValues: {
      email:
        email ?? (mode === "add" ? "" : "nitish.kumar@flodataanalytics.com"),
      password: "",
    },
    onSubmit: async ({ value }) => {
      setError("");
      try {
        const { email, password } = loginSchema.parse(value);
        await signIn(email, password);
        await navigate({ to: "/" });
      } catch (e) {
        setError(errorMessage(e));
      }
    },
  });
  return (
    <div className="login-page">
      <div className="login-mobile-brand">
        <Logo />
        <span>Work, in sync.</span>
      </div>
      <div className="login-story">
        <Logo />
        <span className="login-kicker">A calmer way to work together</span>
        <h1>
          Great work starts
          <br />
          with a clear picture.
        </h1>
        <p>
          A shared understanding of what's moving,
          <br />
          what's waiting, and what's possible next.
        </p>
        <div className="login-art">
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
          <div className="orbit orbit-three" />
          <span className="orbit-core">
            <Activity size={45} />
          </span>
          <div className="floating-card float-one">
            <span className="mini-avatar">AR</span>
            <span>
              Dashboard integration<small>In progress · 65%</small>
            </span>
            <span className="tiny-dot" />
          </div>
          <div className="floating-card float-two">
            <Check className="green-text" size={22} />
            <span>
              One less blocker.<small>Your team is moving forward.</small>
            </span>
          </div>
          <div className="floating-card float-three">
            <Sparkles size={18} />
            <span>A little more clarity.</span>
          </div>
        </div>
        <span className="login-bottom">
          Built for people. Designed for progress.
        </span>
      </div>
      <div className="login-form-wrap">
        <div className="login-form">
          <span className="eyebrow">Welcome to {company}</span>
          <h2>
            {view === "setup"
              ? "Set up your workspace."
              : view === "invite"
                ? "You're invited."
                : view === "creating"
                  ? "Ask to join."
                  : "Good to see you."}
          </h2>
          <p>
            {view === "setup"
              ? "A few details, and your team can start."
              : view === "invite"
                ? "Choose a password to finish your account."
                : view === "creating"
                  ? "Use your work email. An administrator approves new accounts; you can sign in after that."
                  : intro[mode]}
          </p>
          {view === "setup" ? (
            <SetupWizard />
          ) : view === "invite" && invite ? (
            <AcceptInvite token={invite} />
          ) : view === "creating" ? (
            <RegisterForm />
          ) : (
            <form
              className="form"
              onSubmit={(e) => {
                e.preventDefault();
                void form.handleSubmit();
              }}
            >
              <label>
                Work email
                <form.Field name="email">
                  {(f) => (
                    <input
                      {...bind(f)}
                      type="email"
                      autoComplete="username"
                      required
                    />
                  )}
                </form.Field>
              </label>
              <label>
                Password
                <form.Field name="password">
                  {(f) => (
                    <input
                      {...bind(f)}
                      type="password"
                      autoComplete="current-password"
                      placeholder="Enter your workspace password"
                      required
                    />
                  )}
                </form.Field>
              </label>
              <FormError message={error} />
              <form.Subscribe selector={(s) => s.isSubmitting}>
                {(busy) => (
                  <button className="button primary" disabled={busy}>
                    {busy ? (
                      <Loader2 className="spin" size={17} />
                    ) : (
                      <>
                        Sign in
                        <ArrowRight size={17} />
                      </>
                    )}
                  </button>
                )}
              </form.Subscribe>
            </form>
          )}
          {view === "signin" && options?.google_client_id && (
            <GoogleButton
              clientId={options.google_client_id}
              onCredential={async (credential) => {
                setError("");
                try {
                  const waiting = await signInWithGoogle(credential);
                  if (waiting) setError(waiting);
                  else await navigate({ to: "/" });
                } catch (e) {
                  setError(errorMessage(e));
                }
              }}
            />
          )}
          {mode !== "expired" &&
            (view === "creating" ||
              (view === "signin" &&
                options?.self_registration === "approval")) && (
              <p className="login-switch">
                {creating ? "Already have an account?" : "New to TeamPulse?"}{" "}
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    setError("");
                    setCreating((c) => !c);
                  }}
                >
                  {creating ? "Sign in" : "Create an account"}
                </button>
              </p>
            )}
          {mode !== "signin" && signedIn && (
            <Link to="/" className="text-button login-back">
              Back to workspace
            </Link>
          )}
          {view === "signin" && (
            <div className="login-demo">
              <ShieldCheck size={19} />
              <div>
                <strong>Explore the local pilot</strong>
                <p>
                  Management: ujjwal@flodataanalytics.com
                  <br />
                  Manager: nitish.kumar@flodataanalytics.com
                  <br />
                  Employee: kapil.sharma@flodataanalytics.com
                  <br />
                  Use the demo password in your local .env file.
                </p>
              </div>
            </div>
          )}
          <span className="login-privacy">
            Work visibility, with trust at the center.
          </span>
        </div>
      </div>
    </div>
  );
}
