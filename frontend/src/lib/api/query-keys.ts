// Query key conventions: ["<resource>", ...identifiers, "<sub-resource>"].
// Every mutation invalidates the whole cache (see useWorkspaceMutation), so
// keys only need to be unique and stable.
export const queryKeys = {
  state: ["state"] as const,
  workHistory: (workId: number) => ["work", workId, "history"] as const,
  profile: (personId: number) => ["people", personId, "profile"] as const,
  updateRequests: ["update-requests"] as const,
  assistantHistory: ["assistant", "history"] as const,
  googleChat: ["integrations", "google-chat"] as const,
  preferences: ["me", "preferences"] as const,
  adminCheckIns: (date: string) => ["admin", "check-ins", date] as const,
  project: (projectId: number) => ["projects", projectId] as const,
  roadmap: (personId: number | "me") => ["roadmaps", personId] as const,
  teamRoadmaps: ["roadmaps", "team"] as const,
  attachments: (filters: Record<string, unknown>) =>
    ["attachments", filters] as const,
  skills: ["skills"] as const,
  personSkills: (personId: number) => ["people", personId, "skills"] as const,
  talent: ["talent"] as const,
  personTalent: (personId: number) => ["people", personId, "talent"] as const,
  personRecord: (personId: number) => ["people", personId, "record"] as const,
  customFields: ["custom-fields"] as const,
  knowledgeStatus: ["knowledge", "status"] as const,
  knowledgeSpaces: ["knowledge", "spaces"] as const,
  knowledgePerson: (personId: number) =>
    ["knowledge", "people", personId] as const,
};
