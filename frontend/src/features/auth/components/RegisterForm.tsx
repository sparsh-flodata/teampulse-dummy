import { useState } from "react";
import { useForm } from "@tanstack/react-form";
import { ArrowRight, Hourglass, Loader2 } from "lucide-react";
import { z } from "zod";
import { FormError } from "@/components/ui";
import { bind, errorMessage } from "@/lib/forms";
import { signUp } from "../session";

/** Example domain shown in the pilot's demo hints. The server checks the workspace's own domains. */
export const COMPANY_DOMAIN = "flodataanalytics.com";

const registerSchema = z.object({
  name: z.string().trim().min(2, "Enter your full name."),
  email: z.email("Enter your work email."),
  password: z.string().min(12, "Use at least 12 characters."),
});

export function RegisterForm() {
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState("");
  const form = useForm({
    defaultValues: { name: "", email: "", password: "" },
    onSubmit: async ({ value }) => {
      setError("");
      try {
        const { name, email, password } = registerSchema.parse(value);
        setWaiting(await signUp(name, email, password));
      } catch (e) {
        setError(errorMessage(e));
      }
    },
  });
  if (waiting)
    return (
      <div className="info-strip tone-info" role="status">
        <Hourglass size={16} />
        <p>{waiting}</p>
      </div>
    );
  return (
    <form
      className="form"
      onSubmit={(e) => {
        e.preventDefault();
        void form.handleSubmit();
      }}
    >
      <label>
        Full name
        <form.Field name="name">
          {(f) => <input {...bind(f)} autoComplete="name" required />}
        </form.Field>
      </label>
      <label>
        Work email
        <form.Field name="email">
          {(f) => (
            <input
              {...bind(f)}
              type="email"
              autoComplete="username"
              placeholder="name@company.com"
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
              autoComplete="new-password"
              placeholder="At least 12 characters"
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
                Ask to join
                <ArrowRight size={17} />
              </>
            )}
          </button>
        )}
      </form.Subscribe>
    </form>
  );
}
