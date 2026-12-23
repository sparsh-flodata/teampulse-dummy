// Shapes of docs/TALENT_POOL.md. Scores are 0 to 100, confidence 0 to 1, and
// null always means "not known", never zero.

export type EmployeeSkill = {
  skill_id: number;
  key: string;
  name: string;
  /** 1 beginner .. 5 expert */
  level: number | null;
  years: number | null;
  source: string;
  manager_confirmed: boolean;
  last_used: string | null;
  completed_tasks: number;
};

export type SkillSuggestion = { id: number; skill_id: number; name: string };

export type PersonSkills = {
  employee_id: number;
  skills: EmployeeSkill[];
  /** Only ever filled for the person themselves. */
  suggestions: SkillSuggestion[];
  can_edit: boolean;
  can_confirm: boolean;
};

export type SkillOption = { id: number; key: string; name: string };

/** What a CV said. Nothing is saved until the person applies it. */
export type CvContents = {
  skills: { name: string; level: number | null; years: number | null }[];
  total_experience_years: number | null;
  /** False when a value is on record that this person may not replace. */
  can_set_experience: boolean;
};

export type Availability = {
  state: string;
  available_hours: number | null;
  confirmed: boolean;
  projects: number;
  open_tasks: number;
};

export type FactorKind = {
  key: string;
  label: string;
  group: "capability" | "delivery";
};

export type FactorScore = FactorKind & {
  score: number | null;
  confidence: number | null;
  reasons: string[];
  enough_data: boolean;
};

export type Rating = {
  overall: number | null;
  confidence: number | null;
  /** Based on limited data. */
  limited: boolean;
  rated_at: string;
  model_version: string;
  completed_tasks: number;
  /** The model could not answer, so this is an earlier rating. */
  outdated: boolean;
  factors: FactorScore[];
};

export type ScoredSkill = EmployeeSkill & { score: number | null };

export type TalentRow = {
  employee_id: number;
  name: string;
  title: string;
  team_id: number;
  availability: Availability;
  skills: ScoredSkill[];
  /** null when the viewer may not see it, or nothing has been rated yet. */
  rating: Rating | null;
};

export type TalentPool = {
  people: TalentRow[];
  factors: FactorKind[];
  model: { version: string; placeholder: boolean };
};
