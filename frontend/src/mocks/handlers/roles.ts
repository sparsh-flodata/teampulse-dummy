import { http, HttpResponse } from "msw";
import type { RolesCatalogue } from "@/features/roles/api";
import { db, employee } from "../db";
import { API, authUser, fail, unauthorized } from "../http";
import { permissionsOf, RESOURCES, ROLES, roleName } from "../roles";

const LABELS: Record<string, string> = {
  tasks: "Tasks",
  projects: "Projects",
  dependencies: "Dependencies",
  profiles: "Employee profile",
  hr_fields: "HR fields",
  employees: "Employee accounts",
  onboarding: "Onboarding checklists",
  reports: "Reports & dashboards",
  skills: "Skills",
  ratings: "Employee ratings",
  matching: "Project matching",
  knowledge: "Company knowledge (group chats)",
  org: "Teams & org chart",
  audit: "Audit log",
  settings: "Settings & integrations",
  roles: "Roles & permissions",
};
const ORG_WIDE = ["org", "audit", "settings", "roles", "matching", "knowledge"];

const canView = (userId: number) =>
  permissionsOf(employee(userId)?.role ?? "")["roles.view"] === "everyone";

/** Read-only roles in the mocked API: editing needs the real backend. */
export const roleHandlers = [
  http.get(`${API}/roles`, ({ request }) => {
    const userId = authUser(request);
    if (userId === null) return unauthorized();
    if (!canView(userId))
      return fail(403, "You do not have permission to manage roles.");
    const me = employee(userId)!;
    const body: RolesCatalogue = {
      catalogue: Object.entries(RESOURCES).map(([resource, actions]) => ({
        resource,
        label: LABELS[resource],
        actions,
        organisation_wide: ORG_WIDE.includes(resource),
      })),
      reaches: [
        { key: "own", label: "Own" },
        { key: "direct", label: "Direct reports" },
        { key: "reports", label: "All reports" },
        { key: "team", label: "Team" },
        { key: "everyone", label: "Everyone" },
      ],
      roles: Object.entries(ROLES).map(([key, r]) => ({
        key,
        name: r.name,
        description: "",
        protected: key === "super_admin",
        is_default: key === "employee",
        people: db.employees.filter((p) => p.role === key && p.active).length,
        permissions: r.permissions as RolesCatalogue["roles"][0]["permissions"],
      })),
      mine: me.role,
      super_admin: me.role === "super_admin",
    };
    return HttpResponse.json(body);
  }),
  http.get(`${API}/employees/:id/permissions`, ({ request, params }) => {
    const userId = authUser(request);
    if (userId === null) return unauthorized();
    if (!canView(userId))
      return fail(403, "You do not have permission to manage roles.");
    const person = employee(Number(params.id));
    if (!person) return fail(404, "Employee not found.");
    return HttpResponse.json({
      person_id: person.id,
      role: person.role,
      role_name: roleName(person.role),
      super_admin: person.role === "super_admin",
      overrides: {},
      effective: permissionsOf(person.role),
    });
  }),
  ...["post", "patch", "delete"].flatMap((method) =>
    [
      `${API}/roles`,
      `${API}/roles/:key`,
      `${API}/employees/:id/permissions`,
    ].map((path) =>
      http[method as "post" | "patch" | "delete"](path, () =>
        fail(501, "Editing roles needs the real backend."),
      ),
    ),
  ),
];
