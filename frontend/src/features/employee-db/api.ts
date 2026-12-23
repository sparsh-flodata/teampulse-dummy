import { queryOptions } from "@tanstack/react-query";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";

/** Profile fields follow the employee profile permission, HR fields the HR fields one. */
export type Tier = "profile" | "hr";
export type FieldKind = "text" | "number" | "date" | "choice";

export type RecordValue = string | number | null;

export type CustomValue = {
  field_id: number;
  label: string;
  kind: FieldKind;
  options: string[];
  tier: Tier;
  value: string;
};

export type EmployeeRecord = {
  /** Only the fields of the tiers the viewer may see. */
  fields: Partial<Record<FieldName, RecordValue>>;
  custom: CustomValue[];
  can_edit: boolean;
  /** The tiers the viewer may change. */
  editable: Tier[];
};

export type FieldName =
  | "phone"
  | "location"
  | "department"
  | "employee_code"
  | "employment_type"
  | "start_date"
  | "end_date"
  | "status"
  | "total_experience_years";

export const EMPLOYMENT_TYPES = [
  { value: "full_time", label: "Full-time" },
  { value: "contract", label: "Contract" },
  { value: "intern", label: "Intern" },
];

/** The other statuses are set by invites and offboarding, not by hand. */
export const EDITABLE_STATUSES = ["Onboarding", "Active", "On leave"];

type FieldInfo = {
  name: FieldName;
  label: string;
  tier: Tier;
  kind: "text" | "tel" | "date" | "number" | "employment" | "status";
  max?: number;
};

export const RECORD_FIELDS: FieldInfo[] = [
  { name: "phone", label: "Phone", tier: "profile", kind: "tel", max: 40 },
  {
    name: "location",
    label: "Work location",
    tier: "profile",
    kind: "text",
    max: 120,
  },
  {
    name: "department",
    label: "Department",
    tier: "profile",
    kind: "text",
    max: 120,
  },
  {
    name: "employee_code",
    label: "Employee ID",
    tier: "hr",
    kind: "text",
    max: 40,
  },
  {
    name: "employment_type",
    label: "Employment",
    tier: "hr",
    kind: "employment",
  },
  { name: "status", label: "Status", tier: "hr", kind: "status" },
  { name: "start_date", label: "Start date", tier: "hr", kind: "date" },
  { name: "end_date", label: "End date", tier: "hr", kind: "date" },
  {
    name: "total_experience_years",
    label: "Total experience (years)",
    tier: "hr",
    kind: "number",
  },
];

export const recordQuery = (personId: number) =>
  queryOptions({
    queryKey: queryKeys.personRecord(personId),
    queryFn: () => api.get<EmployeeRecord>(`/people/${personId}/record`),
  });

export type RecordInput = Partial<Record<FieldName, string>> & {
  custom?: { field_id: number; value: string }[];
};

/** An emptied date or number arrives as "" and clears the field. */
export const updateRecord = ({
  personId,
  ...body
}: RecordInput & { personId: number }) =>
  api.patch<EmployeeRecord>(`/people/${personId}/record`, body);

// ---- Custom fields (administrators)

export type CustomField = {
  id: number;
  label: string;
  kind: FieldKind;
  options: string[];
  tier: Tier;
  archived: boolean;
};

export const KIND_LABELS: Record<FieldKind, string> = {
  text: "Text",
  number: "Number",
  date: "Date",
  choice: "Choice",
};
export const TIER_LABELS: Record<Tier, string> = {
  profile: "Profile",
  hr: "HR",
};

export const customFieldsQuery = queryOptions({
  queryKey: queryKeys.customFields,
  queryFn: () => api.get<CustomField[]>("/custom-fields"),
});

export const customFieldSchema = z
  .object({
    label: z.string().trim().min(1, "Name the field.").max(80),
    kind: z.enum(["text", "number", "date", "choice"]),
    /** One option per line or separated by commas. */
    options: z.string().transform((v) =>
      v
        .split(/[\n,]/)
        .map((o) => o.trim())
        .filter(Boolean),
    ),
    tier: z.enum(["profile", "hr"]),
  })
  .refine((f) => f.kind !== "choice" || f.options.length > 0, {
    message: "Add at least one option to choose from.",
  })
  .transform((f) => (f.kind === "choice" ? f : { ...f, options: [] }));
export type CustomFieldInput = z.output<typeof customFieldSchema>;

export const createCustomField = (body: CustomFieldInput) =>
  api.post<CustomField[]>("/custom-fields", body);

export const archiveCustomField = ({
  id,
  archived,
}: {
  id: number;
  archived: boolean;
}) => api.patch<CustomField[]>(`/custom-fields/${id}`, { archived });
