import { apiRequest } from "@/lib/api/client";
import {
  loginResponseSchema,
  tokenPairSchema,
  type LoginResponse,
  type TokenPair,
} from "./types";

export async function login(email: string, password: string) {
  const data = await apiRequest<unknown>("/auth/login", {
    method: "POST",
    body: { email, password },
    anonymous: true,
  });
  return loginResponseSchema.parse(data) as LoginResponse;
}

/** Self-registration: allowed company domains only, and the account waits for approval. */
export function register(name: string, email: string, password: string) {
  return apiRequest<{ pending: true; message: string }>("/auth/register", {
    method: "POST",
    body: { name, email, password },
    anonymous: true,
  });
}

export type AuthOptions = {
  company_name: string;
  self_registration: "off" | "approval";
  google_client_id: string | null;
  setup_needed: boolean;
};

export const authOptions = () =>
  apiRequest<AuthOptions>("/auth/options", { anonymous: true });

export type SetupInput = {
  code: string;
  company_name: string;
  allowed_domains: string[];
  team_name: string;
  name: string;
  email: string;
  title: string;
  password: string;
};

export async function setup(body: SetupInput) {
  const data = await apiRequest<unknown>("/setup", {
    method: "POST",
    body,
    anonymous: true,
  });
  return loginResponseSchema.parse(data) as LoginResponse;
}

export const inviteDetails = (token: string) =>
  apiRequest<{
    name: string;
    email: string;
    company_name: string;
    google_client_id: string | null;
  }>(`/invites/accept/${encodeURIComponent(token)}`, { anonymous: true });

export async function acceptInvite(token: string, password: string) {
  const data = await apiRequest<unknown>("/invites/accept", {
    method: "POST",
    body: { token, password },
    anonymous: true,
  });
  return loginResponseSchema.parse(data) as LoginResponse;
}

/** Google sign-in: a session, or a sign-up waiting for approval. */
export async function google(credential: string) {
  const data = await apiRequest<unknown>("/auth/google", {
    method: "POST",
    body: { credential },
    anonymous: true,
  });
  if (data && typeof data === "object" && "pending" in data)
    return data as { pending: true; message: string };
  return loginResponseSchema.parse(data) as LoginResponse;
}

/** Rotating refresh: the presented refresh token is revoked by the server. */
export async function refresh(refreshToken: string): Promise<TokenPair> {
  const data = await apiRequest<unknown>("/auth/refresh", {
    method: "POST",
    body: { refresh_token: refreshToken },
    anonymous: true,
  });
  return tokenPairSchema.parse(data);
}

export function logout(refreshToken: string) {
  return apiRequest<{ ok: boolean }>("/auth/logout", {
    method: "POST",
    body: { refresh_token: refreshToken },
    anonymous: true,
  });
}
