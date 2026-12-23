// Project matching and approvals. Mirrors docs/TALENT_POOL.md (MatchView, StaffingView).

export type Importance = "required" | "preferred";

export type SkillNeed = {
  /** The key in the company skill list; its name is in MatchView.factors. */
  skill: string;
  /** 1 beginner, 2 basic, 3 works independently, 4 advanced, 5 expert. */
  min_level: number;
  importance: Importance;
};

export type RoleNeed = {
  role_id: string;
  title: string;
  people_needed: number;
  skills: SkillNeed[];
};

export type ProjectNeeds = { summary: string; roles: RoleNeed[] };

/** The next five workdays. Never part of a score. */
export type Availability = {
  state: string;
  available_hours: number | null;
  confirmed: boolean;
  projects: number;
  open_tasks: number;
};

export type SkillMatch = {
  skill: string;
  match: "meets" | "below" | "missing";
  score: number | null;
};

export type Candidate = {
  employee_id: number;
  name: string;
  title: string;
  team_id: number;
  fit_score: number | null;
  confidence: number | null;
  /** In the viewer's reporting line, so their details may be shown. */
  in_line: boolean;
  needs_approval: boolean;
  availability: Availability;
  /** Null when the viewer may not see them. */
  skills: SkillMatch[] | null;
  reasons: string[] | null;
  /** With the skill or factor filter on: the score in it. */
  factor_score: number | null;
};

export type MatchRole = {
  role_id: string;
  title: string;
  people_needed: number;
  candidates: Candidate[];
};

export type MatchStatus = "Draft" | "Matched" | "Staffed";

export type MatchFactor = {
  key: string;
  label: string;
  group: "skill" | "capability" | "delivery";
};

export type MatchView = {
  id: number;
  title: string;
  status: MatchStatus;
  source_name: string;
  project_id: number | null;
  model_version: string;
  /** True while a simple formula stands in for the ML team's model. */
  placeholder: boolean;
  /** Shown above the needs, such as when no skills were found. Usually empty. */
  note: string;
  needs: ProjectNeeds;
  /** What the list can be filtered by: needed skills, then rating factors. */
  factors: MatchFactor[];
  roles: MatchRole[];
};

export type MatchSummary = {
  id: number;
  title: string;
  status: MatchStatus;
  created_at: string;
  project_id: number | null;
};

export type MatchFilters = {
  team_ids: number[];
  available_only: boolean;
  /** A key from MatchView.factors, or "". */
  factor: string;
  min_score: number | null;
};

export type SelectResult = {
  project_id: number;
  added: number[];
  requested: number[];
};

export type StaffingStatus = "Pending" | "Approved" | "Declined" | "Cancelled";

export type StaffingRequest = {
  id: number;
  status: StaffingStatus;
  requester_id: number;
  requester_name: string;
  employee_id: number;
  employee_name: string;
  /** Null: any administrator decides. */
  approver_id: number | null;
  approver_name: string | null;
  project_id: number;
  project_name: string;
  work_item_id: number | null;
  work_title: string | null;
  role_title: string;
  note: string;
  decision_note: string;
  created_at: string;
  decided_at: string | null;
  can_decide: boolean;
  can_cancel: boolean;
};

export type StaffingInbox = {
  to_decide: StaffingRequest[];
  mine: StaffingRequest[];
};
