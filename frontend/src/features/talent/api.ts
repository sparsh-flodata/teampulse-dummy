import { queryOptions } from "@tanstack/react-query";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { FilePayload } from "@/lib/files";
import { optionalNumberField } from "@/lib/forms";
import type {
  EmployeeSkill,
  CvContents,
  PersonSkills,
  SkillOption,
  TalentPool,
  TalentRow,
} from "./types";

/** Index = level - 1. Same wording as docs/TALENT_MODEL_CONTRACT.md. */
export const LEVELS = [
  "Beginner",
  "Basic",
  "Works independently",
  "Advanced",
  "Expert",
];

export const levelLabel = (level: number | null) =>
  level ? (LEVELS[level - 1] ?? "Not stated") : "Not stated";

// ---- Queries

/** Everyone whose rating the viewer may see. The page filters and sorts it. */
export const talentQuery = queryOptions({
  queryKey: queryKeys.talent,
  queryFn: () => api.get<TalentPool>("/talent"),
  // The scoring model may run for this; do not repeat it on every focus.
  staleTime: 60_000,
});

/** Runs the model again even for people whose data has not changed: one team, or everyone. */
export const refreshTalent = (teamId?: number) =>
  api.get<TalentPool>(
    "/talent?refresh=true" + (teamId ? `&team_ids=${teamId}` : ""),
  );

export const personTalentQuery = (personId: number) =>
  queryOptions({
    queryKey: queryKeys.personTalent(personId),
    queryFn: () => api.get<TalentRow>(`/people/${personId}/talent`),
    staleTime: 60_000,
  });

export const personSkillsQuery = (personId: number) =>
  queryOptions({
    queryKey: queryKeys.personSkills(personId),
    queryFn: () => api.get<PersonSkills>(`/people/${personId}/skills`),
  });

export const skillsQuery = queryOptions({
  queryKey: queryKeys.skills,
  queryFn: () => api.get<SkillOption[]>("/skills"),
  staleTime: 5 * 60_000,
});

// ---- Writes

/** The level select and the years input hold strings; "" means not stated. */
const levelField = optionalNumberField(1, 5, "Level", true);
const yearsField = optionalNumberField(0, 60, "Years");

export const skillSchema = z.object({
  name: z.string().trim().min(1, "Name the skill.").max(80),
  level: levelField,
  years: yearsField,
});
export type SkillInput = z.output<typeof skillSchema>;

export const cvSchema = z.object({
  skills: z.array(skillSchema).max(40, "Save at most 40 skills at once."),
  total_experience_years: optionalNumberField(0, 60, "Total experience"),
});
export type CvInput = z.output<typeof cvSchema>;

type SkillRef = { personId: number; skillId: number };
type LevelAndYears = Pick<SkillInput, "level" | "years">;

export const addSkill = ({
  personId,
  ...body
}: SkillInput & { personId: number }) =>
  api.post<PersonSkills>(`/people/${personId}/skills`, body);

export const updateSkill = ({
  personId,
  skillId,
  ...body
}: SkillRef & LevelAndYears) =>
  api.patch<PersonSkills>(`/people/${personId}/skills/${skillId}`, body);

export const removeSkill = ({ personId, skillId }: SkillRef) =>
  api.delete<PersonSkills>(`/people/${personId}/skills/${skillId}`);

/**
 * Confirms the skill as shown, or with the level and years given. The server refuses
 * when the person has changed it since it was shown.
 */
export const confirmSkill = ({
  personId,
  skill,
  ...body
}: {
  personId: number;
  skill: Pick<EmployeeSkill, "skill_id" | "level" | "years">;
} & Partial<LevelAndYears>) =>
  api.post<PersonSkills>(`/people/${personId}/skills/${skill.skill_id}/confirm`, {
    ...body,
    seen_level: skill.level,
    seen_years: skill.years,
  });

export const decideSuggestion = ({
  id,
  ...body
}: { id: number; accept: boolean } & Partial<LevelAndYears>) =>
  api.post<{ status: string }>(`/skill-suggestions/${id}/decide`, body);

/** Reads the CV. Saves nothing. */
export const readCv = ({
  personId,
  ...file
}: FilePayload & { personId: number }) =>
  api.post<CvContents>(`/people/${personId}/cv`, file);

export const applyCv = ({
  personId,
  ...body
}: CvInput & { personId: number }) =>
  api.post<PersonSkills>(`/people/${personId}/cv/apply`, body);
