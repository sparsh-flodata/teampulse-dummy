import { queryOptions } from "@tanstack/react-query";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { wholeNumberField } from "@/lib/forms";
import type {
  MatchFilters,
  MatchSummary,
  MatchView,
  ProjectNeeds,
  SelectResult,
  StaffingInbox,
  StaffingRequest,
} from "./types";

export const NO_FILTERS: MatchFilters = {
  team_ids: [],
  available_only: false,
  factor: "",
  min_score: null,
};

export const matchesQuery = queryOptions({
  queryKey: ["matches"] as const,
  queryFn: () => api.get<MatchSummary[]>("/matches"),
});

function filterParams(f: MatchFilters) {
  const params = new URLSearchParams();
  f.team_ids.forEach((id) => params.append("team_ids", String(id)));
  if (f.available_only) params.set("available_only", "true");
  if (f.factor) params.set("factor", f.factor);
  if (f.factor && f.min_score !== null)
    params.set("min_score", String(f.min_score));
  const text = params.toString();
  return text ? "?" + text : "";
}

export const matchQuery = (matchId: number, filters: MatchFilters) =>
  queryOptions({
    queryKey: ["matches", matchId, filters] as const,
    queryFn: () =>
      api.get<MatchView>(`/matches/${matchId}${filterParams(filters)}`),
    // Changing a filter keeps the list on screen until the new one arrives.
    placeholderData: (previous) =>
      previous?.id === matchId ? previous : undefined,
  });

export const skillsQuery = queryOptions({
  queryKey: ["skills"] as const,
  queryFn: () =>
    api.get<{ id: number; key: string; name: string }[]>("/skills"),
  staleTime: 5 * 60_000,
});

export const staffingQuery = queryOptions({
  queryKey: ["staffing-requests"] as const,
  queryFn: () => api.get<StaffingInbox>("/staffing-requests"),
  refetchInterval: 15_000,
});

export type DocumentInput = {
  title: string;
  text?: string;
  filename?: string;
  content_type?: string;
  /** The file, base64. */
  data?: string;
};

export const createMatch = (body: DocumentInput) =>
  api.post<MatchView>("/matches", body);

export type NeedsInput = { title: string; needs: ProjectNeeds };

export const saveNeeds = ({ id, ...body }: NeedsInput & { id: number }) =>
  api.patch<MatchView>(`/matches/${id}`, body);

/** Saves the list, then scores everyone against it. */
export async function saveAndRun(vars: NeedsInput & { id: number }) {
  await saveNeeds(vars);
  return api.post<MatchView>(`/matches/${vars.id}/run`);
}

export type Pick = { role_id: string; employee_id: number };

export type SelectInput = { id: number; picks: Pick[] } & (
  | { project_id: number }
  | { project: { name: string; description: string; team_id: number } }
);

export const selectPeople = ({ id, ...body }: SelectInput) =>
  api.post<SelectResult>(`/matches/${id}/select`, body);

export const decideRequest = ({
  id,
  ...body
}: {
  id: number;
  approve: boolean;
  note: string;
}) => api.post<StaffingRequest>(`/staffing-requests/${id}/decide`, body);

export const cancelRequest = (id: number) =>
  api.post<StaffingRequest>(`/staffing-requests/${id}/cancel`);

// ---- Forms --------------------------------------------------------------------------

const skillNeed = z.object({
  skill: z.string().trim().min(1, "Name each skill, or remove it.").max(80),
  min_level: z.coerce.number().int().min(1).max(5),
  importance: z.enum(["required", "preferred"]),
});

const roleNeed = z
  .object({
    role_id: z.string().min(1).max(20),
    title: z.string().trim().min(1, "Give each role a title.").max(120),
    people_needed: wholeNumberField(1, 50, "People needed"),
    skills: z.array(skillNeed).max(30, "A role can have up to 30 skills."),
  })
  .superRefine((role, ctx) => {
    const seen = new Set<string>();
    for (const { skill } of role.skills) {
      const key = skill.toLowerCase().replace(/\s+/g, " ");
      if (seen.has(key))
        ctx.addIssue({
          code: "custom",
          message: `“${skill}” is listed twice in “${role.title}”.`,
        });
      seen.add(key);
    }
  });

export const needsSchema = z.object({
  title: z.string().trim().max(120),
  needs: z.object({
    summary: z.string().trim().max(4000),
    roles: z
      .array(roleNeed)
      .min(1, "Add at least one role.")
      .max(20, "A project can have up to 20 roles."),
  }),
});

export const newProjectSchema = z.object({
  name: z
    .string()
    .trim()
    .min(2, "Name the project in at least 2 characters.")
    .max(120),
  description: z.string().trim().max(2000),
  team_id: z.coerce.number().int().positive("Choose a team."),
});
