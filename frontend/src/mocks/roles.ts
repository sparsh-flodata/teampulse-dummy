import type {
  Permissions,
  Person,
  RoleOption,
} from "@/features/workspace/types";

/** Mirrors backend/app/core/permissions.py DEFAULT_ROLES closely enough for the mocked UI. */
export const RESOURCES: Record<string, string[]> = {
  tasks: ["view", "create", "edit", "delete", "approve"],
  projects: ["view", "create", "edit", "delete"],
  dependencies: ["view", "create", "edit", "delete", "approve"],
  profiles: ["view", "edit"],
  hr_fields: ["view", "edit"],
  employees: ["view", "create", "edit", "delete", "approve"],
  onboarding: ["view", "create", "edit", "delete", "approve"],
  reports: ["view"],
  skills: ["view", "edit", "approve"],
  ratings: ["view"],
  matching: ["create"],
  knowledge: ["view", "create", "approve"],
  org: ["view", "create", "edit", "delete"],
  audit: ["view"],
  settings: ["view", "edit"],
  roles: ["view", "create", "edit", "delete"],
};

const all = (reach: string, resources: string[], actions?: string[]) =>
  Object.fromEntries(
    resources.flatMap((r) =>
      (actions ?? RESOURCES[r]).map((a) => [`${r}.${a}`, reach]),
    ),
  );

export const ROLES: Record<string, { name: string; permissions: Permissions }> =
  {
    super_admin: {
      name: "Super-admin",
      permissions: all("everyone", Object.keys(RESOURCES)),
    },
    admin: {
      name: "Admin",
      permissions: all(
        "everyone",
        Object.keys(RESOURCES).filter((r) => r !== "roles"),
      ),
    },
    manager: {
      name: "Manager",
      permissions: {
        ...all("reports", ["tasks", "dependencies"]),
        ...all(
          "reports",
          ["profiles", "hr_fields", "reports", "onboarding"],
          ["view"],
        ),
        ...all("reports", ["skills"], ["view", "approve"]),
        "skills.edit": "own",
        "ratings.view": "reports",
        "matching.create": "everyone",
        "knowledge.view": "everyone",
        "knowledge.create": "everyone",
        "profiles.edit": "own",
        "onboarding.approve": "reports",
        "projects.view": "reports",
        "projects.create": "team",
        "projects.edit": "team",
        "employees.view": "everyone",
        "employees.create": "team",
        "org.view": "everyone",
      },
    },
    employee: {
      name: "Employee",
      permissions: {
        ...all("own", ["tasks", "dependencies"], ["view", "create", "edit"]),
        ...all("own", ["skills"], ["view", "edit"]),
        "projects.view": "own",
        "profiles.view": "own",
        "profiles.edit": "own",
        "hr_fields.view": "own",
        "onboarding.view": "own",
        "reports.view": "own",
        "employees.view": "everyone",
        "org.view": "everyone",
        "knowledge.view": "everyone",
        "knowledge.create": "everyone",
      },
    },
  };

export const permissionsOf = (role: string): Permissions =>
  ROLES[role]?.permissions ?? {};

export const roleLeads = (role: string) =>
  !["", "own", undefined].includes(permissionsOf(role)["reports.view"]);

export const roleName = (role: string) => ROLES[role]?.name ?? role;

export const rolesFor = (role: string): RoleOption[] =>
  Object.entries(ROLES).map(([key, r]) => ({
    key,
    name: r.name,
    assignable:
      role === "super_admin" ||
      (key !== "super_admin" && role === "admin" && key !== "admin") ||
      (key === "admin" && role === "admin"),
  }));

export type StoredPerson = Omit<Person, "role_name" | "can_lead">;

export const withRole = (p: StoredPerson): Person => ({
  ...p,
  role_name: roleName(p.role),
  can_lead: roleLeads(p.role),
});
