// Group chat recording for the company knowledge base. Mirrors
// backend/app/api/routes/knowledge.py (`_view` and `knowledge_status`).

/** off: nobody asked · requested: waiting for an administrator · on: recorded ·
 *  rejected / stopped: not recorded any more. */
export type Recording = "off" | "requested" | "on" | "rejected" | "stopped";

/** How Google delivers the space's messages. '' when there is nothing to deliver. */
export type DeliveryState =
  "" | "pending" | "active" | "suspended" | "failed" | "deleting";

export type KnowledgeSpace = {
  id: number;
  name: string;
  google_space: string;
  /** false once TeamPulse was removed from the space. */
  app_member: boolean;
  recording: Recording;
  requested_by: string | null;
  requested_at: string | null;
  request_reason: string;
  /** null for a stopped space nobody stopped: TeamPulse was removed from it. */
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string;
  /** Only messages sent after this are read. */
  recording_since: string | null;
  subscription: {
    state: DeliveryState;
    expires_at: string | null;
    /** Plain-language reason when messages are not arriving. */
    error: string;
    /** When TeamPulse tries again. */
    retry_at: string | null;
  };
  members: number;
  messages_kept: number;
  last_message_at: string | null;
  /** Model use for this space over the last 30 days (summaries, questions, digests, embeddings). */
  usage_30d?: Usage;
};

/** Model calls and tokens; we know tokens, not money. */
export type Usage = { calls: number; tokens_in: number; tokens_out: number };

export type KnowledgeStatus = {
  /** The Google side is configured: recording can be approved. */
  enabled: boolean;
  /** Server settings still to set, e.g. KB_PUBSUB_TOPIC. */
  missing: string[];
  retention_days: number;
  include_resource: boolean;
  directory_lookup: boolean;
  embeddings: string;
  push_path: string;
  push_audience: string;
  /** How group-chat senders were recognised so far (people, not messages). */
  senders: SenderSources;
  /** Model use over 30 days not tied to one space: questions in DMs, embeddings, project digests. */
  usage_30d_unassigned?: Usage;
};

export type SenderSources = {
  /** They messaged TeamPulse directly, so their Chat account is linked. */
  chat_link: number;
  /** Google put their email in the message. */
  event: number;
  /** Found through the Google directory lookup. */
  directory: number;
  /** Not matched to anyone in TeamPulse (yet). */
  unknown: number;
};

/** What deleting one person's messages would remove: messages that still hold text, and the
 *  short notes made from their messages (those outlive the text). */
export type PersonKept = { employee_id: number; kept: number; notes: number };

/** What was removed. */
export type Forgotten = { emptied: number; notes: number };
