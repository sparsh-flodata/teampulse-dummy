// Project matching and approvals (docs/TALENT_POOL.md) without the backend. There is
// no AI and no scoring model here: needs come from skill names found in the text, and
// the fit is a small formula, so `placeholder` is always true. Kept in memory only.
import { http, HttpResponse } from "msw";
import type {
  Candidate,
  MatchSummary,
  MatchView,
  ProjectNeeds,
  StaffingRequest,
} from "@/features/matching/types";
import type { Project } from "@/features/workspace/types";
import {
  db,
  employee,
  nextId,
  notify,
  now,
  persist,
  reloadDb,
  share,
  viewOf,
  withCapacity,
} from "../db";
import { API, authUser, fail, unauthorized } from "../http";
import { permissionsOf } from "../roles";

type StoredMatch = {
  id: number;
  created_by: number;
  title: string;
  status: MatchView["status"];
  source_name: string;
  project_id: number | null;
  needs: ProjectNeeds;
  created_at: string;
};
type StoredRequest = Omit<StaffingRequest, "can_decide" | "can_cancel">;

const matches: StoredMatch[] = [];
const requests: StoredRequest[] = [];

const allowed = (userId: number) =>
  permissionsOf(employee(userId)?.role ?? "")["matching.create"] === "everyone";
const isAdmin = (userId: number) =>
  permissionsOf(employee(userId)?.role ?? "")["projects.edit"] === "everyone";
const inLine = (userId: number, personId: number) =>
  isAdmin(userId) || !!viewOf(userId)?.report_ids.includes(personId);
const skillsOf = (personId: number) =>
  (employee(personId)?.skills ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
const knownSkills = () => [
  ...new Set(db.employees.flatMap((p) => skillsOf(p.id))),
];

/** A steady 0–14 per person, so equal skills do not all score the same. */
const spread = (personId: number) => (personId * 37) % 15;

function candidate(
  userId: number,
  personId: number,
  role: ProjectNeeds["roles"][number],
  projectId: number | null,
): Candidate {
  const person = withCapacity(employee(personId)!);
  const has = skillsOf(personId).map((s) => s.toLowerCase());
  const skills = role.skills.map((need, i) => {
    const found = has.includes(need.skill.toLowerCase());
    const below = found && need.min_level > 3 && (personId + i) % 2 === 0;
    return {
      skill: need.skill,
      match: !found
        ? ("missing" as const)
        : below
          ? ("below" as const)
          : ("meets" as const),
      score: !found ? null : (below ? 52 : 78) + spread(personId),
    };
  });
  const total = skills.reduce((sum, s) => sum + (s.score ?? 0), 0);
  const open = db.work.filter(
    (w) => w.owner_id === personId && w.status !== "Completed",
  );
  const project = db.projects.find((p) => p.id === projectId);
  const mine = inLine(userId, personId);
  const met = skills.filter((s) => s.match === "meets").length;
  return {
    employee_id: personId,
    name: person.name,
    title: person.title,
    team_id: person.team_id,
    fit_score: has.length ? Math.round(total / (skills.length || 1)) : null,
    confidence: has.length ? 0.6 : null,
    in_line: mine,
    needs_approval:
      !mine && personId !== userId && !project?.member_ids.includes(personId),
    availability: {
      state: person.capacity.confirmed ? person.capacity.state : "Unknown",
      available_hours: person.capacity.available,
      confirmed: person.capacity.confirmed,
      projects: new Set(open.map((w) => w.project_id)).size,
      open_tasks: open.length,
    },
    skills: mine ? skills : null,
    reasons: mine ? [`Meets ${met} of ${skills.length} needed skills`] : null,
    factor_score: null,
  };
}

function view(userId: number, match: StoredMatch, url?: string): MatchView {
  const params = new URL(url ?? "http://mock/").searchParams;
  const teams = params
    .getAll("team_ids")
    .flatMap((v) => v.split(",").map(Number));
  const factor = (params.get("factor") ?? "").toLowerCase();
  const least = Number(params.get("min_score") ?? 0);
  const scoreIn = (c: Candidate) =>
    c.skills?.find((s) => s.skill.toLowerCase() === factor)?.score ?? null;
  const people = db.employees.filter((p) => p.active);
  return {
    id: match.id,
    title: match.title,
    status: match.status,
    source_name: match.source_name,
    project_id: match.project_id,
    model_version: "placeholder",
    placeholder: true,
    note: match.needs.roles.some((r) => r.skills.length)
      ? ""
      : "No skills were found. Add the roles and skills this project needs, then match.",
    needs: match.needs,
    factors: [
      ...new Set(
        match.needs.roles.flatMap((r) => r.skills.map((s) => s.skill)),
      ),
    ].map((key) => ({
      key,
      label: knownSkills().find((s) => s.toLowerCase() === key) ?? key,
      group: "skill" as const,
    })),
    roles:
      match.status === "Draft"
        ? []
        : match.needs.roles.map((role) => ({
            role_id: role.role_id,
            title: role.title,
            people_needed: role.people_needed,
            candidates: (role.skills.length ? people : [])
              .map((p) => candidate(userId, p.id, role, match.project_id))
              .filter((c) => !teams.length || teams.includes(c.team_id))
              .filter(
                (c) =>
                  params.get("available_only") !== "true" ||
                  ["Available", "Partially available"].includes(
                    c.availability.state,
                  ),
              )
              .filter(
                (c) => !factor || (scoreIn(c) !== null && scoreIn(c)! >= least),
              )
              .sort((a, b) =>
                factor
                  ? scoreIn(b)! - scoreIn(a)!
                  : (b.fit_score ?? -1) - (a.fit_score ?? -1),
              )
              .map((c) => (factor ? { ...c, factor_score: scoreIn(c) } : c)),
          })),
  };
}

const staffingView = (userId: number, r: StoredRequest): StaffingRequest => ({
  ...r,
  can_decide:
    r.status === "Pending" && (r.approver_id === userId || isAdmin(userId)),
  can_cancel: r.status === "Pending" && r.requester_id === userId,
});

type Context = {
  userId: number;
  body: Record<string, unknown>;
  id: number;
  url: string;
};

/** Signs the caller in, reads the body, and saves whatever the handler changed. */
const signedIn =
  (handler: (ctx: Context) => Response) =>
  async ({
    request,
    params,
  }: {
    request: Request;
    params: Record<string, unknown>;
  }) => {
    reloadDb();
    const userId = authUser(request);
    if (userId === null) return unauthorized();
    const body = (await request.json().catch(() => ({}))) as Context["body"];
    const response = handler({
      userId,
      body,
      id: Number(params.id),
      url: request.url,
    });
    if (request.method !== "GET") persist();
    return response;
  };

/** The caller's own match, or the reason they cannot have it. */
const withMatch = (handler: (ctx: Context, match: StoredMatch) => Response) =>
  signedIn((ctx) => {
    if (!allowed(ctx.userId))
      return fail(
        403,
        "You do not have permission to create project matching here.",
      );
    const match = matches.find(
      (m) => m.id === ctx.id && m.created_by === ctx.userId,
    );
    return match ? handler(ctx, match) : fail(404, "Match not found.");
  });

function readNeeds(text: string): ProjectNeeds {
  const low = text.toLowerCase();
  const found = knownSkills().filter((s) => low.includes(s.toLowerCase()));
  return {
    summary: text.replace(/\s+/g, " ").trim().slice(0, 200),
    roles: found.length
      ? [
          {
            role_id: "r1",
            title: "Team member",
            people_needed: 2,
            skills: found.slice(0, 5).map((skill, i) => ({
              skill: skill.toLowerCase(),
              min_level: 3,
              importance: i < 3 ? "required" : "preferred",
            })),
          },
        ]
      : [],
  };
}

export const matchingHandlers = [
  http.get(
    `${API}/matches`,
    signedIn(({ userId }) =>
      HttpResponse.json<MatchSummary[]>(
        matches
          .filter((m) => m.created_by === userId)
          .map(({ id, title, status, created_at, project_id }) => ({
            id,
            title,
            status,
            created_at,
            project_id,
          }))
          .reverse(),
      ),
    ),
  ),
  http.post(
    `${API}/matches`,
    signedIn(({ userId, body }) => {
      if (!allowed(userId))
        return fail(
          403,
          "You do not have permission to create project matching here.",
        );
      const text = String(body.text ?? "");
      if (!text && !body.data && !body.title)
        return fail(
          422,
          "Paste the project description, or send its document.",
        );
      const needs = readNeeds(text);
      const match: StoredMatch = {
        id: nextId(matches),
        created_by: userId,
        title: String(body.title || body.filename || "New project"),
        status: "Draft",
        source_name: String(body.filename ?? ""),
        project_id: null,
        needs,
        created_at: now(),
      };
      matches.push(match);
      return HttpResponse.json(view(userId, match), { status: 201 });
    }),
  ),
  http.get(
    `${API}/matches/:id`,
    withMatch(({ userId, url }, match) =>
      HttpResponse.json(view(userId, match, url)),
    ),
  ),
  http.patch(
    `${API}/matches/:id`,
    withMatch(({ userId, body }, match) => {
      match.title = String(body.title ?? match.title);
      const needs = body.needs as ProjectNeeds;
      match.needs = {
        ...needs,
        roles: needs.roles.map((role, i) => ({
          ...role,
          role_id: `r${i + 1}`,
          skills: role.skills.map((s) => ({
            ...s,
            skill: s.skill.trim().toLowerCase(),
          })),
        })),
      };
      match.status = "Draft";
      return HttpResponse.json(view(userId, match));
    }),
  ),
  http.post(
    `${API}/matches/:id/run`,
    withMatch(({ userId }, match) => {
      if (!match.needs.roles.some((r) => r.skills.length))
        return fail(
          422,
          "Add at least one role with one skill before matching.",
        );
      match.status = "Matched";
      return HttpResponse.json(view(userId, match));
    }),
  ),
  http.post(
    `${API}/matches/:id/select`,
    withMatch(({ userId, body }, match) => {
      const wanted = body.project as
        { name: string; description: string; team_id: number } | undefined;
      let project = db.projects.find((p) => p.id === body.project_id);
      if (!project && !wanted) return fail(404, "Project not found.");
      if (!project) {
        project = {
          id: nextId(db.projects),
          name: wanted!.name,
          description: wanted!.description,
          team_id: wanted!.team_id,
          color: "#7256df",
          member_ids: [userId],
          health: {
            tone: "neutral",
            label: "Confirmation needed",
            counts: { green: 0, amber: 0, red: 0, neutral: 0 },
            active: 0,
            completed: 0,
          },
        } satisfies Project;
        db.projects.push(project);
        share("project_ids", project.id, Object.keys(db.views).map(Number));
      }
      const added: number[] = [],
        requested: number[] = [];
      const picks = body.picks as { role_id: string; employee_id: number }[];
      for (const { role_id, employee_id } of picks) {
        const role = match.needs.roles.find((r) => r.role_id === role_id);
        const person = employee(employee_id);
        if (!role || !person) continue;
        if (!candidate(userId, employee_id, role, project.id).needs_approval) {
          if (!project.member_ids.includes(employee_id))
            project.member_ids.push(employee_id);
          added.push(employee_id);
          continue;
        }
        requested.push(employee_id);
        const approver = employee(person.manager_id);
        requests.push({
          id: nextId(requests),
          status: "Pending",
          requester_id: userId,
          requester_name: employee(userId)!.name,
          employee_id,
          employee_name: person.name,
          approver_id: approver?.id ?? null,
          approver_name: approver?.name ?? null,
          project_id: project.id,
          project_name: project.name,
          work_item_id: null,
          work_title: null,
          role_title: role.title,
          note: "",
          decision_note: "",
          created_at: now(),
          decided_at: null,
        });
        notify(
          approver?.id,
          `${employee(userId)!.name} wants ${person.name} on “${project.name}”.`,
        );
      }
      match.project_id = project.id;
      match.status = "Staffed";
      return HttpResponse.json({ project_id: project.id, added, requested });
    }),
  ),

  http.get(
    `${API}/staffing-requests`,
    signedIn(({ userId }) => {
      const all = requests.map((r) => staffingView(userId, r));
      return HttpResponse.json({
        to_decide: all.filter((r) => r.can_decide),
        mine: all.filter((r) => r.requester_id === userId).reverse(),
      });
    }),
  ),
  http.post(
    `${API}/staffing-requests/:id/decide`,
    signedIn(({ userId, id, body }) => {
      const found = requests.find((r) => r.id === id);
      if (!found) return fail(404, "Request not found.");
      if (!staffingView(userId, found).can_decide)
        return fail(409, "This request was already answered.");
      found.status = body.approve ? "Approved" : "Declined";
      found.decision_note = String(body.note ?? "");
      found.decided_at = now();
      const project = db.projects.find((p) => p.id === found.project_id);
      if (body.approve && !project?.member_ids.includes(found.employee_id))
        project?.member_ids.push(found.employee_id);
      notify(
        found.requester_id,
        `${found.employee_name} for “${found.project_name}”: ${found.status}.`,
      );
      return HttpResponse.json(staffingView(userId, found));
    }),
  ),
  http.post(
    `${API}/staffing-requests/:id/cancel`,
    signedIn(({ userId, id }) => {
      const found = requests.find((r) => r.id === id);
      if (!found) return fail(404, "Request not found.");
      if (!staffingView(userId, found).can_cancel)
        return fail(409, "This request can no longer be cancelled.");
      found.status = "Cancelled";
      found.decided_at = now();
      return HttpResponse.json(staffingView(userId, found));
    }),
  ),
];
