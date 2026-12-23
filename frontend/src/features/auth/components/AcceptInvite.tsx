import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { ArrowRight, Loader2 } from "lucide-react";
import { FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { inviteDetails } from "../api";
import { acceptInvite, signInWithGoogle } from "../session";
import { GoogleButton } from "./GoogleButton";

/** An invitation link: the new person sets their password (or uses Google) and is signed in. */
export function AcceptInvite({ token }: { token: string }) {
  const navigate = useNavigate();
  const details = useQuery({
    queryKey: ["invite", token],
    queryFn: () => inviteDetails(token),
    retry: false,
  });
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  if (details.error) return <FormError message={errorMessage(details.error)} />;
  if (!details.data) return <p className="muted">Checking your invitation…</p>;
  const info = details.data;
  return (
    <form
      className="form"
      onSubmit={async (e) => {
        e.preventDefault();
        setError("");
        setBusy(true);
        try {
          await acceptInvite(token, password);
          await navigate({ to: "/" });
        } catch (err) {
          setError(errorMessage(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <p>
        Hello <strong>{info.name}</strong>. Set a password for{" "}
        <strong>{info.email}</strong> to join {info.company_name || "your team"}
        .
      </p>
      <label>
        Password
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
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
            Join the workspace
            <ArrowRight size={17} />
          </>
        )}
      </button>
      {info.google_client_id && (
        <GoogleButton
          clientId={info.google_client_id}
          onCredential={async (credential) => {
            try {
              const waiting = await signInWithGoogle(credential);
              if (waiting) setError(waiting);
              else await navigate({ to: "/" });
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
        />
      )}
    </form>
  );
}
