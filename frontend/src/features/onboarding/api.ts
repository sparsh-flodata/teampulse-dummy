import { queryOptions } from "@tanstack/react-query";
import { api } from "@/lib/api/client";

// ---- Invites and sign-ups --------------------------------------------------------------------

export type PendingInvite = {
  employee_id: number;
  name: string;
  email: string;
  title: string;
  team_id: number;
  role: string;
  role_name: string;
  created_at: string;
  expires_at: string | null;
  expired: boolean;
  emailed: boolean;
  email_error: string;
  invited_by: string;
};

export type Signup = Omit<
  PendingInvite,
  "expires_at" | "expired" | "emailed" | "email_error" | "invited_by"
>;

export type InviteResult = {
  employee_id: number;
  invite_url: string;
  emailed: boolean;
  email_error: string;
  expires_at: string;
};

export const invitesQuery = () =>
  queryOptions({
    queryKey: ["invites"] as const,
    queryFn: () =>
      api.get<{ invites: PendingInvite[]; signups: Signup[] }>("/invites"),
  });

export type InviteInput = {
  name: string;
  email: string;
  title: string;
  team_id: number;
  manager_id: number | null;
  role: string;
  template_id: number | null;
  send: boolean;
};

export const createInvite = (body: InviteInput) =>
  api.post<InviteResult>("/invites", body);

export const resendInvite = ({ id, send }: { id: number; send: boolean }) =>
  api.post<InviteResult>(`/invites/${id}/resend`, { send });

export const revokeInvite = (id: number) => api.delete(`/invites/${id}`);

export const approveSignup = ({
  id,
  ...body
}: {
  id: number;
  role: string;
  team_id: number;
  manager_id: number | null;
  template_id: number | null;
}) => api.post(`/signups/${id}/approve`, body);

export const declineSignup = (id: number) => api.post(`/signups/${id}/decline`);

export const suggestTemplate = (teamId: number, role: string) =>
  api.get<{ template_id: number | null }>(
    `/checklist-templates/suggest?team_id=${teamId}&role=${encodeURIComponent(role)}`,
  );

// ---- Checklists ----------------------------------------------------------------------------------

export type OwnerKind = "new_hire" | "manager" | "person" | "role";

export type TemplateItem = {
  id?: number;
  title: string;
  owner_kind: OwnerKind;
  owner_ref: string;
  due_offset_days: number;
};

export type ChecklistTemplate = {
  id: number;
  name: string;
  description: string;
  archived: boolean;
  team_ids: number[];
  role_keys: string[];
  items: TemplateItem[];
};

export type ChecklistView = {
  id: number;
  employee_id: number;
  employee_name: string;
  name: string;
  started_on: string | null;
  completed_at: string | null;
  ended_early: boolean;
  done: number;
  total: number;
  can_end: boolean;
  items: {
    id: number;
    title: string;
    owner_kind: OwnerKind;
    owner: string;
    due_date: string | null;
    done: boolean;
    can_tick: boolean;
  }[];
};

export type OnboardingOverview = {
  mine: {
    checklist_id: number;
    item_id: number;
    title: string;
    employee_name: string;
    due_date: string | null;
  }[];
  checklists: ChecklistView[];
  templates: ChecklistTemplate[];
  can_manage_templates: boolean;
};

export const onboardingQuery = () =>
  queryOptions({
    queryKey: ["onboarding"] as const,
    queryFn: () => api.get<OnboardingOverview>("/onboarding"),
  });

export type TemplateInput = Omit<ChecklistTemplate, "id" | "archived">;

export const saveTemplate = ({
  id,
  ...body
}: TemplateInput & { id?: number }) =>
  id
    ? api.patch<ChecklistTemplate>(`/checklist-templates/${id}`, body)
    : api.post<ChecklistTemplate>("/checklist-templates", body);

export const archiveTemplate = (id: number) =>
  api.delete(`/checklist-templates/${id}`);

export const tickItem = ({ id, done }: { id: number; done: boolean }) =>
  api.post<ChecklistView>(`/onboarding/items/${id}`, { done });

export const finishChecklist = (id: number) =>
  api.post<ChecklistView>(`/onboarding/${id}/finish`);

// ---- Bulk import --------------------------------------------------------------------------------------

export type ImportRow = {
  row: number;
  email: string;
  name: string;
  action: "create" | "update" | "unchanged" | "reject";
  reasons: string[];
  changes: Record<string, string>;
  new_team: string;
  role: string | null;
  team: string;
};

export type ImportFile = { filename: string; data: string };

export const previewImport = (file: ImportFile) =>
  api.post<{ rows: ImportRow[]; counts: Record<string, number> }>(
    "/people-import/preview",
    file,
  );

export const applyImport = (file: ImportFile & { send_invites: boolean }) =>
  api.post<{
    created: number;
    updated: number;
    unchanged: number;
    rejected: { row: number; email: string; reasons: string[] }[];
    emails_sent: number;
  }>("/people-import/apply", file);

export async function readFile(file: File): Promise<ImportFile> {
  const buffer = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < buffer.length; i += 0x8000)
    binary += String.fromCharCode(...buffer.subarray(i, i + 0x8000));
  return { filename: file.name, data: btoa(binary) };
}

// ---- Offboarding --------------------------------------------------------------------------------------

export type OffboardingPreview = {
  employee_id: number;
  name: string;
  active: boolean;
  suggested_owner_id: number | null;
  open_work: { id: number; title: string; project: string; status: string }[];
  open_dependencies: { id: number; deliverable: string; status: string }[];
  direct_reports: { id: number; name: string; title: string }[];
};

export const offboardingQuery = (id: number) =>
  queryOptions({
    queryKey: ["employees", id, "offboarding"] as const,
    queryFn: () => api.get<OffboardingPreview>(`/employees/${id}/offboarding`),
  });

export const offboard = ({
  id,
  ...body
}: {
  id: number;
  end_date: string;
  reason: string;
  work_owner_id: number | null;
  reports_manager_id: number | null;
}) => api.post<{ moved: string[] }>(`/employees/${id}/offboard`, body);

// ---- Workspace settings -------------------------------------------------------------------------------

export type WorkspaceSettings = {
  company_name: string;
  allowed_domains: string[];
  self_registration: "off" | "approval";
  google_signin: "off" | "on";
  google_client_id: string;
  smtp_host: string;
  smtp_port: string;
  smtp_user: string;
  smtp_from: string;
  smtp_security: "starttls" | "ssl" | "none";
  smtp_password_set: boolean;
  email_configured: boolean;
};

export const workspaceSettingsQuery = () =>
  queryOptions({
    queryKey: ["workspace-settings"] as const,
    queryFn: () => api.get<WorkspaceSettings>("/workspace-settings"),
  });

export const saveWorkspaceSettings = (
  body: Partial<Omit<WorkspaceSettings, "smtp_port">> & {
    smtp_port?: number;
    smtp_password?: string;
  },
) => api.patch<WorkspaceSettings>("/workspace-settings", body);

export const testEmail = (to: string) =>
  api.post<{ sent: boolean }>("/workspace-settings/test-email", { to });
