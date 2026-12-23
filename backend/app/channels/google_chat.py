"""Google Chat channel: a Chat app that talks to people in direct messages.

Inbound: Google POSTs interaction events to /api/integrations/google-chat/events
with a Google-signed bearer token; `verify_event` checks it before anything is read.

Outbound: messages are queued in `channel_outbox` inside the business transaction
and sent by the workflow tick with the app's service account (scope chat.bot),
to the DM space recorded when the person added or messaged the app.

Nothing here logs tokens, keys or message bodies.
"""
import json
import logging
import threading
import time
from pathlib import Path
import httpx
import jwt
from sqlalchemy import select
from backend.app.core.config import GOOGLE_CHAT_AUDIENCE, GOOGLE_CHAT_ENDPOINT, GOOGLE_CHAT_SERVICE_ACCOUNT_FILE
from backend.app.models import ChatLink, OutboxMessage, UpdateRequest, now
from backend.app.services.formatting import to_google_chat

log = logging.getLogger('teampulse.google_chat')

CHAT_ISSUER = 'chat@system.gserviceaccount.com'
CHAT_JWKS = 'https://www.googleapis.com/service_accounts/v1/jwk/chat@system.gserviceaccount.com'
GOOGLE_JWKS = 'https://www.googleapis.com/oauth2/v3/certs'
CHAT_API = 'https://chat.googleapis.com/v1'
SCOPE = 'https://www.googleapis.com/auth/chat.bot'
MAX_ATTEMPTS = 5

_jwks = {}
_outbox_lock = threading.Lock()


def inbound_enabled() -> bool:
    return bool(GOOGLE_CHAT_AUDIENCE)


def outbound_enabled() -> bool:
    return bool(GOOGLE_CHAT_SERVICE_ACCOUNT_FILE) and Path(GOOGLE_CHAT_SERVICE_ACCOUNT_FILE).is_file()


def status() -> dict:
    return {'inbound': inbound_enabled(), 'outbound': outbound_enabled()}


# ---- Inbound verification -------------------------------------------------------

def _jwk_client(url: str) -> jwt.PyJWKClient:
    if url not in _jwks:
        _jwks[url] = jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)
    return _jwks[url]


def verify_event(authorization: str) -> dict:
    """Verify the bearer token Google sends with every event. Raises jwt.PyJWTError.

    Two styles exist, told apart by the (not yet trusted) issuer, then fully verified:
      classic Chat app, project-number auth: self-signed by chat@system.gserviceaccount.com,
          audience = the project number;
      Workspace add-on style: a Google ID token for service-<project number>@gcp-sa-gsuiteaddons...,
          audience = the endpoint URL set in the Chat API configuration.
    """
    scheme, _, token = (authorization or '').partition(' ')
    if scheme.lower() != 'bearer' or not token:
        raise jwt.InvalidTokenError('missing bearer token')
    issuer = jwt.decode(token, options={'verify_signature': False}).get('iss')
    if issuer == CHAT_ISSUER:
        if not GOOGLE_CHAT_AUDIENCE.isdigit():
            raise jwt.InvalidTokenError('project-number tokens are not enabled')
        key = _jwk_client(CHAT_JWKS).get_signing_key_from_jwt(token)
        return jwt.decode(token, key.key, algorithms=['RS256'], audience=GOOGLE_CHAT_AUDIENCE, issuer=CHAT_ISSUER)
    audience = GOOGLE_CHAT_ENDPOINT if GOOGLE_CHAT_AUDIENCE.isdigit() else GOOGLE_CHAT_AUDIENCE
    senders = {CHAT_ISSUER}
    if GOOGLE_CHAT_AUDIENCE.isdigit():
        senders.add(f'service-{GOOGLE_CHAT_AUDIENCE}@gcp-sa-gsuiteaddons.iam.gserviceaccount.com')
    key = _jwk_client(GOOGLE_JWKS).get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=['RS256'], audience=audience,
                        issuer=['https://accounts.google.com', 'accounts.google.com'])
    if claims.get('email') not in senders or not claims.get('email_verified'):
        raise jwt.InvalidTokenError('token was not issued to this Chat app')
    return claims


# ---- Outbound ---------------------------------------------------------------------

class _AppToken:
    """OAuth access token for the app's service account, cached until shortly before expiry.
    `scope` is one or more space-separated scopes; `subject` makes it a domain-wide delegation token for that user."""

    def __init__(self, scope: str = SCOPE, subject: str = ''):
        self.scope, self.subject = scope, subject
        self.lock = threading.Lock()
        self.value, self.expires = '', 0.0

    def get(self) -> str:
        with self.lock:
            if self.value and time.time() < self.expires - 60:
                return self.value
            key = json.loads(Path(GOOGLE_CHAT_SERVICE_ACCOUNT_FILE).read_text(encoding='utf-8'))
            issued = int(time.time())
            token_uri = key.get('token_uri', 'https://oauth2.googleapis.com/token')
            claims = {'iss': key['client_email'], 'scope': self.scope, 'aud': token_uri, 'iat': issued, 'exp': issued + 3600}
            if self.subject:
                claims['sub'] = self.subject
            assertion = jwt.encode(claims, key['private_key'], algorithm='RS256', headers={'kid': key.get('private_key_id', '')})
            response = httpx.post(token_uri, data={'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion}, timeout=15)
            response.raise_for_status()
            data = response.json()
            self.value, self.expires = data['access_token'], time.time() + int(data.get('expires_in', 3600))
            return self.value


_token = _AppToken()
_tokens: dict[tuple[str, str], _AppToken] = {}
_tokens_lock = threading.Lock()


def token_for(scope: str, subject: str = '') -> str:
    """An access token for other scopes of the same service account (the knowledge base's chat.app.* and Directory scopes)."""
    with _tokens_lock:
        holder = _tokens.setdefault((scope, subject), _AppToken(scope, subject))
    return holder.get()


CARD_PREFIX = 'card:'


def send_message(space: str, text: str) -> dict:
    """Post a message to a space the app is a member of. Returns the created message ({'name', 'thread': {'name'}}).
    Text starting with CARD_PREFIX holds a full JSON message (cardsV2); anything else is markdown text."""
    body = json.loads(text[len(CARD_PREFIX):]) if text.startswith(CARD_PREFIX) else {'text': to_google_chat(text)}
    # Without this option Chat ignores the thread and starts a new one.
    in_thread = {'messageReplyOption': 'REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD'} if body.get('thread') else None
    response = httpx.post(f'{CHAT_API}/{space}/messages', json=body, params=in_thread,
                          headers={'Authorization': 'Bearer ' + _token.get()}, timeout=15)
    response.raise_for_status()
    return response.json()


def queue_message(db, employee_id: int, text: str, update_request_id: int | None = None,
                  check_in_id: int | None = None, dry_run: bool = False) -> bool:
    """Queue a DM to a linked employee. False when they have not connected Google Chat.

    dry_run stores the message as 'Skipped': it is recorded for review but never sent.
    """
    if not outbound_enabled() or not db.get(ChatLink, employee_id):
        return False
    db.add(OutboxMessage(channel='google_chat', employee_id=employee_id, update_request_id=update_request_id,
                         check_in_id=check_in_id, text=text, status='Skipped' if dry_run else 'Pending'))
    db.flush()
    return True


def queue_card(db, employee_id: int, message: dict) -> bool:
    """Queue a card message (a dict with cardsV2 and fallbackText) to a linked employee."""
    return queue_message(db, employee_id, CARD_PREFIX + json.dumps(message))


def queue_space_message(db, space: str, text: str | dict, employee_id: int, thread: str = '') -> bool:
    """Queue a message for a group space the app is a member of (markdown text, or a card dict), as a reply in `thread`
    (spaces/{id}/threads/{id}) when given. `employee_id` is who caused it (for the record); it does not need a Chat link."""
    if not outbound_enabled() or not space:
        return False
    if thread:
        text = (text if isinstance(text, dict) else {'text': to_google_chat(text)}) | {'thread': {'name': thread}}
    body = CARD_PREFIX + json.dumps(text) if isinstance(text, dict) else text
    db.add(OutboxMessage(channel='google_chat', employee_id=employee_id, space=space, text=body, status='Pending'))
    db.flush()
    return True


def media_request(resource_name: str) -> tuple[str, dict]:
    """URL and headers to download an attachment the app received (Chat API media endpoint, chat.bot scope).
    Blocking (the token may be fetched); call it from a worker thread."""
    return f'{CHAT_API}/media/{resource_name}?alt=media', {'Authorization': 'Bearer ' + _token.get()}


def process_outbox(db, sender=send_message) -> int:
    """Send pending Google Chat messages. Called from the workflow tick and right after each Chat event;
    returns the number sent. The lock keeps the two callers from sending the same message twice."""
    if not outbound_enabled():
        return 0
    with _outbox_lock:
        return _process_outbox(db, sender)


def _process_outbox(db, sender) -> int:
    sent = 0
    pending = db.scalars(select(OutboxMessage).where(OutboxMessage.channel == 'google_chat', OutboxMessage.status == 'Pending').order_by(OutboxMessage.id).limit(50))
    for message in list(pending):
        to_space = getattr(message, 'space', '') or ''
        link = db.get(ChatLink, message.employee_id) if not to_space else None
        request = db.get(UpdateRequest, message.update_request_id) if message.update_request_id else None
        message.attempts += 1
        try:
            if not link and not to_space:
                raise RuntimeError('The recipient disconnected Google Chat.')
            created = send_message(to_space or link.space, message.text)
            message.status, message.sent_at, message.last_error = 'Sent', now(), ''
            if isinstance(created, dict):  # remembered, so a reply quoting this message (or in its thread) finds it
                message.chat_message_name = str(created.get('name') or '')[:200]
                message.chat_thread_name = str((created.get('thread') or {}).get('name') or '')[:200]
            sent += 1
            if request:
                request.delivery_detail = 'Delivered to the TeamPulse update inbox and sent in Google Chat.'
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as exc:
            # Keep the error short and free of response bodies (they can echo message text).
            detail = f'HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__ if not isinstance(exc, RuntimeError) else str(exc)
            message.last_error = detail[:200]
            if message.attempts >= MAX_ATTEMPTS or (not link and not to_space):
                message.status = 'Failed'
                if request:
                    request.delivery_detail = 'Delivered to the TeamPulse update inbox. The Google Chat message could not be sent.'
            log.warning('Google Chat delivery %s failed (attempt %s): %s', message.id, message.attempts, message.last_error)
        db.commit()
    return sent


# ---- Linking -------------------------------------------------------------------------

def is_direct_message(space: dict) -> bool:
    return space.get('type') == 'DM' or space.get('spaceType') == 'DIRECT_MESSAGE' or bool(space.get('singleUserBotDm'))


def link_employee(db, employee, google_user: str, space: str):
    existing = db.scalar(select(ChatLink).where(ChatLink.google_user == google_user))
    if existing and existing.employee_id != employee.id:
        db.delete(existing)
        db.flush()
    link = db.get(ChatLink, employee.id)
    if link:
        link.google_user, link.space = google_user, space
    else:
        db.add(ChatLink(employee_id=employee.id, google_user=google_user, space=space))
    db.flush()


def unlink(db, google_user: str):
    link = db.scalar(select(ChatLink).where(ChatLink.google_user == google_user))
    if link:
        db.delete(link)
        db.flush()
