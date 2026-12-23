// Group chat recording (docs/KNOWLEDGE_BASE_PLAN.md) without the backend. Mirrors
// backend/app/api/routes/knowledge.py. Kept in memory only; Google is pretend:
// an approved group shows "Starting" and never moves on by itself.
// Dev convenience: `teampulseKnowledgeSetup(false)` in the console shows the
// unfinished-setup state; `teampulseKnowledgeSetup(true)` restores it.
import { http, HttpResponse } from "msw";
import type {
  KnowledgeSpace,
  KnowledgeStatus,
} from "@/features/knowledge/types";
import { employee } from "../db";
import { API, authUser, fail, unauthorized } from "../http";
import { permissionsOf } from "../roles";

const minutes = (n: number) => new Date(Date.now() - n * 60_000).toISOString();
const days = (n: number) => minutes(n * 1440);
const nameOf = (id: number, fallback: string) => employee(id)?.name ?? fallback;

let setupDone = true;

function status(): KnowledgeStatus {
  return {
    enabled: setupDone,
    missing: setupDone ? [] : ["KB_PUBSUB_TOPIC", "KB_PUSH_SERVICE_ACCOUNT"],
    retention_days: 60,
    include_resource: true,
    directory_lookup: true,
    embeddings: "openai",
    push_path: "/api/integrations/google-chat/pubsub",
    push_audience: "http://127.0.0.1:8787/api/integrations/google-chat/pubsub",
    // Before the setup the directory lookup is refused: unmatched senders, none found there.
    senders: setupDone
      ? { chat_link: 9, event: 2, directory: 6, unknown: 1 }
      : { chat_link: 4, event: 0, directory: 0, unknown: 3 },
    // Questions in DMs, embeddings and project digests (not tied to one space).
    usage_30d_unassigned: { calls: 58, tokens_in: 96_400, tokens_out: 11_800 },
  };
}

const delivery = (
  state: KnowledgeSpace["subscription"]["state"],
  extra: Partial<KnowledgeSpace["subscription"]> = {},
): KnowledgeSpace["subscription"] => ({
  state,
  expires_at: state === "active" ? minutes(-180) : null,
  error: "",
  retry_at: null,
  ...extra,
});

const base = {
  google_space: "",
  app_member: true,
  requested_by: null,
  requested_at: null,
  request_reason: "",
  decided_by: null,
  decided_at: null,
  decision_note: "",
  recording_since: null,
  subscription: delivery(""),
  members: 0,
  messages_kept: 0,
  last_message_at: null,
  usage_30d: { calls: 0, tokens_in: 0, tokens_out: 0 },
} satisfies Omit<KnowledgeSpace, "id" | "name" | "recording">;

function seedSpaces(): KnowledgeSpace[] {
  const admin = nameOf(1, "Nitish Kumar");
  return [
    {
      ...base,
      id: 1,
      name: "ERP rollout",
      google_space: "spaces/AAA-erp",
      recording: "requested",
      requested_by: nameOf(2, "Rahul Sharma"),
      requested_at: minutes(95),
      request_reason:
        "We decide the ERP scope and dates here; it should be findable later.",
      members: 6,
    },
    {
      ...base,
      id: 2,
      name: "QA sync",
      google_space: "spaces/AAA-qa",
      recording: "requested",
      requested_by: nameOf(5, "Priya Nair"),
      requested_at: days(3),
    },
    {
      ...base,
      id: 3,
      name: "GeoInsights delivery",
      google_space: "spaces/AAA-geo",
      recording: "on",
      requested_by: nameOf(3, "Ananya Rao"),
      requested_at: days(20),
      decided_by: admin,
      decided_at: days(19),
      recording_since: days(19),
      subscription: delivery("active"),
      members: 5,
      messages_kept: 412,
      last_message_at: minutes(12),
      usage_30d: { calls: 124, tokens_in: 310_400, tokens_out: 42_150 },
    },
    {
      ...base,
      id: 4,
      name: "AI Automation",
      google_space: "spaces/AAA-ai",
      recording: "on",
      requested_by: nameOf(6, "Karan Shah"),
      requested_at: days(9),
      decided_by: admin,
      decided_at: days(8),
      recording_since: days(8),
      subscription: delivery("failed", {
        error:
          "Google has not given TeamPulse permission to read this space. A Google Workspace administrator has to approve it (setup guide, step 3).",
        retry_at: minutes(-35),
      }),
      members: 4,
      messages_kept: 0,
    },
    {
      ...base,
      id: 5,
      name: "Platform on-call",
      google_space: "spaces/AAA-oncall",
      recording: "on",
      requested_by: nameOf(2, "Rahul Sharma"),
      requested_at: days(30),
      decided_by: admin,
      decided_at: days(29),
      recording_since: days(29),
      subscription: delivery("suspended", {
        error: "Google stopped sending messages because TeamPulse lost a permission. Whoever runs the TeamPulse server can restore it (setup guide, “Paused by Google”).",
        retry_at: minutes(-20),
      }),
      members: 9,
      messages_kept: 1280,
      last_message_at: days(2),
      usage_30d: { calls: 311, tokens_in: 1_240_000, tokens_out: 98_700 },
    },
    {
      ...base,
      id: 6,
      name: "Design reviews",
      google_space: "spaces/AAA-design",
      recording: "on",
      requested_by: nameOf(3, "Ananya Rao"),
      requested_at: minutes(10),
      decided_by: admin,
      decided_at: minutes(2),
      recording_since: minutes(2),
      subscription: delivery("pending"),
      members: 3,
    },
    {
      ...base,
      id: 7,
      name: "Friday lunch",
      google_space: "spaces/AAA-lunch",
      recording: "rejected",
      requested_by: nameOf(4, "Arjun Mehta"),
      requested_at: days(14),
      decided_by: admin,
      decided_at: days(13),
      decision_note: "This is a social group.",
    },
    {
      ...base,
      id: 8,
      name: "Old migration",
      google_space: "spaces/AAA-old",
      recording: "stopped",
      requested_by: nameOf(2, "Rahul Sharma"),
      requested_at: days(70),
      decided_by: admin,
      decided_at: days(6),
      decision_note: "The migration project ended.",
      recording_since: days(69),
      messages_kept: 96,
    },
    {
      // The app was removed from the space: recording stopped, and nobody decided it.
      ...base,
      id: 10,
      name: "Vendor onboarding",
      google_space: "spaces/AAA-vendor",
      app_member: false,
      recording: "stopped",
      requested_by: nameOf(5, "Priya Nair"),
      requested_at: days(40),
      decided_at: days(4),
      decision_note: "TeamPulse was removed from the space.",
      recording_since: days(39),
      messages_kept: 31,
    },
    {
      ...base,
      id: 9,
      name: "Leadership",
      google_space: "spaces/AAA-lead",
      recording: "off",
      members: 4,
    },
  ];
}

let spaces = seedSpaces();
/** Recorded messages per person still holding text, for "delete their messages". */
const kept: Record<number, number> = { 2: 140, 3: 310, 5: 88, 6: 57 };
/** Notes made from their messages. They outlive the text: person 4 has notes and no messages left. */
const notes: Record<number, number> = { 2: 12, 3: 26, 4: 7, 5: 1 };

export function setKnowledgeSetup(done: boolean) {
  setupDone = done;
  spaces = seedSpaces();
}

function admin(request: Request) {
  const userId = authUser(request);
  if (userId === null) return { error: unauthorized() };
  if (
    permissionsOf(employee(userId)?.role ?? "")["knowledge.approve"] !==
    "everyone"
  )
    return {
      error: fail(403, "Only administrators can manage group chat recording."),
    };
  return { userId };
}

export const knowledgeHandlers = [
  http.get(`${API}/knowledge/status`, ({ request }) => {
    const who = admin(request);
    if ("error" in who) return who.error;
    return HttpResponse.json(status());
  }),

  http.get(`${API}/knowledge/spaces`, ({ request }) => {
    const who = admin(request);
    if ("error" in who) return who.error;
    return HttpResponse.json(spaces);
  }),

  http.post(
    `${API}/knowledge/spaces/:id/decision`,
    async ({ request, params }) => {
      const who = admin(request);
      if ("error" in who) return who.error;
      const space = spaces.find((s) => s.id === Number(params.id));
      if (!space) return fail(404, "That space is no longer known.");
      const body = (await request.json()) as {
        approve: boolean;
        note?: string;
      };
      if (space.recording !== "requested") return HttpResponse.json(space);
      if (body.approve && !setupDone)
        return fail(
          409,
          "Recording cannot start yet: the Google setup is not finished (missing KB_PUBSUB_TOPIC, KB_PUSH_SERVICE_ACCOUNT). See docs/KNOWLEDGE_BASE_SETUP.md.",
        );
      const at = new Date().toISOString();
      Object.assign(space, {
        recording: body.approve ? "on" : "rejected",
        decided_by: nameOf(who.userId, "You"),
        decided_at: at,
        decision_note: (body.note ?? "").slice(0, 300),
        ...(body.approve
          ? { recording_since: at, subscription: delivery("pending") }
          : {}),
      });
      return HttpResponse.json(space);
    },
  ),

  http.post(`${API}/knowledge/spaces/:id/stop`, async ({ request, params }) => {
    const who = admin(request);
    if ("error" in who) return who.error;
    const space = spaces.find((s) => s.id === Number(params.id));
    if (!space) return fail(404, "That space is no longer known.");
    const body = (await request.json()) as { note?: string };
    if (space.recording === "on" || space.recording === "requested")
      Object.assign(space, {
        recording: "stopped",
        decided_by: nameOf(who.userId, "You"),
        decided_at: new Date().toISOString(),
        decision_note: (body.note ?? "").slice(0, 300),
        subscription: delivery(""),
      });
    return HttpResponse.json(space);
  }),

  http.get(`${API}/knowledge/people/:id`, ({ request, params }) => {
    const who = admin(request);
    if ("error" in who) return who.error;
    const id = Number(params.id);
    if (!employee(id)) return fail(404, "That person was not found.");
    return HttpResponse.json({
      employee_id: id,
      kept: kept[id] ?? 0,
      notes: notes[id] ?? 0,
    });
  }),

  http.post(`${API}/knowledge/people/:id/forget`, ({ request, params }) => {
    const who = admin(request);
    if ("error" in who) return who.error;
    const id = Number(params.id);
    if (!employee(id)) return fail(404, "That person was not found.");
    const removed = { emptied: kept[id] ?? 0, notes: notes[id] ?? 0 };
    kept[id] = notes[id] = 0;
    return HttpResponse.json(removed);
  }),
];
