// Talent pool, skills and employee records. The scores here are made up from the
// skill list; the real ones need the backend. Changes are kept until the page is
// reloaded.
import { http, HttpResponse } from "msw";
import type {
  CustomField,
  CustomFieldInput,
  EmployeeRecord,
  Tier,
} from "@/features/employee-db/api";
import type {
  EmployeeSkill,
  FactorKind,
  PersonSkills,
  SkillSuggestion,
  TalentPool,
  TalentRow,
} from "@/features/talent/types";
import { db, employee, reloadDb, viewOf } from "../db";
import { API, authUser, fail, unauthorized } from "../http";
import { permissionsOf, type StoredPerson } from "../roles";

const NEEDS_BACKEND = "This needs the real backend.";

const FACTORS: FactorKind[] = [
  { key: "technical_skill", label: "Technical skill", group: "capability" },
  { key: "experience", label: "Experience", group: "capability" },
  { key: "on_time_delivery", label: "On time delivery", group: "delivery" },
];

const skillKey = (name: string) =>
  name.trim().replace(/\s+/g, " ").toLowerCase();

const catalogue: { id: number; key: string; name: string }[] = [];
function skillFor(name: string) {
  const key = skillKey(name);
  let skill = catalogue.find((s) => s.key === key);
  if (!skill) {
    skill = { id: catalogue.length + 1, key, name: name.trim() };
    catalogue.push(skill);
  }
  return skill;
}

const listed = new Map<number, EmployeeSkill[]>();
function skillsOf(person: StoredPerson): EmployeeSkill[] {
  let skills = listed.get(person.id);
  if (!skills) {
    skills = person.skills
      .split(",")
      .filter((s) => s.trim())
      .map((name, i) => {
        const skill = skillFor(name);
        const seed = person.id * 7 + skill.id * 3;
        return {
          skill_id: skill.id,
          key: skill.key,
          name: skill.name,
          level: seed % 6 === 0 ? null : 2 + (seed % 4),
          years: seed % 5 === 0 ? null : 1 + (seed % 8),
          source: "employee",
          manager_confirmed: i === 0,
          last_used: i < 2 ? db.meta.today : null,
          completed_tasks: seed % 4,
        };
      });
    listed.set(person.id, skills);
  }
  return skills;
}

const suggestions = new Map<number, SkillSuggestion[]>();
function suggestionsFor(personId: number) {
  let open = suggestions.get(personId);
  if (!open) {
    const skill = skillFor("PostgreSQL");
    open = [{ id: personId, skill_id: skill.id, name: skill.name }];
    suggestions.set(personId, open);
  }
  return open;
}

const reaches = (
  viewer: StoredPerson,
  permission: string,
  personId: number,
) => {
  const reach = permissionsOf(viewer.role)[permission];
  if (reach === "everyone") return true;
  if (!reach) return false;
  return (
    personId === viewer.id ||
    (reach !== "own" && viewOf(viewer.id).report_ids.includes(personId))
  );
};
const seesRating = (viewer: StoredPerson, personId: number) =>
  permissionsOf(viewer.role)["ratings.view"] === "everyone" ||
  (personId !== viewer.id && reaches(viewer, "ratings.view", personId));

const skillsPage = (
  viewer: StoredPerson,
  person: StoredPerson,
): PersonSkills => ({
  employee_id: person.id,
  skills: skillsOf(person),
  suggestions: viewer.id === person.id ? suggestionsFor(person.id) : [],
  can_edit: reaches(viewer, "skills.edit", person.id),
  can_confirm:
    viewer.id !== person.id && reaches(viewer, "skills.approve", person.id),
});

function talentRow(viewer: StoredPerson, person: StoredPerson): TalentRow {
  const work = db.work.filter((w) => w.owner_id === person.id);
  const open = work.filter((w) => w.status !== "Completed");
  const done = work.length - open.length;
  const skills = skillsOf(person).map((s) => ({
    ...s,
    score: s.level === null ? null : Math.min(100, s.level * 17 + 8),
  }));
  const scores = skills.flatMap((s) => (s.score === null ? [] : [s.score]));
  const mean = scores.length
    ? Math.round(scores.reduce((a, b) => a + b, 0) / scores.length)
    : null;
  return {
    employee_id: person.id,
    name: person.name,
    title: person.title,
    team_id: person.team_id,
    availability: {
      state: person.capacity.state,
      available_hours: person.capacity.available,
      confirmed: person.capacity.confirmed,
      projects: new Set(open.map((w) => w.project_id)).size,
      open_tasks: open.length,
    },
    skills,
    rating: seesRating(viewer, person.id)
      ? {
          overall: mean,
          confidence: mean === null ? null : 0.4,
          limited: done < 5,
          rated_at: new Date().toISOString(),
          model_version: "mock",
          completed_tasks: done,
          outdated: false,
          factors: FACTORS.map((f) => {
            const enough = f.group === "capability" || done >= 5;
            return {
              ...f,
              score: enough ? mean : null,
              confidence: enough ? 0.4 : null,
              reasons: enough ? ["Sample data"] : ["Not enough data"],
              enough_data: enough && mean !== null,
            };
          }),
        }
      : null,
  };
}

const customFields: CustomField[] = [];
const records = new Map<number, EmployeeRecord["fields"]>();
const answers = new Map<string, string>();
const HR_FIELDS = [
  "employee_code",
  "employment_type",
  "start_date",
  "end_date",
  "status",
  "total_experience_years",
];

function recordOf(
  viewer: StoredPerson,
  person: StoredPerson,
): EmployeeRecord | null {
  const tiers = (action: string) =>
    (["hr", "profile"] as Tier[]).filter((t) =>
      reaches(
        viewer,
        `${t === "hr" ? "hr_fields" : "profiles"}.${action}`,
        person.id,
      ),
    );
  const visible = tiers("view");
  if (!visible.length) return null;
  const editable = tiers("edit").filter((t) => visible.includes(t));
  const all: EmployeeRecord["fields"] = {
    phone: "",
    location: "",
    department: db.teams.find((t) => t.id === person.team_id)?.name ?? "",
    employee_code: "",
    employment_type: "full_time",
    start_date: null,
    end_date: null,
    status: "Active",
    total_experience_years: null,
    ...records.get(person.id),
  };
  return {
    fields: Object.fromEntries(
      Object.entries(all).filter(([name]) =>
        visible.includes(HR_FIELDS.includes(name) ? "hr" : "profile"),
      ),
    ),
    custom: customFields
      .filter((f) => !f.archived && visible.includes(f.tier))
      .map((f) => ({
        field_id: f.id,
        label: f.label,
        kind: f.kind,
        options: f.options,
        tier: f.tier,
        value: answers.get(`${person.id}:${f.id}`) ?? "",
      })),
    can_edit: editable.length > 0,
    editable,
  };
}

type Ctx = {
  viewer: StoredPerson;
  /** The person in the path; the viewer when the path names nobody. */
  person: StoredPerson;
  /** The last id in the path. */
  itemId: number;
  body: Record<string, unknown>;
};

/** Signs the request in and finds the person in /people/:id. */
const route = (
  method: "get" | "post" | "patch" | "delete",
  path: string,
  handler: (ctx: Ctx) => Response,
) =>
  http[method](API + path, async ({ request, params }) => {
    const body = (
      method === "get" ? {} : await request.json().catch(() => ({}))
    ) as Record<string, unknown>;
    reloadDb();
    const userId = authUser(request);
    const viewer = userId === null ? undefined : employee(userId);
    if (!viewer) return unauthorized();
    const person = params.id ? employee(Number(params.id)) : viewer;
    if (!person) return fail(404, "Employee not found.");
    return handler({ viewer, person, itemId: Number(params.itemId), body });
  });

const number = (v: unknown) => (typeof v === "number" ? v : null);

function putSkill(person: StoredPerson, value: Record<string, unknown>) {
  const skill = skillFor(String(value.name));
  const next: EmployeeSkill = {
    skill_id: skill.id,
    key: skill.key,
    name: skill.name,
    level: number(value.level),
    years: number(value.years),
    source: "employee",
    manager_confirmed: false,
    last_used: null,
    completed_tasks: 0,
  };
  listed.set(person.id, [
    ...skillsOf(person).filter((s) => s.skill_id !== skill.id),
    next,
  ]);
}

const changeSkill =
  (confirmed: boolean) =>
  ({ viewer, person, itemId, body }: Ctx) => {
    if (
      !reaches(viewer, confirmed ? "skills.approve" : "skills.edit", person.id)
    )
      return fail(403, "You cannot change this person’s skills.");
    const now = skillsOf(person).find((s) => s.skill_id === itemId);
    if (!now) return fail(404, "Skill not found.");
    if (confirmed && (number(body.level) ?? now.level) === null)
      return fail(422, "Choose a level from 1 to 5 to confirm this skill.");
    listed.set(
      person.id,
      skillsOf(person).map((s) =>
        s.skill_id === itemId
          ? {
              ...s,
              level: number(body.level) ?? (confirmed ? s.level : null),
              years: number(body.years) ?? (confirmed ? s.years : null),
              manager_confirmed: confirmed,
            }
          : s,
      ),
    );
    return HttpResponse.json(skillsPage(viewer, person));
  };

export const talentHandlers = [
  route("get", "/skills", () => {
    db.employees.forEach(skillsOf);
    return HttpResponse.json(
      [...catalogue].sort((a, b) => a.name.localeCompare(b.name)),
    );
  }),
  route("get", "/people/:id/skills", ({ viewer, person }) =>
    reaches(viewer, "skills.view", person.id)
      ? HttpResponse.json(skillsPage(viewer, person))
      : fail(
          403,
          "Skills are visible to the person and to the managers above them.",
        ),
  ),
  route("post", "/people/:id/skills", ({ viewer, person, body }) => {
    if (!reaches(viewer, "skills.edit", person.id))
      return fail(403, "You cannot change this person’s skills.");
    putSkill(person, body);
    return HttpResponse.json(skillsPage(viewer, person), { status: 201 });
  }),
  route("patch", "/people/:id/skills/:itemId", changeSkill(false)),
  route("post", "/people/:id/skills/:itemId/confirm", changeSkill(true)),
  route(
    "delete",
    "/people/:id/skills/:itemId",
    ({ viewer, person, itemId }) => {
      if (!reaches(viewer, "skills.edit", person.id))
        return fail(403, "You cannot change this person’s skills.");
      listed.set(
        person.id,
        skillsOf(person).filter((s) => s.skill_id !== itemId),
      );
      return HttpResponse.json(skillsPage(viewer, person));
    },
  ),
  route(
    "post",
    "/skill-suggestions/:itemId/decide",
    ({ viewer, itemId, body }) => {
      const open = suggestionsFor(viewer.id);
      const suggestion = open.find((s) => s.id === itemId);
      if (!suggestion) return fail(404, "Suggestion not found.");
      suggestions.set(
        viewer.id,
        open.filter((s) => s.id !== itemId),
      );
      if (body.accept) putSkill(viewer, { ...body, name: suggestion.name });
      return HttpResponse.json({
        status: body.accept ? "Accepted" : "Dismissed",
      });
    },
  ),
  route("post", "/people/:id/cv", () => fail(501, NEEDS_BACKEND)),
  route("post", "/people/:id/cv/apply", () => fail(501, NEEDS_BACKEND)),

  route("get", "/talent", ({ viewer }) => {
    const people = db.employees.filter(
      (p) => p.active && (p.id === viewer.id || seesRating(viewer, p.id)),
    );
    return HttpResponse.json<TalentPool>({
      people: people.map((p) => talentRow(viewer, p)),
      factors: FACTORS,
      model: { version: "mock", placeholder: true },
    });
  }),
  route("get", "/people/:id/talent", ({ viewer, person }) =>
    seesRating(viewer, person.id) || reaches(viewer, "skills.view", person.id)
      ? HttpResponse.json(talentRow(viewer, person))
      : fail(
          403,
          "Skills and ratings are limited to yourself and your reporting team.",
        ),
  ),

  route("get", "/people/:id/record", ({ viewer, person }) => {
    const record = recordOf(viewer, person);
    return record
      ? HttpResponse.json(record)
      : fail(403, "This employee record is outside your access.");
  }),
  route("patch", "/people/:id/record", ({ viewer, person, body }) => {
    if (!recordOf(viewer, person)?.can_edit)
      return fail(403, "You cannot change this employee record.");
    const { custom = [], ...fields } = body;
    records.set(person.id, { ...records.get(person.id), ...fields });
    for (const c of custom as { field_id: number; value: string }[])
      answers.set(`${person.id}:${c.field_id}`, c.value);
    return HttpResponse.json(recordOf(viewer, person));
  }),
  route("get", "/custom-fields", () => HttpResponse.json(customFields)),
  route("post", "/custom-fields", ({ body }) => {
    customFields.push({
      ...(body as CustomFieldInput),
      id: customFields.length + 1,
      archived: false,
    });
    return HttpResponse.json(customFields, { status: 201 });
  }),
  route("patch", "/custom-fields/:itemId", ({ itemId, body }) => {
    const field = customFields.find((f) => f.id === itemId);
    if (!field) return fail(404, "Custom field not found.");
    Object.assign(field, body);
    return HttpResponse.json(customFields);
  }),
];
