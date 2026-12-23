import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";
import {
  AlertCircle,
  Check,
  Loader2,
  LockKeyhole,
  MessagesSquare,
  Square,
  Trash2,
  TriangleAlert,
  X,
} from "lucide-react";
import { Badge, Empty, FormError, type BadgeTone } from "@/components/ui";
import { ago } from "@/lib/format";
import { errorMessage } from "@/lib/forms";
import {
  useNow,
  useWorkspace,
  useWorkspaceMutation,
} from "@/features/workspace/hooks";
import {
  decideSpace,
  knowledgeSpacesQuery,
  knowledgeStatusQuery,
} from "../api";
import { dayLabel, plural, timeLabel, usageLine } from "../format";
import {
  focusIfLost,
  useArrival,
  useFocusAfterDecision,
  type Arrival,
} from "../hooks";
import type { Forgotten, KnowledgeSpace, KnowledgeStatus } from "../types";
import { DeclineDialog, ForgetDialog, StopDialog } from "./RecordingDialogs";
import "./knowledge.css";

/** Settings → Group chat recording. Links and notifications point here. */
export const RECORDING_ANCHOR = "group-chat-recording";

type Health = {
  label: string;
  badge: BadgeTone;
  /** Row tint; null keeps a calm row. */
  tint: "red" | "amber" | "neutral" | null;
};

/** Whether a recorded space's messages are reaching TeamPulse, in plain words. */
export function deliveryOf(space: KnowledgeSpace): Health {
  if (!space.app_member)
    return { label: "TeamPulse was removed", badge: "amber", tint: "amber" };
  switch (space.subscription.state) {
    case "active":
      return { label: "Messages arriving", badge: "green", tint: null };
    case "suspended":
      return { label: "Paused by Google", badge: "amber", tint: "amber" };
    case "failed":
      return { label: "Messages not arriving", badge: "red", tint: "red" };
    case "deleting":
      return { label: "Stopping", badge: "neutral", tint: "neutral" };
    default:
      return { label: "Starting", badge: "neutral", tint: "neutral" };
  }
}

/**
 * The admin section, or nothing. Someone without the permission who follows a
 * link to it gets a short explanation instead of an empty page.
 */
export function GroupChatRecordingSection({ allowed }: { allowed: boolean }) {
  const hash = useRouterState({ select: (s) => s.location.hash });
  const visit = useRouterState({
    select: (s) => s.location.state.__TSR_key ?? s.location.href,
  });
  const linked = hash.replace(/^#/, "") === RECORDING_ANCHOR;
  if (allowed) return <GroupChatRecording linked={linked} visit={visit} />;
  return linked ? <NotAllowed linked={linked} visit={visit} /> : null;
}

function NotAllowed(arrival: Arrival) {
  const section = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useArrival(section, heading, arrival);
  return (
    <section
      id={RECORDING_ANCHOR}
      ref={section}
      className="panel kb-forbidden tone-neutral"
      aria-labelledby="kb-forbidden-title"
    >
      <LockKeyhole size={20} aria-hidden="true" />
      <div>
        <h3 id="kb-forbidden-title" ref={heading} tabIndex={-1}>
          Group chat recording
        </h3>
        <p>
          Administrators decide which Google Chat spaces TeamPulse records. To
          ask for a space, mention TeamPulse in it with{" "}
          <code>record this space</code>.
        </p>
      </div>
    </section>
  );
}

function GroupChatRecording(arrival: Arrival) {
  const status = useQuery(knowledgeStatusQuery());
  const spaces = useQuery(knowledgeSpacesQuery());
  const section = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useArrival(section, heading, arrival);

  const list = useMemo(() => spaces.data ?? [], [spaces.data]);
  const waiting = list
    .filter((s) => s.recording === "requested")
    .sort((a, b) => (a.requested_at ?? "").localeCompare(b.requested_at ?? ""));
  const recorded = list.filter((s) => s.recording === "on");
  const others = list
    .filter((s) => ["off", "rejected", "stopped"].includes(s.recording))
    .sort((a, b) =>
      (b.decided_at ?? b.requested_at ?? "").localeCompare(
        a.decided_at ?? a.requested_at ?? "",
      ),
    );
  // Unknown status does not block: the server refuses an approval it cannot honour.
  const blocked = status.data ? !status.data.enabled : false;
  const retention = status.data?.retention_days;

  return (
    <div className="kb" id={RECORDING_ANCHOR} ref={section}>
      <section className="panel kb-intro" aria-labelledby="kb-title">
        <div className="panel-heading">
          <div>
            <h2 id="kb-title" ref={heading} tabIndex={-1}>
              Group chat recording
            </h2>
            <p>
              TeamPulse reads a Google Chat space only after someone in it asks
              and an administrator approves, and the space is told. It reads new
              messages, never earlier ones and never direct messages, and keeps
              their text for{" "}
              {retention ? plural(retention, "day") : "a limited time"}. Short
              notes on what is decided, finished or blocked are kept after that.
              You can decide here or in Google Chat.
            </p>
          </div>
          <MessagesSquare size={20} aria-hidden="true" />
        </div>
        <Loading status={status} spaces={spaces} focus={heading} />
        {status.data && blocked && <SetupNotice status={status.data} />}
      </section>
      {spaces.data && (
        <>
          <Waiting spaces={waiting} blocked={blocked} />
          <Recorded spaces={recorded} retention={retention} />
          {others.length > 0 && <NotRecorded spaces={others} />}
        </>
      )}
      <ForgetPerson retention={retention} />
      {status.data && <Details status={status.data} />}
    </div>
  );
}

type Loadable = {
  data?: unknown;
  error: Error | null;
  isPending: boolean;
  refetch: () => unknown;
};

/** One line for what is still loading or did not load, with one button that tries it all again. */
function Loading({
  status,
  spaces,
  focus,
}: {
  status: Loadable;
  spaces: Loadable;
  /** Takes the focus when "Try again" goes away. */
  focus: { current: HTMLElement | null };
}) {
  const setupFailed = Boolean(status.error && !status.data);
  const spacesFailed = Boolean(spaces.error && !spaces.data);
  const error = (spacesFailed && spaces.error) || (setupFailed && status.error);
  const pending = spaces.isPending
    ? "Loading spaces…"
    : status.isPending
      ? "Loading the recording setup…"
      : "";
  return (
    <>
      {/* Always there, so that a change in it is announced. */}
      <div role="status">
        {pending && (
          <p className="kb-notice">
            <Loader2 size={16} className="spin" aria-hidden="true" />
            {pending}
          </p>
        )}
      </div>
      {error && (
        <div className="kb-notice tone-red" role="alert">
          <AlertCircle size={16} aria-hidden="true" />
          <div>
            <strong>
              {spacesFailed && setupFailed
                ? "The spaces and the recording setup didn’t load."
                : spacesFailed
                  ? "The spaces didn’t load."
                  : "The recording setup didn’t load."}
            </strong>
            <p>{errorMessage(error)}</p>
          </div>
          <button
            className="button small"
            onClick={() => {
              focus.current?.focus({ preventScroll: true });
              if (setupFailed) void status.refetch();
              if (spacesFailed) void spaces.refetch();
            }}
          >
            Try again
          </button>
        </div>
      )}
    </>
  );
}

/** Approving is off until the server is set up, so this stays above everything else. */
function SetupNotice({ status }: { status: KnowledgeStatus }) {
  return (
    <div className="kb-notice tone-amber">
      <TriangleAlert size={16} aria-hidden="true" />
      <div>
        <strong>
          The Google setup isn’t finished, so recording can’t start.
        </strong>
        <p>
          Approving stays off until the server has{" "}
          {status.missing.map((m, i) => (
            <span key={m}>
              {i > 0 && (i === status.missing.length - 1 ? " and " : ", ")}
              <code>{m}</code>
            </span>
          ))}
          . The steps are in <code>docs/KNOWLEDGE_BASE_SETUP.md</code>.
          {directoryRefused(status) &&
            " Some senders could not be matched either; step 4 covers that."}
        </p>
      </div>
    </div>
  );
}

/** Unmatched senders and none found through the directory, although the lookup is on. */
const directoryRefused = (status: KnowledgeStatus) =>
  status.directory_lookup &&
  (status.senders?.unknown ?? 0) > 0 &&
  (status.senders?.directory ?? 0) === 0;

/** A heading with its count and what in the list needs attention. */
function ListTitle({
  title,
  count,
  children,
}: {
  title: string;
  count: number;
  children?: ReactNode;
}) {
  return (
    <>
      {title}
      {count > 0 && <span className="kb-count">{count}</span>}
      {children}
    </>
  );
}

// ---- Waiting for a decision ---------------------------------------------------------

function Waiting({
  spaces,
  blocked,
}: {
  spaces: KnowledgeSpace[];
  blocked: boolean;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const onDecide = useFocusAfterDecision(spaces, heading);
  return (
    <section
      className={"panel kb-list" + (spaces.length ? " tone-amber" : "")}
      aria-labelledby="kb-waiting-title"
    >
      <div className="panel-heading">
        <div>
          <h3 id="kb-waiting-title" ref={heading} tabIndex={-1}>
            <ListTitle
              title="Requests waiting for your decision"
              count={spaces.length}
            />
          </h3>
          <p>
            {spaces.length
              ? "Nothing in these spaces is read until you approve."
              : "No requests are waiting."}
          </p>
        </div>
      </div>
      {spaces.length > 0 && (
        <ul className="kb-rows">
          {spaces.map((s) => (
            <RequestRow
              key={s.id}
              space={s}
              blocked={blocked}
              onDecide={onDecide}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function RequestRow({
  space: s,
  blocked,
  onDecide,
}: {
  space: KnowledgeSpace;
  blocked: boolean;
  onDecide: (id: number) => void;
}) {
  const now = useNow();
  const [declining, setDeclining] = useState(false);
  const approve = useWorkspaceMutation(
    decideSpace,
    `Approved. TeamPulse starts reading “${s.name}” as soon as Google confirms, and tells the space.`,
  );
  const removed = !s.app_member;
  const cannot = blocked || removed;
  const why = `kb-why-${s.id}`;
  return (
    <li className="kb-row">
      <div className="kb-row-main">
        <div className="kb-row-title">
          <strong>{s.name}</strong>
        </div>
        <p className="kb-row-meta">
          Asked by {s.requested_by ?? "someone"}
          {s.requested_at && (
            <>
              {" · "}
              <time dateTime={s.requested_at} title={dayLabel(s.requested_at)}>
                {ago(s.requested_at, now)}
              </time>
            </>
          )}
          {" · "}
          {s.members
            ? plural(s.members, "member") + " known"
            : "Members not known yet"}
        </p>
        {s.request_reason && <p className="kb-quote">“{s.request_reason}”</p>}
        {cannot && (
          <p className="kb-note" id={why}>
            {removed
              ? "TeamPulse is no longer in this space, so it can’t be recorded. Someone has to add it again and ask again."
              : "Approving is possible once the Google setup is finished."}
          </p>
        )}
        <FormError
          message={approve.error ? errorMessage(approve.error) : ""}
          icon={<AlertCircle size={16} />}
        />
      </div>
      <div className="kb-actions">
        <button
          className="button small primary"
          disabled={cannot}
          // Not `disabled` while it is sent: that would drop the keyboard focus.
          aria-disabled={approve.isPending || undefined}
          aria-describedby={cannot ? why : undefined}
          aria-label={`Approve recording ${s.name}`}
          onClick={() => {
            if (approve.isPending) return;
            onDecide(s.id);
            approve.mutate({ id: s.id, approve: true, note: "" });
          }}
        >
          {approve.isPending ? (
            <Loader2 size={13} className="spin" aria-hidden="true" />
          ) : (
            <Check size={13} aria-hidden="true" />
          )}
          Approve
        </button>
        <button
          className="button small"
          disabled={approve.isPending}
          aria-label={`Decline recording ${s.name}`}
          onClick={() => setDeclining(true)}
        >
          <X size={13} aria-hidden="true" />
          Decline
        </button>
      </div>
      {declining && (
        <DeclineDialog
          space={s}
          onDecide={onDecide}
          onClose={() => setDeclining(false)}
        />
      )}
    </li>
  );
}

// ---- Recorded ------------------------------------------------------------------------

function Recorded({
  spaces,
  retention,
}: {
  spaces: KnowledgeSpace[];
  retention?: number;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const onDecide = useFocusAfterDecision(spaces, heading);
  // Only the rows are tinted: one space in trouble must not paint the healthy ones.
  const healths = spaces.map(deliveryOf);
  const failing = healths.filter((h) => h.tint === "red").length;
  const paused = healths.filter((h) => h.tint === "amber").length;
  return (
    <section className="panel kb-list" aria-labelledby="kb-recorded-title">
      <div className="panel-heading">
        <div>
          <h3 id="kb-recorded-title" ref={heading} tabIndex={-1}>
            <ListTitle title="Recorded" count={spaces.length}>
              {failing > 0 && (
                <Badge value={`${failing} not arriving`} tone="red" />
              )}
              {paused > 0 && <Badge value={`${paused} paused`} tone="amber" />}
            </ListTitle>
          </h3>
          <p>Spaces TeamPulse reads now, and whether their messages arrive.</p>
        </div>
      </div>
      {spaces.length ? (
        <ul className="kb-rows">
          {spaces.map((s, i) => (
            <RecordedRow
              key={s.id}
              space={s}
              health={healths[i]}
              retention={retention}
              onDecide={onDecide}
            />
          ))}
        </ul>
      ) : (
        <Empty
          title="No space is recorded"
          description="When someone mentions TeamPulse in a Google Chat space with “record this space” and you approve it, the space shows here."
        />
      )}
    </section>
  );
}

function RecordedRow({
  space: s,
  health,
  retention,
  onDecide,
}: {
  space: KnowledgeSpace;
  health: Health;
  retention?: number;
  onDecide: (id: number) => void;
}) {
  const now = useNow();
  const [stopping, setStopping] = useState(false);
  const trouble =
    s.subscription.state === "failed" || s.subscription.state === "suspended";
  return (
    <li className={"kb-row" + (health.tint ? " tone-" + health.tint : "")}>
      <div className="kb-row-main">
        <div className="kb-row-title">
          <strong>{s.name}</strong>
          <Badge value={health.label} tone={health.badge} />
        </div>
        <p className="kb-row-meta">
          Approved by {s.decided_by ?? "an administrator"}
          {s.decided_at && ` on ${dayLabel(s.decided_at)}`}
        </p>
        <ul className="kb-stats" aria-label={`${s.name} in numbers`}>
          <li>{plural(s.members, "member")}</li>
          <li>{plural(s.messages_kept, "message")} kept</li>
          <li>
            {s.last_message_at ? (
              <>
                Last message{" "}
                <time
                  dateTime={s.last_message_at}
                  title={dayLabel(s.last_message_at)}
                >
                  {ago(s.last_message_at, now)}
                </time>
              </>
            ) : (
              "No messages yet"
            )}
          </li>
        </ul>
        <p className="kb-usage">
          {s.usage_30d?.calls
            ? "Model use, last 30 days: " + usageLine(s.usage_30d)
            : "No model use yet"}
        </p>
        {trouble && (
          <div className="kb-problem" role="status">
            <TriangleAlert size={15} aria-hidden="true" />
            <p>
              {s.subscription.error ||
                (s.subscription.state === "suspended"
                  ? "Google paused delivery."
                  : "Messages are not arriving.")}
              {s.subscription.retry_at &&
                ` TeamPulse tries again ${timeLabel(s.subscription.retry_at)}.`}
            </p>
          </div>
        )}
        {s.subscription.state === "pending" && s.app_member && (
          <p className="kb-note">
            Waiting for Google to start sending this space’s messages. This
            usually takes a minute.
          </p>
        )}
        {!s.app_member && (
          <p className="kb-note">
            TeamPulse was removed from this space, so nothing new is read.
          </p>
        )}
      </div>
      <div className="kb-actions">
        <button
          className="button small kb-danger"
          aria-label={`Stop recording ${s.name}`}
          onClick={() => setStopping(true)}
        >
          <Square size={12} aria-hidden="true" />
          Stop
        </button>
      </div>
      {stopping && (
        <StopDialog
          space={s}
          retention={retention}
          onDecide={onDecide}
          onClose={() => setStopping(false)}
        />
      )}
    </li>
  );
}

// ---- Not recorded (history) ----------------------------------------------------------

const ENDED: Record<string, string> = {
  stopped: "Stopped",
  rejected: "Declined",
  off: "Nobody asked",
};

/** "Stopped by Nitish Kumar on 17 Dec 2026 · asked by Rahul Sharma". Nobody is named when nobody
 *  decided: TeamPulse was removed from the space. */
function endedLine(s: KnowledgeSpace) {
  if (s.recording === "off")
    return s.app_member
      ? "TeamPulse is in this space and reads nothing."
      : "TeamPulse left this space.";
  return (
    ENDED[s.recording] +
    (s.decided_by ? ` by ${s.decided_by}` : "") +
    (s.decided_at ? ` on ${dayLabel(s.decided_at)}` : "") +
    (s.requested_by ? ` · asked by ${s.requested_by}` : "")
  );
}

function NotRecorded({ spaces }: { spaces: KnowledgeSpace[] }) {
  return (
    <section
      className="panel kb-list kb-fold"
      aria-labelledby="kb-not-recorded-title"
    >
      <details>
        <summary>
          <h3 id="kb-not-recorded-title">
            <ListTitle title="Not recorded" count={spaces.length} />
          </h3>
          <small>
            Spaces TeamPulse is in but doesn’t read, and past decisions.
          </small>
        </summary>
        <ul className="kb-rows">
          {spaces.map((s) => (
            <li key={s.id} className="kb-row">
              <div className="kb-row-main">
                <div className="kb-row-title">
                  <strong>{s.name}</strong>
                  <Badge
                    value={ENDED[s.recording] ?? ENDED.off}
                    tone="neutral"
                    plain
                  />
                </div>
                <p className="kb-row-meta">{endedLine(s)}</p>
                {s.decision_note &&
                  (s.decided_by ? (
                    <p className="kb-quote">“{s.decision_note}”</p>
                  ) : (
                    <p className="kb-note">{s.decision_note}</p>
                  ))}
              </div>
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}

// ---- Delete one person's recorded messages ---------------------------------------------

/** "Deleted what Rahul Sharma said: 140 messages and 12 notes." */
const resultLine = (name: string, { emptied, notes }: Forgotten) =>
  emptied || notes
    ? `Deleted what ${name} said: ${[
        emptied && plural(emptied, "message"),
        notes && plural(notes, "note"),
      ]
        .filter(Boolean)
        .join(" and ")}.`
    : `${name} had nothing left to delete.`;

function ForgetPerson({ retention }: { retention?: number }) {
  const state = useWorkspace();
  const people = useMemo(
    () => [...state.directory].sort((a, b) => a.name.localeCompare(b.name)),
    [state.directory],
  );
  const [personId, setPersonId] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState("");
  const person = people.find((p) => String(p.id) === personId);
  const heading = useRef<HTMLHeadingElement>(null);
  // Deleting clears the choice, which disables the button that had the focus.
  useEffect(() => {
    if (result) focusIfLost(heading.current);
  }, [result]);
  return (
    <section className="panel kb-forget" aria-labelledby="kb-forget-title">
      <div className="panel-heading">
        <div>
          <h3 id="kb-forget-title" ref={heading} tabIndex={-1}>
            Delete a person’s recorded messages
          </h3>
          <p>
            For when someone asks to have what they said removed. The text of
            every message they sent in a recorded space is deleted now, instead
            of after {retention ? plural(retention, "day") : "the usual period"}
            , and so is every note made from those messages.
          </p>
        </div>
        <Trash2 size={20} aria-hidden="true" />
      </div>
      <div className="kb-forget-body">
        <label>
          Person
          <select
            value={personId}
            onChange={(e) => {
              setPersonId(e.target.value);
              setResult("");
            }}
          >
            <option value="">Choose someone</option>
            {people.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
                {p.title && ` · ${p.title}`}
                {p.active ? "" : " (left)"}
              </option>
            ))}
          </select>
        </label>
        <button
          className="button small kb-danger"
          disabled={!person}
          onClick={() => setConfirming(true)}
        >
          <Trash2 size={13} aria-hidden="true" />
          Delete their messages
        </button>
      </div>
      <p className="kb-result" aria-live="polite">
        {result}
      </p>
      {confirming && person && (
        <ForgetDialog
          person={person}
          onClose={() => setConfirming(false)}
          onDone={(removed) => {
            setConfirming(false);
            setPersonId("");
            setResult(resultLine(person.name, removed));
          }}
        />
      )}
    </section>
  );
}

// ---- Details: the setup in facts ---------------------------------------------------------

function Details({ status }: { status: KnowledgeStatus }) {
  // The setup notice already says so when the setup is not finished.
  const unmatched = status.enabled && directoryRefused(status);
  return (
    <section
      className={"panel kb-fold" + (unmatched ? " tone-amber" : "")}
      aria-labelledby="kb-details-title"
    >
      <details>
        <summary>
          <h3 id="kb-details-title">
            Details
            {unmatched && <Badge value="Senders not matched" tone="amber" />}
          </h3>
          <small>Google setup, sender matching, search and model use.</small>
        </summary>
        {unmatched && (
          <div className="kb-notice">
            <TriangleAlert size={16} aria-hidden="true" />
            <p>
              Some senders could not be matched. Google may be refusing the
              directory lookup: see step 4 of{" "}
              <code>docs/KNOWLEDGE_BASE_SETUP.md</code>.
            </p>
          </div>
        )}
        <dl className="kb-facts">
          <div>
            <dt>Google setup</dt>
            <dd>
              <Badge
                value={status.enabled ? "Ready" : "Not finished"}
                tone={status.enabled ? "green" : "amber"}
              />
            </dd>
          </div>
          <div>
            <dt>Message text kept</dt>
            <dd>{plural(status.retention_days, "day")}</dd>
          </div>
          <div>
            <dt>Senders recognised</dt>
            <SenderRecognition status={status} />
          </div>
          <div>
            <dt>Search uses</dt>
            <dd>
              {status.embeddings === "local"
                ? "A local model"
                : status.embeddings === "openai"
                  ? "OpenAI"
                  : status.embeddings}
            </dd>
          </div>
          <div>
            <dt>Model use not tied to a space (30 days)</dt>
            <dd>
              {status.usage_30d_unassigned?.calls
                ? usageLine(status.usage_30d_unassigned)
                : "None yet"}
              <small className="kb-dd-note">
                Questions in direct messages, search indexing and project
                summaries
              </small>
            </dd>
          </div>
        </dl>
      </details>
    </section>
  );
}

/** How the people who wrote in recorded spaces were matched to TeamPulse accounts. */
function SenderRecognition({ status }: { status: KnowledgeStatus }) {
  // An older server sends no counts: fall back to the method alone.
  const s = status.senders as KnowledgeStatus["senders"] | undefined;
  const method = status.directory_lookup
    ? "Through TeamPulse links, the message and the Google directory"
    : "Only people linked to TeamPulse";
  if (!s) return <dd>{method}</dd>;
  const known = s.chat_link + s.event + s.directory;
  const total = known + s.unknown;
  if (!total)
    return (
      <dd>
        None yet
        <small className="kb-dd-note">{method}</small>
      </dd>
    );
  const parts = [
    s.chat_link && `${s.chat_link} linked to TeamPulse`,
    s.event && `${s.event} from the message`,
    s.directory && `${s.directory} through the directory`,
    s.unknown && `${s.unknown} not matched`,
  ].filter(Boolean);
  return (
    <dd>
      {known} of {total} {total === 1 ? "person" : "people"}
      <small className="kb-dd-note">{parts.join(" · ")}</small>
    </dd>
  );
}
