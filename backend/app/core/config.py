import os
import secrets
from urllib.parse import urlparse
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
load_dotenv(ROOT / '.env')
DATA_DIR = ROOT / 'data'
DATA_DIR.mkdir(exist_ok=True)
FRONTEND_DIST = ROOT / 'frontend' / 'dist' / 'client'  # TanStack Start SPA build output

# Public URL people open TeamPulse at; used in links sent through Google Chat.
APP_URL = os.getenv('APP_URL', 'http://127.0.0.1:8787').rstrip('/')
# When APP_URL is a public address (a tunnel or a real host), requests that arrive on
# that host may only reach the paths below, so the app itself is not exposed to the internet
# through a tunnel. Set PUBLIC_HOST_OPEN=true on a real deployment that should serve the app.
PUBLIC_HOST = (urlparse(APP_URL).hostname or '').lower()
PUBLIC_HOST_RESTRICTED = PUBLIC_HOST not in ('', 'localhost', '127.0.0.1') and os.getenv('PUBLIC_HOST_OPEN', 'false').lower() != 'true'
KB_PUSH_PATH = '/api/integrations/google-chat/pubsub'  # Pub/Sub delivers recorded group-space messages here
PUBLIC_PATHS = ('/api/integrations/google-chat/events', KB_PUSH_PATH, '/api/health')


def app_link(path: str = '/') -> str:
    """A link to put in outside messages, or '' when the public address does not serve the app."""
    return '' if PUBLIC_HOST_RESTRICTED else APP_URL + path


# ---- Identity ---------------------------------------------------------------
# Only these email domains may register or be added as employees.
ALLOWED_EMAIL_DOMAINS = tuple(
    d.strip().lower().lstrip('@')
    for d in os.getenv('ALLOWED_EMAIL_DOMAINS', 'flodataanalytics.com').split(',')
    if d.strip()
)
ACCESS_TOKEN_TTL_SECONDS = int(os.getenv('ACCESS_TOKEN_TTL_SECONDS', '900'))
REFRESH_TOKEN_TTL_DAYS = int(os.getenv('REFRESH_TOKEN_TTL_DAYS', '7'))
# New self-registered people join this team (by name) until an admin moves them.
REGISTRATION_TEAM = os.getenv('REGISTRATION_TEAM', '').strip()


def _jwt_secret() -> str:
    """JWT_SECRET from the environment, else a per-installation secret kept in data/.

    Set JWT_SECRET explicitly in production so every instance signs with the same key.
    """
    configured = os.getenv('JWT_SECRET', '')
    if configured:
        if len(configured) < 32:
            raise RuntimeError('JWT_SECRET must be at least 32 characters.')
        return configured
    path = DATA_DIR / '.jwt-secret'
    if not path.exists():
        path.write_text(secrets.token_urlsafe(64), encoding='utf-8')
    return path.read_text(encoding='utf-8').strip()


JWT_SECRET = _jwt_secret()

# ---- Google Chat --------------------------------------------------------------
# Audience Google puts in the bearer token of each Chat event: the Google Cloud
# project number ("Project number" authentication) or the endpoint URL
# ("HTTP endpoint URL" authentication) chosen in the Chat API configuration.
GOOGLE_CHAT_AUDIENCE = os.getenv('GOOGLE_CHAT_AUDIENCE', '').strip()
# The URL entered in the Chat API configuration. Workspace add-on style apps put it in the token as the audience.
GOOGLE_CHAT_ENDPOINT = os.getenv('GOOGLE_CHAT_ENDPOINT', APP_URL + '/api/integrations/google-chat/events').strip()
# Service-account key (JSON) the app uses to send messages on its own.
GOOGLE_CHAT_SERVICE_ACCOUNT_FILE = os.getenv('GOOGLE_CHAT_SERVICE_ACCOUNT_FILE', '').strip()

# ---- Company knowledge base: group chat recording (docs/KNOWLEDGE_BASE_PLAN.md, docs/KNOWLEDGE_BASE_SETUP.md) ----
# Off until KB_PUBSUB_TOPIC and KB_PUSH_SERVICE_ACCOUNT are set (plus the Chat service-account key above).
# Pub/Sub topic the Workspace Events API publishes recorded spaces' messages to: projects/<project>/topics/<topic>.
KB_PUBSUB_TOPIC = os.getenv('KB_PUBSUB_TOPIC', '').strip()
# The service account the Pub/Sub push subscription signs its requests with (its email is checked on every push).
KB_PUSH_SERVICE_ACCOUNT = os.getenv('KB_PUSH_SERVICE_ACCOUNT', '').strip().lower()
# Audience set on the push subscription; defaults to the push endpoint's public URL.
KB_PUSH_AUDIENCE = os.getenv('KB_PUSH_AUDIENCE', '').strip() or APP_URL + KB_PUSH_PATH
# true: each event carries the message (subscriptions last at most 4 hours and are renewed);
# false: events carry only the message name, TeamPulse fetches it (subscriptions last 7 days).
KB_INCLUDE_RESOURCE = os.getenv('KB_INCLUDE_RESOURCE', 'true').strip().lower() == 'true'
# Raw message text is emptied after this many days (decision D2); what was summarized from it stays.
KB_RAW_RETENTION_DAYS = max(1, int(os.getenv('KB_RAW_RETENTION_DAYS', '60')))
# Renew a subscription when it has less than this left.
KB_RENEW_BEFORE_MINUTES = max(5, int(os.getenv('KB_RENEW_BEFORE_MINUTES', '60')))
# Remind administrators of a recording request nobody decided after this many working days.
KB_REQUEST_REMINDER_DAYS = max(1, int(os.getenv('KB_REQUEST_REMINDER_DAYS', '2')))
# Sender lookup (decision D5): the Admin SDK Directory API, read-only. When the service account needs domain-wide
# delegation for it, set the email of an administrator to act as; leave empty if the account holds an admin role itself.
KB_DIRECTORY_ADMIN = os.getenv('KB_DIRECTORY_ADMIN', '').strip()
KB_DIRECTORY_LOOKUP = os.getenv('KB_DIRECTORY_LOOKUP', 'true').strip().lower() == 'true'
# LangSmith: false keeps the words of recorded messages out of traces (the retention period does not reach them there).
# Turn it on only to debug summaries in a test space. Answers and digests are traced like the rest of the chatbot.
KB_TRACE_MESSAGES = os.getenv('KB_TRACE_MESSAGES', 'false').strip().lower() == 'true'
# Embeddings for knowledge search (decision D4, used from step 5): openai or local.
KB_EMBEDDINGS = os.getenv('KB_EMBEDDINGS', 'openai').strip().lower()

# ---- Proactive assistant (docs/PROACTIVE_ASSISTANT_PLAN.md) ----------------------
# Kill switch: when false, nothing is sent to anyone on a schedule.
PROACTIVE_ENABLED = os.getenv('PROACTIVE_ENABLED', 'false').strip().lower() == 'true'
# Dry run: check-ins are composed and stored, but Google Chat messages are not sent.
PROACTIVE_DRY_RUN = os.getenv('PROACTIVE_DRY_RUN', 'true').strip().lower() == 'true'
# Timezone for weekday and check-in hour decisions. Defaults to the app's timezone.
ORG_TIMEZONE = (os.getenv('ORG_TIMEZONE', '').strip() or os.getenv('APP_TIMEZONE', '').strip() or 'Asia/Kolkata')
CHECKIN_HOUR = int(os.getenv('CHECKIN_HOUR', '10'))
CHECKIN_MAX_ITEMS = int(os.getenv('CHECKIN_MAX_ITEMS', '4'))
UNDO_WINDOW_MINUTES = int(os.getenv('UNDO_WINDOW_MINUTES', '120'))
# Pilot allowlist: when set, only these people (comma-separated emails) get daily check-ins.
# Empty means every active person who has check-ins on. Manager update requests are not affected.
PROACTIVE_PILOT_EMAILS = tuple(e.strip().lower() for e in os.getenv('PROACTIVE_PILOT_EMAILS', '').split(',') if e.strip())
