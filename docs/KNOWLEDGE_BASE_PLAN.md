# Company knowledge base plan

The bot reads the Google Chat group spaces it is added to, turns the talk into short structured **events**
(who said what, about which project or task, when), and answers when someone mentions it, using those events,
the recent messages, and TeamPulse's own records. In a DM, a person can search everything they are allowed to see.

Edit freely before building: add, remove, reword, move between steps.

**Legend**
- Status: ✅ done · 🔧 in progress · 🆕 not started · ⛔ blocked
- Engine: **R** = from records, no AI tokens · **AI** = model call (OpenAI)

---

## Decisions so far

- The bot is **aware of all messages** in a space it is added to, but **replies only when mentioned**.
- Messages are **summarized in batches** from the last summarized message to the newest, not one call per message.
- The summary is a list of **structured events**, not free text, so it can be searched by person, project, task, space and date.
- **Raw messages are kept for a short time only**, then deleted. Events keep the IDs of the messages they came from.
- Routing stays with the model: "ask the knowledge base" is one more canonical command in `services/intent.py`.
  No new keyword routing (see the explicit-replies and intent-router decision).
- Access checks use the permission engine from `ACCESS_AND_ONBOARDING.md` (slice 1), for example `knowledge.read`
  with a reach, not hard-coded roles.

## Decisions (answered 2026-12-23)

| # | Question | Why it matters | Options | Answer |
|---|---|---|---|---|
| D1 | Will the Workspace admin approve full message access for the bot? | Without it the bot only sees messages that mention it, and the rolling summaries cannot work. Blocks step 1. | Yes, test in one space first / no (then only mentions, and this plan changes) | **Yes, test in one space first** |
| D2 | How long are raw messages kept? | Longer means summaries can be re-run with a better model and sources stay clickable; shorter means less stored personal data. Events are kept either way. | 30 / 60 / 90 days | **60 days** (`KB_RAW_RETENTION_DAYS=60`) |
| D3 | Which spaces are captured? | Avoids recording a space by accident (for example a social channel) and gives a clear moment to tell members. | An admin opts each space in / every space the bot is added to | **Request and approve:** a manager or employee in the space requests recording; an admin approves or rejects it. See "Recording requests" in step 2. |
| D4 | Where do embeddings run? | Only events are embedded, so OpenAI cost is small; local is free but needs Ollama running next to production. | OpenAI small embedding model / local `nomic-embed-text` | **OpenAI for now, switchable** (`KB_EMBEDDINGS=openai` or `local`). See step 5. |
| D5 | How are group senders mapped when they never messaged the bot directly (no `ChatLink`)? | Every event needs the right person. `ChatLink` only exists after someone messages the bot in a DM. | Look up the email with the Admin SDK Directory API / ask each person to message the bot once | **Directory API lookup** (read-only user scope, needs admin approval with D1) |

---

## Rules

1. **DMs are never captured.** Only group spaces where an admin approved recording (D3).
2. **Tell people.** When recording is approved, the bot posts one message in the space saying it now reads the space,
   who approved it, and how to ask it. Nothing sent before approval is captured.
3. **A reply in a group is read by everyone in that space.** In a group, answer only from (a) that space's own events
   and messages and (b) records **every member of the space** may see. Never use something only the asker can see.
   Anything more private is answered in a DM.
4. **In a DM**, a person may search events from spaces they are a member of, plus records they may see.
5. The permission filter runs **in SQL, before** the model reads anything.
6. **Delete on request:** an admin can delete one person's raw messages and the events they are the source of.
7. Small talk is dropped by the summarizer and never stored as an event.

---

## Build order

| Step | What | Engine | Depends on | Status |
|---|---|---|---|---|
| **1** | Test with one space: receive all messages through the Workspace Events API | — | admin approval of the scopes (D1, D5) | 🆕 |
| **2** | Capture: recording requests and approval, spaces, members, raw messages, sender mapping, retention job | R | 1 | 🆕 |
| **3** | Summarize into events, plus events from TeamPulse records | AI + R | 2 | 🆕 |
| **4** | Answer when mentioned in a group | AI | 3, access slice 1 | 🆕 |
| **5** | Search across all sources from a DM, digests, milestones | AI + R | 4 | 🆕 |
| **6** | Admin pages, tracing, cost per space | R | 2 | 🆕 |

Before step 3: OpenAI credits are added and the chatbot eval runs (summaries and answers need the model).
Steps 1–3 can run while the access slices are built; step 4 waits for access slice 1.

---

## Step 1: test with one space (go / no-go)

A Chat app in a space normally receives only messages that mention it. To receive every message:

1. Create a Pub/Sub topic and a push subscription to a new TeamPulse endpoint.
2. Create a Workspace Events API subscription on the test space for `google.workspace.chat.message.v1.created`
   (and `.updated`, `.deleted`), with app authentication. This needs the Workspace admin to approve the scope.
3. Ask the admin to approve the Admin SDK Directory API read-only user scope at the same time (D5).
4. Send messages in the space from 2–3 people, with and without threads, and one edited and one deleted message.
   At least one sender must have no `ChatLink`.

**Pass when** TeamPulse receives every message, each with: the message name, the sender's `users/{id}`, the thread,
the time, and the text; edits and deletes arrive too; and the Directory API returns the email of the sender who has
no `ChatLink`. If this fails, stop and revisit the plan.

---

## Step 2: capture

### Tables

```
chat_space          id, google_space (unique), name, project_id NULL,
                    recording ('off' | 'requested' | 'on' | 'rejected' | 'stopped'),
                    requested_by, requested_at, request_reason,
                    decided_by NULL, decided_at NULL, decision_note NULL,
                    summarized_upto_message_id NULL, last_message_at
chat_space_member   space_id, employee_id NULL, google_user, joined_at, left_at NULL
chat_message        id, space_id, google_message (unique), thread_key, sender_employee_id NULL, sender_google_user,
                    sent_at, text, edited_at NULL, deleted_at NULL, summarized (bool)
```

### Recording requests (D3)

1. A manager or an employee who is a member of the space mentions the bot: "@TeamPulse record this space"
   (one canonical command in `intent.py`), with an optional reason. Space status becomes `requested`.
2. Every admin gets a Chat card: space name, members count, who asked, the reason, and **Approve** / **Reject** buttons.
   The same queue is on the website (step 6). The decision is written to the audit log.
3. **Approve:** status `on`; the Events API subscription is created; the bot posts the notice from rule 2.
   **Reject:** status `rejected`; the requester gets the admin's note; nothing is captured.
4. An admin can stop recording at any time (status `stopped`; the subscription is deleted; existing events stay
   until retention or a delete request). A new request is needed to start again.
5. Only messages sent after approval are captured. Requests from people outside TeamPulse are ignored.
6. With the new permission engine, "request recording" and "approve recording" are permissions
   (for example `knowledge.request_recording`, `knowledge.approve_recording`), defaulting to employees/managers and admins.

### Capture rules

- **Idempotent:** a message with a known `google_message` is updated, never inserted twice (Pub/Sub can deliver twice).
- **Sender mapping (D5):** `ChatLink.google_user` first; if missing, look up the email with the Admin SDK Directory API
  and match `Employee.email`; cache the result in `chat_space_member`. Senders with no match are kept with
  `sender_google_user` only and shown as "someone outside TeamPulse".
- **Members:** synced from the Chat API when a space is opted in, and on membership events.
- **Edits** replace the text and mark the message for re-summarizing. **Deletes** remove the text and the events
  that came only from it.
- **Retention job (nightly):** delete `chat_message.text` older than `KB_RAW_RETENTION_DAYS` (default 60, D2). Events stay.

**Tests:** duplicate delivery; edit; delete; sender without `ChatLink` (mapped by the Directory API); unknown sender;
message in a space that is not `on` (ignored); request → approve; request → reject; stop recording; a request from a
person without the permission (refused).

---

## Step 3: summarize into events

### Tables

```
kb_event   id, kind, occurred_at, actor_employee_id NULL, space_id NULL, project_id NULL, work_item_id NULL,
           text (one sentence), confidence, superseded_by NULL, source ('chat' | 'record'), source_ids (json),
           created_at, search (tsvector), embedding (vector, step 5)
kb_link    event_id, entity_type ('employee' | 'project' | 'work_item' | 'team' | 'space'), entity_id, role ('actor' | 'about' | 'mentioned')
```

Event kinds (start small, add later): `completion_claim`, `progress`, `blocker`, `decision`, `deadline_change`,
`request`, `question_open`, `answer`, `risk`, `handover`.

### When the summarizer runs (per space)

- after **30** new messages, or after **10 quiet minutes** with new messages, and
- **before the bot answers a mention** in that space, so it is never out of date.

Each thread is summarized on its own (one Google Chat thread is usually one topic).

### What the model gets and returns

- **In:** the new messages, one per line, as `[message id] [sender name (employee id)] [time]: text`; the space's
  linked project; the open events of the last 14 days for this space (so it can update them); the names and codes of
  projects and tasks the space's members share.
- **Out (OpenAI structured outputs, strict schema):** a list of events, each with kind, actor employee id
  (from the input only), project / task ids (from the input only), one-sentence text, confidence, source message ids,
  and `supersedes` (an earlier event id) when a message changes an earlier one ("not done yet" after "done").
- Ids the model returns are checked against the input; unknown ids are dropped.

### Events from TeamPulse records (no AI)

Task completed, status changed, due date changed, dependency added or resolved, check-in answered, update request
sent or answered: each becomes a `kb_event` with `source='record'`, written where the change already happens.
These are free and exact, and they make "after X was completed" queries work.

### Quality check

A LangSmith dataset of 5–10 realistic conversations (written by hand), with the expected events.
Measure: right person, right project or task, nothing invented, small talk dropped, corrections handled.
Run it whenever the summarizer prompt or model changes.

---

## Step 4: answer when mentioned in a group

1. The mention arrives through the normal Chat app event. `intent.py` maps it to a command; questions about past
   talk or work map to the new `knowledge` command.
2. Summarize any unsummarized messages in the space first (step 3).
3. Build the context, filtered by rule 3 (everyone in the space may see it):
   - events about the people, projects, tasks and dates in the question,
   - the newest events in this space,
   - the last 10–20 raw messages (so "what he said above" works).
4. The model answers in short Chat markdown, with a source for each fact (a link to the message or the record).
5. If the answer needs data only the asker may see, reply in the group with what can be shared and offer a DM.

**Tests:** "what did we decide about the export format?"; "is Priya's test suite unblocked?"; a question about a
project one member cannot see (answer must not use it); a question with no events (must say it does not know).

---

## Step 5: search from a DM, digests, milestones

- **Search:** Postgres full-text search (`search` tsvector) plus `pgvector` similarity on `kb_event.embedding`.
  Only events are embedded, never raw messages. Needs the `pgvector/pgvector:pg17` image instead of `postgres:17-alpine`.
- **Embeddings switch (D4):** `KB_EMBEDDINGS=openai` (default, OpenAI small embedding model) or `local`
  (`nomic-embed-text` through Ollama, `KB_EMBEDDINGS_URL`). Each event stores the embedding model name.
  The two models give vectors of different sizes, so switching starts a background job that re-embeds all events;
  until it finishes, search uses full-text only. Full-text search works with either setting and without embeddings.
- **Query flow:** the model turns the question into filters (people, projects, tasks, spaces, date range, a milestone
  anchor) with a tool call; SQL applies the filters and the permission rule; text and vector search rank the rows;
  the model answers from the top 20, with sources.
- **Digests (nightly):** one summary per space and per project for each day, and one per month from the daily ones.
  Questions about a long period ("what happened in GeoInsights in November") use digests, not raw events.
- **Milestones:** a `completion_claim` or a record `completed` event is an anchor; "after the feature was done" becomes
  a date filter that starts at that event.

---

## Step 6: admin and operations (website, observability only)

- Recording requests: pending, approved, rejected, stopped; approve, reject and stop from here as well as from Chat.
- Spaces: recording status, members, last summarized message, events per day.
- Retention setting (D2); embeddings setting and re-embed progress (D4); delete one person's data (rule 6).
- LangSmith traces for the summarizer and for answers (`kb_summarize`, `kb_answer`).
- Cost per space per day (tokens in and out), so a busy space is visible early.

---

## Risks

| Risk | Mitigation |
|---|---|
| The admin does not approve full message access or the Directory scope | Step 1 finds this first; fall back to mentions only, or to asking people to DM the bot once |
| Admins ignore recording requests | Reminder card after 2 working days; pending requests shown on the website |
| The summarizer links a statement to the wrong person | Sender ids come from the input, never from the model's guess; quality check in step 3 |
| A group answer reveals private data | Rule 3, enforced in SQL; a test for it in step 4 |
| Cost grows with busy spaces | Batching, small model for summaries, cost per space in step 6 |
| People are uneasy about being recorded | Rules 1, 2 and 6; short retention |
