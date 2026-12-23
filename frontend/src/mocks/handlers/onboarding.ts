import { http, HttpResponse, type JsonBodyType } from "msw";
import { API, authUser, fail, unauthorized } from "../http";

const authed =
  (body: JsonBodyType) =>
  ({ request }: { request: Request }) =>
    authUser(request) === null ? unauthorized() : HttpResponse.json(body);

const needsBackend = () =>
  fail(501, "Invitations, onboarding and offboarding need the real backend.");

/** Read-only stand-ins: the mocked workspace has no invites or checklists. */
export const onboardingHandlers = [
  http.get(`${API}/auth/options`, () =>
    HttpResponse.json({
      company_name: "TeamPulse demo",
      self_registration: "off",
      google_client_id: null,
      setup_needed: false,
    }),
  ),
  http.get(`${API}/setup`, () =>
    HttpResponse.json({ needed: false, company_name: "TeamPulse demo" }),
  ),
  http.get(
    `${API}/onboarding`,
    authed({
      mine: [],
      checklists: [],
      templates: [],
      can_manage_templates: false,
    }),
  ),
  http.get(`${API}/invites`, authed({ invites: [], signups: [] })),
  http.get(`${API}/checklist-templates/suggest`, authed({ template_id: null })),
  http.get(
    `${API}/workspace-settings`,
    authed({
      company_name: "TeamPulse demo",
      allowed_domains: ["flodataanalytics.com"],
      self_registration: "off",
      google_signin: "off",
      google_client_id: "",
      smtp_host: "",
      smtp_port: "587",
      smtp_user: "",
      smtp_from: "",
      smtp_security: "starttls",
      smtp_password_set: false,
      email_configured: false,
    }),
  ),
  ...[
    "/invites",
    "/invites/:id/resend",
    "/signups/:id/approve",
    "/signups/:id/decline",
    "/people-import/preview",
    "/people-import/apply",
    "/checklist-templates",
    "/onboarding/items/:id",
    "/onboarding/:id/finish",
    "/employees/:id/offboard",
    "/workspace-settings/test-email",
  ].map((path) => http.post(`${API}${path}`, needsBackend)),
  http.patch(`${API}/workspace-settings`, needsBackend),
  http.get(`${API}/employees/:id/offboarding`, needsBackend),
];
