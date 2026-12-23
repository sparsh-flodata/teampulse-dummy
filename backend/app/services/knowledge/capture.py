"""What Pub/Sub delivers for recorded spaces (docs/KNOWLEDGE_BASE_PLAN.md, step 2).

    handle_push()   one CloudEvent: messages created / updated / deleted (also in batches), or a subscription
                    lifecycle event (expiring soon, expired, suspended)
    resolve_sender  users/{id} -> employee: Chat link, the event's email, then the Directory API (decision D5); cached
    purge_expired   empties raw text older than KB_RAW_RETENTION_DAYS (decision D2)

Rules: only spaces with recording `on`; only messages sent after recording started; never the app's own messages;
a message is stored once (by Google's name) and an older delivery never overwrites a newer one; a delete is final, also
when it arrives before the message itself. An edit or a delete takes back at once what was learned from the old words
(withdraw.py), also for a stored message of a space whose recording has stopped. Message text is never logged.
"""
import json
import logging
from datetime import timedelta
from sqlalchemy import select, update
from backend.app.channels import workspace_events as events
from backend.app.core import config
from backend.app.core.security import find_employee_by_email
from backend.app.models import ChatLink, ChatMessage, ChatSpace, ChatSpaceMember, ChatUser, KbEvent, now
from backend.app.services.knowledge.withdraw import citing, withdraw

log = logging.getLogger('teampulse.knowledge')

TEXT_LIMIT = 20000
RECHECK_UNKNOWN = timedelta(days=1)  # how long "nobody in TeamPulse" is trusted before looking again
RECHECK_FAILED = timedelta(minutes=15)  # Google refused or did not answer: that says nothing about the person


class Retry(Exception):
    """The event cannot be stored right now (Google did not answer); Pub/Sub should deliver it again."""


def handle_push(db, event: events.PushEvent) -> str:
    """Store what one event says. Returns a short outcome (for logs and tests). Raises Retry to be delivered again."""
    if event.type.startswith(events.LIFECYCLE):
        from backend.app.services.knowledge import recording
        return recording.lifecycle(db, event)
    kind = events.BATCHES.get(event.type, event.type)
    if kind not in events.MESSAGE_EVENTS:
        return 'ignored'
    space = db.scalar(select(ChatSpace).where(ChatSpace.google_space == event.space)) if event.space else None
    if not space:
        return 'not recorded'
    if space.recording != 'on':
        taken_back = _take_back(db, space, events.messages_in(event)) if kind != events.CREATED else 0
        db.commit()
        return f'taken back {taken_back}' if taken_back else 'not recorded'
    stored = 0
    for message in events.messages_in(event):
        if kind == events.DELETED:
            stored += _delete(db, space, message, event)
        else:
            stored += _upsert(db, space, message, event, kind)
    db.commit()
    return f'stored {stored}'


def catch_up_gap(db, space) -> int:
    """Delivery was interrupted (the subscription expired or was suspended): read what was said meanwhile from the Chat
    API. Edits and deletes of older messages in the gap are not seen."""
    since = max(x for x in (space.recording_since, space.last_message_at, now() - timedelta(days=7)) if x)
    stored = 0
    try:
        for message in events.list_messages(space.google_space, since):
            stored += _upsert(db, space, message, events.PushEvent(type=events.CREATED), events.CREATED)
    except events.GoogleError as exc:
        log.warning('Missed messages of space %s could not be read: %s', space.id, exc)
    if stored:
        log.info('Read %s message(s) of space %s that were not delivered.', stored, space.id)
    return stored


def _own_message(space, message) -> bool:
    return (message.get('name') or '').startswith(space.google_space + '/messages/')


def _full(message: dict) -> dict | None:
    """The message with its text: as delivered, or fetched when events carry only the name."""
    if 'text' in message or 'sender' in message or 'createTime' in message:
        return message
    try:
        return events.get_message(message['name'])
    except events.GoogleError as exc:
        log.warning('A recorded message could not be read (%s); Pub/Sub will deliver it again.', exc)
        raise Retry() from exc


def _to_an_app(message: dict) -> bool:
    """It mentions a Chat app: a question or a command for a bot, not something people told each other."""
    return any((a or {}).get('type') == 'USER_MENTION' and (((a.get('userMention') or {}).get('user')) or {}).get('type') == 'BOT'
               for a in message.get('annotations') or [])


def _mentions(message: dict) -> list[str]:
    out = []
    for a in message.get('annotations') or []:
        user = ((a or {}).get('userMention') or {}).get('user') or {}
        if (a or {}).get('type') == 'USER_MENTION' and user.get('type', 'HUMAN') == 'HUMAN' and user.get('name'):
            out.append(user['name'])
    return sorted(set(out))


def _upsert(db, space, message: dict, event, kind) -> int:
    if not _own_message(space, message):
        return 0
    message = _full(message)
    if not message or not _own_message(space, message):
        return 0
    sender = message.get('sender') or {}
    if sender.get('type') == 'BOT':  # TeamPulse's own replies and other apps: not what people said
        return 0
    sent_at = events.parse_time(message.get('createTime')) or event.time or now()
    changed_at = events.parse_time(message.get('lastUpdateTime')) or (event.time if kind == events.UPDATED else None) or sent_at
    row = db.scalar(select(ChatMessage).where(ChatMessage.google_message == message['name']).with_for_update())  # an edit and a delete may arrive together
    if not row and space.recording_since and sent_at < space.recording_since:
        return 0  # sent before the space was approved for recording (a message kept from an earlier approval is updated)
    if row and (row.deleted_at or changed_at <= row.source_updated_at):
        return 0  # deleted, or an older or repeated delivery
    known = row is not None
    google_user = sender.get('name') or ''
    employee_id = resolve_sender(db, google_user, sender) if google_user else None
    if not row:
        row = ChatMessage(space_id=space.id, google_message=message['name'], sent_at=sent_at)
        db.add(row)
    elif kind == events.UPDATED or message.get('lastUpdateTime'):
        row.edited_at = changed_at
    row.thread_key = ((message.get('thread') or {}).get('name') or '')[:200]
    row.sender_google_user, row.sender_employee_id = google_user[:120], employee_id
    row.source_updated_at = changed_at
    if not row.purged_at:  # an edit after the retention period does not bring the text back
        row.text = (message.get('text') or '')[:TEXT_LIMIT]
        row.mentions = json.dumps(_mentions(message))
    if known:
        withdraw(db, [row])
    row.summarized = _to_an_app(message)  # otherwise step 3 reads it (again)
    if not space.last_message_at or sent_at > space.last_message_at:
        space.last_message_at = sent_at
    if google_user:
        _seen_member(db, space, google_user, employee_id, sent_at)
    db.flush()
    return 1


def _delete(db, space, message: dict, event) -> int:
    name = message.get('name') or ''
    if not _own_message(space, message):
        return 0
    row = db.scalar(select(ChatMessage).where(ChatMessage.google_message == name).with_for_update())
    if row and row.deleted_at:
        return 0
    when = events.parse_time(message.get('deleteTime')) or event.time or now()
    if not row:  # Pub/Sub does not keep the order: remember the delete, so the message is not stored when it arrives
        db.add(ChatMessage(space_id=space.id, google_message=name[:200], sent_at=when, source_updated_at=when, deleted_at=when,
                           summarized=True))
        return 1
    _empty(row)
    row.deleted_at = when
    withdraw(db, [row])
    return 1


def _empty(row) -> None:
    row.text, row.mentions, row.summarized = '', '[]', True  # nothing left to read


def _take_back(db, space, messages: list[dict]) -> int:
    """Someone edited or deleted a message kept from a space that is no longer recorded: the old words go, the new ones
    are not read."""
    names = [m.get('name') for m in messages if _own_message(space, m)]
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.google_message.in_(names), ChatMessage.deleted_at.is_(None)))) if names else []
    for row in rows:
        _empty(row)
        row.deleted_at = now()
    withdraw(db, rows)
    return len(rows)


def _seen_member(db, space, google_user: str, employee_id, seen_at=None) -> None:
    member = db.scalar(select(ChatSpaceMember).where(ChatSpaceMember.space_id == space.id, ChatSpaceMember.google_user == google_user))
    if not member:
        db.add(ChatSpaceMember(space_id=space.id, google_user=google_user, employee_id=employee_id))
    else:
        if member.left_at and (seen_at is None or seen_at > member.left_at):  # not a late delivery from before they left
            member.left_at = None
        member.employee_id = member.employee_id or employee_id


# ---- Who sent it (decision D5) -------------------------------------------------------------------------------

def resolve_sender(db, google_user: str, sender: dict | None = None) -> int | None:
    """The employee behind users/{id}: their Chat link, the email Google put in the event, or the Directory API.
    The answer is cached in chat_users; "nobody" is looked up again after a day."""
    sender = sender or {}
    cached = db.get(ChatUser, google_user)
    if cached and cached.employee_id:
        return cached.employee_id
    link = db.scalar(select(ChatLink).where(ChatLink.google_user == google_user))
    if link:
        return _remember(db, cached, google_user, link.employee_id, '', sender, 'chat_link')
    if cached and now() - cached.checked_at < (RECHECK_FAILED if cached.source == 'failed' else RECHECK_UNKNOWN):
        return None
    email = (sender.get('email') or '').strip().lower()
    source = 'event'
    if not email:
        try:
            email, source = events.directory_email(google_user) or '', 'directory'
        except events.GoogleError:
            return _remember(db, cached, google_user, None, '', sender, 'failed')
    person = find_employee_by_email(db, email) if email else None
    return _remember(db, cached, google_user, person.id if person else None, email, sender, source if person else 'unknown')


def _remember(db, cached, google_user, employee_id, email, sender, source) -> int | None:
    if not cached:
        cached = ChatUser(google_user=google_user)
        db.add(cached)
    cached.employee_id, cached.source, cached.checked_at = employee_id, source, now()
    cached.email = email or cached.email
    cached.display_name = (sender.get('displayName') or cached.display_name or '')[:200]
    if employee_id:  # earlier messages and memberships from before we knew who it was
        db.execute(update(ChatMessage).where(ChatMessage.sender_google_user == google_user, ChatMessage.sender_employee_id.is_(None))
                   .values(sender_employee_id=employee_id))
        db.execute(update(ChatSpaceMember).where(ChatSpaceMember.google_user == google_user, ChatSpaceMember.employee_id.is_(None))
                   .values(employee_id=employee_id))
    db.flush()
    return employee_id


# ---- Retention (decision D2) ------------------------------------------------------------------------------

def purge_expired(db, days: int | None = None, batch: int = 2000) -> int:
    """Empty the text of messages older than the retention period. The rows stay (who, when, which space)."""
    cutoff = now() - timedelta(days=days or config.KB_RAW_RETENTION_DAYS)
    ids = list(db.scalars(select(ChatMessage.id).where(ChatMessage.purged_at.is_(None), ChatMessage.sent_at < cutoff).limit(batch)))
    if ids:
        db.execute(update(ChatMessage).where(ChatMessage.id.in_(ids)).values(text='', mentions='[]', purged_at=now()))
        db.commit()
        log.info('Knowledge base retention: emptied %s message(s) older than %s days.', len(ids), days or config.KB_RAW_RETENTION_DAYS)
    return len(ids)


def _about_person(db, employee_id: int) -> tuple[list[ChatMessage], list[KbEvent]]:
    """Everything one person said in recorded spaces, whatever is left of it, and the notes made from it."""
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.sender_employee_id == employee_id)))
    said = list(db.scalars(select(KbEvent).where(KbEvent.source == 'chat', KbEvent.actor_employee_id == employee_id)))
    notes = {e.id: e for e in said + citing(db, {m.id for m in rows}, {m.space_id for m in rows})}
    return rows, list(notes.values())


def person_counts(db, employee_id: int) -> dict:
    """What forgetting this person would remove: messages that still have text, and notes made from their messages."""
    rows, notes = _about_person(db, employee_id)
    return {'kept': sum(1 for m in rows if m.text), 'notes': len(notes)}


def forget_person(db, employee_id: int) -> dict:
    """Remove what one person said (rule 6, a delete request): the text of every recorded message and every note that rests
    on one, also when retention emptied the text long ago and also in spaces that are no longer recorded."""
    rows, notes = _about_person(db, employee_id)
    emptied = 0
    for row in rows:
        emptied += bool(row.text)
        _empty(row)
        row.purged_at = row.purged_at or now()  # a later edit does not bring the text back
    return {'emptied': emptied, 'notes': withdraw(db, rows, notes)}
