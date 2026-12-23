# Group chat recording: setup and the step 1 test

This turns on recording of Google Chat **group spaces** for the company knowledge base
(docs/KNOWLEDGE_BASE_PLAN.md). Nothing is recorded until someone in a space asks and an administrator approves.
Direct messages are never recorded.

You need:
- the Google Cloud project of the existing TeamPulse Chat app (the one in `GOOGLE_CHAT_SERVICE_ACCOUNT_FILE`),
- a Google Workspace **super administrator** for two approvals,
- TeamPulse reachable over HTTPS at `APP_URL` (the same public address Google Chat already calls).

The steps take about 30 minutes, but Google can need up to 24 hours before an approval (step 3) works everywhere. Do it once
per company.

---

## 1. Turn on the APIs

In the Google Cloud console of the Chat app's project, **APIs & Services → Library**, enable:

| API | Why |
|---|---|
| Google Workspace Events API | Sends every new, edited and deleted message of an approved space |
| Cloud Pub/Sub API | Carries those events to TeamPulse |
| Google Workspace Marketplace SDK | Lets the Workspace admin approve the app's extra permission |
| Admin SDK API | Finds who sent a message when that person never messaged the bot (decision D5) |

The Google Chat API is already on.

## 2. Create the Pub/Sub topic and push subscription

Replace `PROJECT_ID`, `PROJECT_NUMBER`, `APP_URL` and `CHAT_APP_ACCOUNT`. The last one is the **Service account email** shown
under **Google Chat API → Configuration**: Chat apps built as Workspace add-ons publish with it, other Chat apps with
`chat-api-push@…`. Google's pages differ on which applies, so grant both. Run in Cloud Shell, as someone who may use the
service accounts of the project (`iam.serviceAccounts.actAs`, part of *Service Account User*):

```bash
# The topic Google Chat events are published to
gcloud pubsub topics create teampulse-chat-events

# Google Chat may publish to it
gcloud pubsub topics add-iam-policy-binding teampulse-chat-events \
  --member='serviceAccount:chat-api-push@system.gserviceaccount.com' --role='roles/pubsub.publisher'
gcloud pubsub topics add-iam-policy-binding teampulse-chat-events \
  --member='serviceAccount:CHAT_APP_ACCOUNT' --role='roles/pubsub.publisher'

# The identity Pub/Sub signs its requests to TeamPulse with (the first line creates Pub/Sub's own account if it is missing)
gcloud beta services identity create --service=pubsub.googleapis.com
gcloud iam service-accounts create teampulse-pubsub-push --display-name='TeamPulse Pub/Sub push'
gcloud iam service-accounts add-iam-policy-binding \
  teampulse-pubsub-push@PROJECT_ID.iam.gserviceaccount.com \
  --member='serviceAccount:service-PROJECT_NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com' \
  --role='roles/iam.serviceAccountTokenCreator'

# Push every event to TeamPulse, signed; keep undelivered events for 7 days; never expire (the default removes a
# subscription after 31 quiet days)
gcloud pubsub subscriptions create teampulse-chat-events-push --topic=teampulse-chat-events \
  --push-endpoint='APP_URL/api/integrations/google-chat/pubsub' \
  --push-auth-service-account='teampulse-pubsub-push@PROJECT_ID.iam.gserviceaccount.com' \
  --push-auth-token-audience='APP_URL/api/integrations/google-chat/pubsub' \
  --ack-deadline=60 --message-retention-duration=7d --expiration-period=never \
  --min-retry-delay=10s --max-retry-delay=600s
```

If Google answers that the member is *not permitted by the organization policy* (`iam.allowedPolicyMemberDomains`, on by
default for newer organisations), an organisation administrator has to allow the two Google accounts for this project first.

TeamPulse checks every push: the token must be signed by Google, carry the audience above, and come from
`teampulse-pubsub-push@…`. The endpoint is reachable through the public address even when the rest of the app is not.

## 3. Approve the app's permission to read approved spaces (Workspace admin)

The bot reads spaces as the **Chat app** (app authentication). That needs the scope
`https://www.googleapis.com/auth/chat.app.messages.readonly`, which a Workspace administrator approves once.

1. Cloud console → **IAM & Admin → Service accounts** → the Chat app's service account → **Advanced settings** →
   **Create Google Workspace Marketplace-compatible OAuth client**.
2. **Google Workspace Marketplace SDK → App configuration**: visibility **Private**, installation **Individual + admin
   install**, app integration **Chat app**, OAuth scopes: `https://www.googleapis.com/auth/chat.app.messages.readonly`.
   Save, then **Store listing → Publish** (private apps publish inside your organisation without Google review).
3. The super administrator opens the Admin console → **Apps → Google Workspace Marketplace apps → Apps list → Install app**,
   finds the app, chooses **Admin install** for everyone, and grants the permission (Google's guides:
   support.google.com/a/answer/15137461 and support.google.com/a?p=chat-app-auth).

Without this step, TeamPulse says "Google has not given TeamPulse permission to read this space" and tells the administrators
in Chat. After the approval it tries again by itself, within an hour.

## 4. Let TeamPulse find senders (decision D5)

A message names its sender only as `users/123…`. People who messaged the bot directly are known already; for everyone
else TeamPulse asks the Admin SDK Directory API for the email (read-only). Pick **one** way:

- **Domain-wide delegation (recommended):** Admin console → **Security → Access and data control → API controls →
  Domain-wide delegation → Add new**: the service account's **client ID**, scope
  `https://www.googleapis.com/auth/admin.directory.user.readonly`. Then set `KB_DIRECTORY_ADMIN` to the email of an
  administrator TeamPulse acts as for this lookup only.
- **Admin role on the service account:** Admin console → **Account → Admin roles** → a role with *Users: Read* →
  assign it to the service account. Leave `KB_DIRECTORY_ADMIN` empty. Google documents the role for service accounts but
  not for this exact lookup, so use it only if delegation is not allowed.

Step 6 shows which one works in your Workspace. If neither is allowed, set `KB_DIRECTORY_LOOKUP=false`: people are
then recognised once they message the bot directly, and their earlier messages are linked to them automatically.

## 5. Configure TeamPulse

Add to `.env`, then run `docker compose up -d` (a plain `restart` does not read `.env` again):

```
KB_PUBSUB_TOPIC=projects/PROJECT_ID/topics/teampulse-chat-events
KB_PUSH_SERVICE_ACCOUNT=teampulse-pubsub-push@PROJECT_ID.iam.gserviceaccount.com
# Optional: only if the push audience is not APP_URL/api/integrations/google-chat/pubsub
KB_PUSH_AUDIENCE=
KB_RAW_RETENTION_DAYS=60          # decision D2
KB_DIRECTORY_ADMIN=admin@yourcompany.com   # or empty (step 4)
KB_EMBEDDINGS=openai              # decision D4: openai or local
```

Recorded messages are **not** sent to LangSmith, because the 60 days do not apply there. `KB_TRACE_MESSAGES=true` changes
that; use it only for a test space.

Other settings, with their defaults: `KB_INCLUDE_RESOURCE=true` (events carry the message; subscriptions last at most
4 hours and TeamPulse renews them; `false` = events carry only the name and TeamPulse fetches the message, subscriptions
last 7 days), `KB_RENEW_BEFORE_MINUTES=60`, `KB_REQUEST_REMINDER_DAYS=2`, `KB_DIRECTORY_LOOKUP=true`.

The website shows the state under **Settings → Group chat recording** (administrators only), including anything still
missing.

## 6. The step 1 test (go / no-go)

Do this in a **test space** with 2–3 people, one of whom has **never** messaged the TeamPulse bot directly. If your company adds
people to spaces through **Google Groups**, add one person that way too.

1. Create the space and add the TeamPulse app. It says it does not read the space.
2. One person mentions it: `@TeamPulse record this space: setup test`. It replies that it asked the administrators.
3. An administrator gets a card in their DM with TeamPulse and presses **Approve**.
4. Within a minute the bot posts in the space that it now records it, and who approved it.
5. Each person posts two messages in the main line, not as replies; one reply goes in a thread; edit one message; delete another.
6. An administrator sends `recorded spaces` to the bot in a DM, or opens **Settings → Group chat recording**.

**Pass when:** the space shows *Messages arriving*; the message count matches what was posted (minus the deleted one);
the person who never messaged the bot is matched (*Senders recognised* on the website counts them "through the directory");
the edited message has its new text; the member count includes the person added through a Google Group;
`docker compose logs app` shows lines like `Knowledge base event created: stored 1` and never message text.

If it fails, stop here and check the table below before going further with the knowledge base.

| What you see | Cause | Fix |
|---|---|---|
| Card says "Google setup is not finished (missing …)" | `.env` incomplete | Step 5, then restart |
| Administrators told "Google has not given TeamPulse permission to read this space" | Scope not approved, or not yet active | Step 3; wait up to 24 hours |
| The member count misses people added through a Google Group | Google lists the group, not its people | They cannot search the space in a DM, and answers in that space use no task records. Add them one by one |
| *Starting* forever, no 403 | TeamPulse cannot reach Google, or the app is not in the space | Check outbound internet; add the app again |
| Approved, but nothing arrives; Pub/Sub shows undelivered messages | Push endpoint unreachable, or a 401 in the app logs (audience or push account differ) | Check `APP_URL`, `KB_PUSH_AUDIENCE`, `KB_PUSH_SERVICE_ACCOUNT` |
| *Paused by Google* | Chat lost the right to publish to the topic | Re-run both `add-iam-policy-binding` commands of step 2; TeamPulse goes on within 30 minutes and reads what it missed |
| Senders "not matched"; the log says "Directory lookup failed … signing in to Google" | Delegation missing or its scope mistyped | Step 4; TeamPulse looks again after 15 minutes |

## Running it

- **Stop recording a space:** an administrator mentions the bot in the space with `stop recording`, presses **Stop**
  in `recorded spaces`, or uses the website. Removing the app from a space also stops it. Notes already made stay, and the
  members can still search them; after the app is removed nobody can, because TeamPulse cannot check who is a member.
- **Delete one person's recorded messages** (rule 6): website, **Settings → Group chat recording → Delete a person's
  recorded messages**, or `POST /api/knowledge/people/{id}/forget`. It removes the text of their messages and every note that
  rests on one, in all spaces, and the summaries that quoted them are written again. Answers people already received stay in
  their chats.
- **After a gap:** when a subscription ended while TeamPulse or Google was down, TeamPulse makes a new one and reads the new
  messages of the last 7 days it missed. Edits and deletes made during the gap are not seen.
- **Retention:** every minute TeamPulse empties the text of messages older than `KB_RAW_RETENTION_DAYS`. Who sent a
  message, when and where stay, so later summaries can cite them.
- **Subscriptions:** renewed automatically before they expire; expired or suspended ones are recreated or reactivated; when
  messages stop arriving the administrators are told in Chat and in TeamPulse, at most once a day per problem.
- **Permissions:** *Company knowledge (group chats)* in Roles & permissions: `view` (use the knowledge base),
  `create` (ask to record a space), `approve` (approve, reject, stop, see all spaces). Administrators have all three;
  everyone else has `view` and `create`.
