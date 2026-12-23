"""Google side of group chat recording (docs/KNOWLEDGE_BASE_PLAN.md, steps 1–2).

    Workspace Events API   one subscription per approved space: every new, edited and deleted message is published
                           to the Pub/Sub topic KB_PUBSUB_TOPIC (app authentication, scope chat.app.messages.readonly,
                           approved once by a Workspace administrator). Listing, reading and deleting subscriptions
                           and polling operations take the app's ordinary scope chat.bot instead.
    Pub/Sub push           the topic's push subscription POSTs each event to KB_PUSH_PATH with a Google-signed
                           OIDC token for KB_PUSH_SERVICE_ACCOUNT; verify_push() checks it before anything is read.
    Chat API               the space's members (chat.bot) and, when events carry only names, the message itself.
    Directory API          the email of a sender TeamPulse cannot place otherwise (decision D5).

Everything here is blocking (httpx); call it from worker threads or the workflow tick. Nothing logs message text,
tokens or response bodies.
"""
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import httpx
import jwt
from backend.app.channels import google_chat
from backend.app.core import config

log = logging.getLogger('teampulse.knowledge')

EVENTS_API = 'https://workspaceevents.googleapis.com/v1'
DIRECTORY_API = 'https://admin.googleapis.com/admin/directory/v1'
SCOPE_MESSAGES = 'https://www.googleapis.com/auth/chat.app.messages.readonly'
SCOPE_DIRECTORY = 'https://www.googleapis.com/auth/admin.directory.user.readonly'
PUSH_ISSUERS = ('https://accounts.google.com', 'accounts.google.com')

CREATED, UPDATED, DELETED = ('google.workspace.chat.message.v1.' + k for k in ('created', 'updated', 'deleted'))
MESSAGE_EVENTS = (CREATED, UPDATED, DELETED)
# Google may group several changes into one event; the same three kinds, with a list.
BATCHES = {'google.workspace.chat.message.v1.batchCreated': CREATED, 'google.workspace.chat.message.v1.batchUpdated': UPDATED,
           'google.workspace.chat.message.v1.batchDeleted': DELETED}
LIFECYCLE = 'google.workspace.events.subscription.v1.'  # + expirationReminder, expired, suspended


class GoogleError(Exception):
    """A Google API call failed. `status` is the HTTP status (0 when there was no answer)."""
    def __init__(self, what: str, status: int = 0):
        super().__init__(f'{what}: HTTP {status}' if status else what)
        self.status = status


def enabled() -> bool:
    """Recording can work: a topic, a push identity to check, and the Chat app's key on disk."""
    key = config.GOOGLE_CHAT_SERVICE_ACCOUNT_FILE
    return bool(config.KB_PUBSUB_TOPIC and config.KB_PUSH_SERVICE_ACCOUNT and key and Path(key).is_file())


def missing_setup() -> list[str]:
    """What an administrator still has to set, in words (for cards and the website)."""
    out = []
    if not config.KB_PUBSUB_TOPIC:
        out.append('KB_PUBSUB_TOPIC')
    if not config.KB_PUSH_SERVICE_ACCOUNT:
        out.append('KB_PUSH_SERVICE_ACCOUNT')
    key = config.GOOGLE_CHAT_SERVICE_ACCOUNT_FILE
    if not key or not Path(key).is_file():
        out.append('GOOGLE_CHAT_SERVICE_ACCOUNT_FILE')
    return out


def parse_time(value) -> datetime | None:
    """An RFC 3339 time from Google as a naive UTC datetime (how TeamPulse stores times)."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        # Google may send more than 6 fractional digits ("2026-12-23T10:00:00.123456789Z").
        head, dot, rest = value.rstrip('Z').partition('.')
        try:
            parsed = datetime.fromisoformat(head + (('.' + ''.join(c for c in rest if c.isdigit())[:6]) if dot else '') + '+00:00')
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


# ---- Pub/Sub push -----------------------------------------------------------------------------------------

def verify_push(authorization: str) -> dict:
    """Check the OIDC token Pub/Sub sends with every push. Raises jwt.PyJWTError."""
    scheme, _, token = (authorization or '').partition(' ')
    if scheme.lower() != 'bearer' or not token:
        raise jwt.InvalidTokenError('missing bearer token')
    key = google_chat._jwk_client(google_chat.GOOGLE_JWKS).get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=['RS256'], audience=config.KB_PUSH_AUDIENCE, issuer=list(PUSH_ISSUERS))
    if (claims.get('email') or '').lower() != config.KB_PUSH_SERVICE_ACCOUNT or not claims.get('email_verified'):
        raise jwt.InvalidTokenError('token was not issued to the knowledge base push subscription')
    return claims


@dataclass
class PushEvent:
    type: str
    subject: str = ''   # //chat.googleapis.com/spaces/{id}
    source: str = ''    # //workspaceevents.googleapis.com/subscriptions/{id}
    id: str = ''
    time: datetime | None = None
    data: dict = field(default_factory=dict)

    @property
    def space(self) -> str:
        """spaces/{id} the event is about, from the subject (or the message name inside)."""
        if '/spaces/' in self.subject:
            return 'spaces/' + self.subject.split('/spaces/', 1)[1].split('/')[0]
        for message in messages_in(self):
            name = message.get('name') or ''
            if name.startswith('spaces/'):
                return '/'.join(name.split('/')[:2])
        return ''

    @property
    def subscription(self) -> str:
        """subscriptions/{id} that delivered it (lifecycle events say which subscription they are about)."""
        named = ((self.data or {}).get('subscription') or {}).get('name') or ''
        if named:
            return named
        return 'subscriptions/' + self.source.split('/subscriptions/', 1)[1] if '/subscriptions/' in self.source else ''


def decode_push(envelope: dict) -> PushEvent:
    """The CloudEvent inside a Pub/Sub push request. Raises ValueError when it is not one."""
    message = (envelope or {}).get('message')
    if not isinstance(message, dict):
        raise ValueError('not a Pub/Sub push')
    attributes = message.get('attributes') or {}
    raw = message.get('data') or ''
    try:
        data = json.loads(base64.b64decode(raw).decode('utf-8')) if raw else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError('undecodable event data') from exc
    kind = attributes.get('ce-type') or ''
    if not kind:
        raise ValueError('not a CloudEvent')
    return PushEvent(type=kind, subject=attributes.get('ce-subject') or '', source=attributes.get('ce-source') or '',
                     id=attributes.get('ce-id') or message.get('messageId') or '', time=parse_time(attributes.get('ce-time')),
                     data=data if isinstance(data, dict) else {})


def messages_in(event: PushEvent) -> list[dict]:
    """The Chat messages an event carries: one ({"message": {...}}) or several for batch events."""
    data = event.data or {}
    if isinstance(data.get('message'), dict):
        return [data['message']]
    out = []
    for item in data.get('messages') or []:
        if isinstance(item, dict):
            out.append(item['message'] if isinstance(item.get('message'), dict) else item)
    return out


# ---- REST helpers ---------------------------------------------------------------------------------------------

def _call(method: str, url: str, scope: str, what: str, subject: str = '', **kwargs) -> dict:
    try:
        response = httpx.request(method, url, headers={'Authorization': 'Bearer ' + google_chat.token_for(scope, subject)},
                                 timeout=20, **kwargs)
    except httpx.HTTPStatusError as exc:  # the token itself was refused: the scope or the delegation is not approved
        raise GoogleError(f'{what}: signing in to Google', exc.response.status_code) from exc
    except httpx.HTTPError as exc:
        raise GoogleError(f'{what} failed ({type(exc).__name__})') from exc
    if response.status_code >= 400:
        raise GoogleError(what, response.status_code)
    return response.json() if response.content else {}


# google.rpc.Code of a failed operation -> the HTTP status the same error has on a direct call
_RPC_STATUS = {5: 404, 6: 409, 7: 403, 16: 401}


def _finished(operation: dict, what: str) -> dict:
    """The result of a long-running operation. Subscriptions calls usually return it done; otherwise poll briefly."""
    for attempt in range(6):
        if operation.get('done'):
            if operation.get('error'):
                code = (operation['error'] or {}).get('code') or 0
                raise GoogleError(f'{what} ({(operation["error"] or {}).get("status") or "error"})', _RPC_STATUS.get(code, 0))
            return operation.get('response') or {}
        if not operation.get('name'):
            return operation  # not an operation: the resource itself
        time.sleep(min(2 ** attempt * 0.5, 4))
        operation = _call('GET', f'{EVENTS_API}/{operation["name"]}', google_chat.SCOPE, what)
    raise GoogleError(f'{what} did not finish in time')


def _subscription(resource: dict) -> dict:
    return {'name': resource.get('name') or '', 'state': (resource.get('state') or '').upper(),
            'expires_at': parse_time(resource.get('expireTime')), 'reason': resource.get('suspensionReason') or '',
            'ours': _configured_like_ours(resource)}


def _configured_like_ours(resource: dict) -> bool:
    """Whether it publishes to our topic with our payload option. Google cannot change either afterwards."""
    topic = (resource.get('notificationEndpoint') or {}).get('pubsubTopic')
    include = bool((resource.get('payloadOptions') or {}).get('includeResource'))
    return topic in (None, config.KB_PUBSUB_TOPIC) and ('payloadOptions' not in resource or include == config.KB_INCLUDE_RESOURCE)


# ---- Workspace Events API subscriptions ------------------------------------------------------------------

def create_subscription(space: str) -> dict:
    """Subscribe to a space's messages. Returns {'name', 'state', 'expires_at', 'reason'}.
    When one already exists (an earlier attempt that timed out, or a restore), that one is returned; one made with other
    settings (another topic, or KB_INCLUDE_RESOURCE changed) is replaced."""
    body = {'targetResource': '//chat.googleapis.com/' + space, 'eventTypes': list(MESSAGE_EVENTS),
            'notificationEndpoint': {'pubsubTopic': config.KB_PUBSUB_TOPIC},
            'payloadOptions': {'includeResource': config.KB_INCLUDE_RESOURCE}}
    create = lambda: _subscription(_finished(_call('POST', f'{EVENTS_API}/subscriptions', SCOPE_MESSAGES, 'Creating the subscription',
                                                   json=body), 'Creating the subscription'))
    try:
        return create()
    except GoogleError as exc:
        if exc.status != 409:
            raise
    found = find_subscription(space)
    if not found:
        raise GoogleError('A subscription exists for this space but could not be found', 409)
    if found['ours']:
        return found
    delete_subscription(found['name'])
    return create()


def find_subscription(space: str) -> dict | None:
    query = f'event_types:"{CREATED}" AND target_resource="//chat.googleapis.com/{space}"'
    result = _call('GET', f'{EVENTS_API}/subscriptions', google_chat.SCOPE, 'Listing subscriptions', params={'filter': query})
    for item in result.get('subscriptions') or []:
        if (item.get('state') or '').upper() != 'DELETED':
            return _subscription(item)
    return None


def get_subscription(name: str) -> dict:
    """Its state now. Google's note about a suspension may never arrive when delivery itself is the problem."""
    return _subscription(_call('GET', f'{EVENTS_API}/{name}', google_chat.SCOPE, 'Reading the subscription'))


def renew_subscription(name: str) -> dict:
    """Extend to the longest lifetime Google allows (ttl 0)."""
    operation = _call('PATCH', f'{EVENTS_API}/{name}', SCOPE_MESSAGES, 'Renewing the subscription',
                      params={'updateMask': 'ttl'}, json={'ttl': '0s'})
    return _subscription(_finished(operation, 'Renewing the subscription'))


def reactivate_subscription(name: str) -> dict:
    operation = _call('POST', f'{EVENTS_API}/{name}:reactivate', SCOPE_MESSAGES, 'Reactivating the subscription', json={})
    return _subscription(_finished(operation, 'Reactivating the subscription'))


def delete_subscription(name: str) -> None:
    try:
        _finished(_call('DELETE', f'{EVENTS_API}/{name}', google_chat.SCOPE, 'Deleting the subscription'), 'Deleting the subscription')
    except GoogleError as exc:
        if exc.status != 404:  # already gone
            raise


# ---- Chat API ---------------------------------------------------------------------------------------------

def get_message(name: str) -> dict | None:
    """A message by name (used when events carry only the name). None when it no longer exists."""
    try:
        return _call('GET', f'{google_chat.CHAT_API}/{name}', SCOPE_MESSAGES, 'Reading a message')
    except GoogleError as exc:
        if exc.status == 404:
            return None
        raise


def list_messages(space: str, since: datetime, limit: int = 2000):
    """Messages sent after `since` (naive UTC), oldest first: what a space said while nothing was delivered."""
    token, seen = '', 0
    while seen < limit:
        params = {'pageSize': 200, 'filter': f'createTime > "{since.isoformat(timespec="seconds")}Z"',
                  **({'pageToken': token} if token else {})}
        page = _call('GET', f'{google_chat.CHAT_API}/{space}/messages', SCOPE_MESSAGES, 'Reading missed messages', params=params)
        for message in page.get('messages') or []:
            seen += 1
            yield message
        token = page.get('nextPageToken') or ''
        if not token:
            return


def list_members(space: str) -> list[dict]:
    """Who is in a space: [{'google_user': 'users/…', 'display_name': '…'}]. The app itself is not listed. A Google Group that
    was added as a whole comes as 'groups/…': its people are not named, so they count as readers nobody knows.
    An empty list is an error: Google sends one when the space's owner hides the member list."""
    people, token, groups = [], '', True
    for _ in range(50):  # 50 pages of 1000 is far beyond any space
        params = {'pageSize': 1000, **({'showGroups': 'true'} if groups else {}), **({'pageToken': token} if token else {})}
        try:
            page = _call('GET', f'{google_chat.CHAT_API}/{space}/members', google_chat.SCOPE, 'Listing members', params=params)
        except GoogleError as exc:
            if exc.status != 400 or not groups:
                raise
            people, token, groups = [], '', False  # Google's pages disagree on whether an app may ask for groups
            continue
        for membership in page.get('memberships') or []:
            group = (membership.get('groupMember') or {}).get('name') or ''
            if group:
                people.append({'google_user': group, 'display_name': 'Google Group'})
                continue
            member = membership.get('member') or {}
            if member.get('type', 'HUMAN') == 'HUMAN' and (member.get('name') or '').startswith('users/') \
                    and (membership.get('state') or 'JOINED') == 'JOINED':
                people.append({'google_user': member['name'], 'display_name': member.get('displayName') or ''})
        token = page.get('nextPageToken') or ''
        if not token:
            break
    if not people:
        raise GoogleError('Listing members: the list is empty, so it is hidden from the app')
    return people


# ---- Directory API (decision D5) ------------------------------------------------------------------------------

def directory_email(google_user: str) -> str | None:
    """The primary email of users/{id}, or None when the lookup is off or finds nobody. Raises GoogleError when Google
    refused or did not answer, which says nothing about the person. Chat's users/{id} and the Directory's user id are the
    same number."""
    user_id = google_user.removeprefix('users/')
    if not config.KB_DIRECTORY_LOOKUP or not user_id.isdigit():
        return None
    try:
        found = _call('GET', f'{DIRECTORY_API}/users/{user_id}', SCOPE_DIRECTORY, 'Directory lookup',
                      subject=config.KB_DIRECTORY_ADMIN, params={'fields': 'primaryEmail'})
    except GoogleError as exc:
        if exc.status == 404:
            return None
        log.warning('Directory lookup failed (%s): check the delegation and KB_DIRECTORY_ADMIN (docs/KNOWLEDGE_BASE_SETUP.md, step 4).', exc)
        raise
    email = (found.get('primaryEmail') or '').strip().lower()
    return email or None
