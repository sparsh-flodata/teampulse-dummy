"""Recording a group space (docs/KNOWLEDGE_BASE_PLAN.md, decision D3 and rules 1–2).

    request()   someone in the space asks (permission knowledge.create); every administrator who may decide
                (knowledge.approve) gets a card in their DM and an in-app notice
    decide()    approve: recording is `on` from now; reject: nothing is ever read
    stop()      an administrator ends recording; what was recorded stays until the retention period ends
    sync_subscriptions()  makes Google match the decisions: creates, renews, reactivates or deletes the Workspace
                Events API subscription, and posts the notice in the space once messages really flow

States: off -> requested -> on | rejected; requested | on -> stopped; rejected | stopped -> requested.
Direct messages never get here (the Chat endpoint only passes group spaces).
"""
import logging
import threading
import time
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.channels import google_chat, workspace_events as events
from backend.app.core import config, permissions as perms
from sqlalchemy.exc import IntegrityError
from backend.app.models import ChatSpace, ChatSpaceMember, Employee, Notification, OutboxMessage, now
from backend.app.services.work import audit, business_day, notify, today

log = logging.getLogger('teampulse.knowledge')

MAX_QUICK_ATTEMPTS = 3          # after this, administrators are told and retries slow to once an hour
SUSPENDED_RETRY = timedelta(minutes=30)
RENEW_RETRY = timedelta(minutes=5)   # a renewal failed but messages still arrive: try again well before the end
HEALTH_EVERY = 600              # seconds between looks at a running subscription's state
MEMBERS_EVERY = timedelta(hours=24)
MEMBERS_FRESH = timedelta(minutes=10)  # older than this, the list is read again before an answer relies on it
SETTINGS_LINK = '/settings#group-chat-recording'  # where administrators manage recording in the web app


def _name(space: ChatSpace) -> str:
    return space.name or 'this space'


def _when(dt) -> str:
    return f'{dt.day} {dt.strftime("%b %Y")}' if dt else ''


def space_for(db, google_space: str, name: str = '') -> ChatSpace:
    space = db.scalar(select(ChatSpace).where(ChatSpace.google_space == google_space))
    if not space:
        space = ChatSpace(google_space=google_space, name=(name or '')[:200])
        db.add(space)
        db.flush()
    elif name and name != space.name:
        space.name = name[:200]
    return space


# ---- Who may do what ---------------------------------------------------------------------------------------

def can_request(db, user) -> bool:
    return perms.allows(db, user, 'knowledge', 'create')


def can_decide(db, user) -> bool:
    return perms.allows(db, user, 'knowledge', 'approve')


def deciders(db) -> list[Employee]:
    """Everyone active who may approve recording (administrators and super-admins by default)."""
    return [p for p in db.scalars(select(Employee).where(Employee.active.is_(True)).order_by(Employee.id)) if can_decide(db, p)]


def _person(db, employee_id) -> str:
    person = db.get(Employee, employee_id) if employee_id else None
    return person.name if person else 'someone'


STOPPED_KEEPS = (f'The text of messages I already recorded is deleted within {config.KB_RAW_RETENTION_DAYS} days. '
                 'The short notes made from them stay.')
ASK_AGAIN = 'To ask an administrator to let me record it, mention me with `record this space`.'


def describe(db, space: ChatSpace) -> str:
    """Where this space's recording stands, in short sentences, for `recording status` and replies in the space.
    Never names anyone's work: only who asked, who decided, and when."""
    if space.recording == 'on':
        approved = f'{_person(db, space.decided_by)} approved recording this space on {_when(space.decided_at)}.'
        if space.subscription_state == 'active':
            return (f'I record this space for the company knowledge base. {approved} I read only messages sent after that, '
                    f'never direct messages. I keep message text for {config.KB_RAW_RETENTION_DAYS} days, and short notes on what is '
                    'decided, finished or blocked after that. An administrator can stop recording at any time with `stop recording`.')
        if space.subscription_state in ('suspended', 'failed'):
            return (f'{approved} But messages are not reaching me at the moment, so nothing is recorded now. '
                    'The administrators know.')
        return f'{approved} I start in a few minutes. Until then, nothing is recorded.'
    if space.recording == 'requested':
        return (f'{_person(db, space.requested_by)} asked to record this space on {_when(space.requested_at)}. '
                'An administrator has not decided yet. Until then, I do not read this space.')
    if space.recording == 'rejected':
        return f'An administrator decided not to record this space on {_when(space.decided_at)}. I do not read it. {ASK_AGAIN}'
    if space.recording == 'stopped':
        return f'Recording stopped on {_when(space.decided_at)}. I do not read this space. {ASK_AGAIN}'
    return f'I do not read this space. {ASK_AGAIN}'


# ---- The app joins or leaves a space ---------------------------------------------------------------------------

def app_added(db, google_space: str, name: str) -> ChatSpace:
    space = space_for(db, google_space, name)
    space.app_member = True
    return space


def app_removed(db, google_space: str) -> ChatSpace | None:
    """Removed from a space: recording stops, the subscription goes, administrators are told if it was recording."""
    space = db.scalar(select(ChatSpace).where(ChatSpace.google_space == google_space))
    if not space:
        return None
    space.app_member = False
    if space.recording in ('on', 'requested'):
        was_on = space.recording == 'on'
        space.recording, space.decided_at, space.decision_note = 'stopped', now(), 'TeamPulse was removed from the space.'
        space.decided_by = None  # nobody decided this; the approver must not look like it
        _drop_subscription(space)
        if was_on:
            for person in deciders(db):
                notify(db, person.id, f'kb_removed:{space.id}:{person.id}:{now().isoformat()}',
                       f'TeamPulse was removed from the Google Chat space “{_name(space)}”, so recording that space stopped.', link=SETTINGS_LINK)
    return space


# ---- Request and decision --------------------------------------------------------------------------------------

def request(db, user, space: ChatSpace, reason: str = '') -> str:
    """Ask to record a space. Returns the reply for the space."""
    if not can_request(db, user):
        return ('You do not have permission to ask for recording. An administrator can give it to you in Roles & permissions '
                '(Company knowledge (group chats): create).')
    if not space.app_member:
        space.app_member = True
    if space.recording == 'on':
        return describe(db, space)
    if space.recording == 'requested':
        return (f'{_person(db, space.requested_by)} already asked on {_when(space.requested_at)}. '
                'An administrator will decide. Until then, I do not read this space.')
    space.recording, space.requested_by, space.requested_at = 'requested', user.id, now()
    space.request_reason, space.reminded_at = (reason or '').strip()[:300], None
    space.decided_by = space.decided_at = None
    space.decision_note = ''
    space.notice_sent = False
    from backend.app.services.knowledge.capture import _seen_member
    google_user = _google_user_of(db, user)
    if google_user:
        _seen_member(db, space, google_user, user.id)
    audit(db, user, f'Asked to record the Google Chat space “{_name(space)}”.')
    _ask_deciders(db, space)
    return (f'Thanks, {user.name.split()[0]}. I asked the administrators to approve recording this space. '
            'Until one of them approves, I do not read it. If they approve, I say here who approved it, and I read only '
            f'messages sent after that. I keep message text for {config.KB_RAW_RETENTION_DAYS} days, and short notes on what is '
            'decided, finished or blocked after that.')


def _google_user_of(db, user) -> str:
    from backend.app.models import ChatLink, ChatUser
    link = db.get(ChatLink, user.id)
    if link:
        return link.google_user
    known = db.scalar(select(ChatUser).where(ChatUser.employee_id == user.id))
    return known.google_user if known else ''


def _ask_deciders(db, space: ChatSpace, reminder: bool = False) -> int:
    from backend.app.services.knowledge import chat as kb_chat
    card = kb_chat.approval_card(db, space, reminder=reminder)
    asked = 0
    for person in deciders(db):
        google_chat.queue_card(db, person.id, card)
        notify(db, person.id, f'kb_request:{space.id}:{person.id}:{space.requested_at.isoformat()}' + (':reminder' if reminder else ''),
               ('Reminder: ' if reminder else '') + f'{_person(db, space.requested_by)} asks to record the Google Chat space '
               f'“{_name(space)}”. Approve or decline it in Google Chat, or in Settings → Group chat recording.', link=SETTINGS_LINK)
        asked += 1
    if not asked:
        log.warning('Recording request for space %s: nobody may approve it (no one has knowledge.approve).', space.id)
    return asked


def decide(db, user, space_id: int, approve: bool, note: str = '') -> ChatSpace:
    """Approve or reject a pending request. Deciding twice changes nothing (the first decision stands)."""
    if not can_decide(db, user):
        raise HTTPException(403, 'Only administrators can approve or decline recording a space.')
    space = db.get(ChatSpace, space_id)
    if not space:
        raise HTTPException(404, 'That space is no longer known.')
    if space.recording != 'requested':
        return space
    if approve:
        missing = events.missing_setup()
        if missing:
            raise HTTPException(409, 'Recording cannot start yet: the Google setup is not finished (missing '
                                + ', '.join(missing) + '). See docs/KNOWLEDGE_BASE_SETUP.md.')
        if not space.app_member:
            raise HTTPException(409, 'TeamPulse is no longer in that space. Add it again, then ask again.')
    space.recording = 'on' if approve else 'rejected'
    space.decided_by, space.decided_at, space.decision_note = user.id, now(), (note or '').strip()[:300]
    if approve:
        space.recording_since = now()
        space.subscription_state, space.subscription_error = 'pending', ''
        space.subscription_attempts, space.subscription_retry_at, space.notice_sent = 0, None, False
    audit(db, user, ('Approved' if approve else 'Declined') + f' recording the Google Chat space “{_name(space)}”.')
    reason = f' Reason: {space.decision_note}' if space.decision_note else ''
    if space.requested_by and space.requested_by != user.id:
        if approve:
            text = (f'{user.name} approved recording the Google Chat space “{_name(space)}”. '
                    'I will say so in the space when recording starts.' + reason)
        else:
            text = f'{user.name} declined recording the Google Chat space “{_name(space)}”, so I do not read it.' + reason
        notify(db, space.requested_by, f'kb_decision:{space.id}:{space.decided_at.isoformat()}', text)
        google_chat.queue_message(db, space.requested_by, text)
    if not approve:
        # The reason is for the person who asked (their DM), not for the whole space.
        google_chat.queue_space_message(db, space.google_space, 'An administrator decided not to record this space, so I do not read it.', user.id)
    return space


def stop(db, user, space_id: int, note: str = '', announce: bool = True) -> ChatSpace:
    """End recording (or a pending request). `announce=False` when the caller replies in the space itself."""
    if not can_decide(db, user):
        raise HTTPException(403, 'Only administrators can stop recording a space.')
    space = db.get(ChatSpace, space_id)
    if not space:
        raise HTTPException(404, 'That space is no longer known.')
    if space.recording not in ('on', 'requested'):
        return space
    was_on = space.recording == 'on'
    space.recording = 'stopped'
    space.decided_by, space.decided_at, space.decision_note = user.id, now(), (note or '').strip()[:300]
    _drop_subscription(space)
    audit(db, user, f'Stopped recording the Google Chat space “{_name(space)}”.')
    if was_on and space.app_member and announce:
        google_chat.queue_space_message(db, space.google_space, f'{user.name} stopped recording this space. I no longer read it. '
                                        + STOPPED_KEEPS, user.id)
    return space


def _drop_subscription(space: ChatSpace) -> None:
    space.subscription_state = 'deleting' if space.subscription else ''
    space.subscription_expires_at = None
    space.subscription_retry_at = None


# ---- Keeping Google in step ----------------------------------------------------------------------------------

_sync_lock = threading.Lock()       # the tick and the sync after a click must not both create a subscription
_health_checked: dict[int, float] = {}


def _alert(db, space: ChatSpace, what: str) -> None:
    """Tell every administrator, once a day per problem."""
    text = f'Group chat recording problem in “{_name(space)}”: {what}'
    for person in deciders(db):
        key = f'kb_problem:{space.id}:{person.id}:{today()}:{what[:80]}'
        if not db.scalar(select(Notification.id).where(Notification.key == key)):
            notify(db, person.id, key, text, link=SETTINGS_LINK)
            google_chat.queue_message(db, person.id, text)


def _explain(exc: events.GoogleError) -> str:
    if exc.status in (401, 403):
        return ('Google has not given TeamPulse permission to read this space. A Google Workspace administrator has to approve it '
                '(setup guide, step 3).')
    if exc.status == 404:
        return 'Google no longer finds this space. Check that TeamPulse is still a member of it.'
    return 'Google did not answer as expected. TeamPulse keeps trying.'


def _suspended(db, space: ChatSpace, reason: str) -> None:
    space.subscription_state = 'suspended'
    space.subscription_retry_at = now() + SUSPENDED_RETRY
    why = 'because TeamPulse lost a permission' if 'PERMISSION' in reason.upper() else 'because of a problem on the way to TeamPulse'
    space.subscription_error = (f'Google stopped sending messages {why}. Whoever runs the TeamPulse server can restore it '
                                '(setup guide, “Paused by Google”).')
    _alert(db, space, f'messages are not arriving, so nothing is recorded. {space.subscription_error}')
    log.warning('Google suspended the subscription of space %s: %s', space.id, reason or 'no reason given')


def _failed(db, space: ChatSpace, exc: events.GoogleError) -> None:
    space.subscription_attempts += 1
    space.subscription_error = _explain(exc)[:200]
    if space.subscription_state == 'active' and space.subscription_expires_at and space.subscription_expires_at > now():
        space.subscription_retry_at = now() + RENEW_RETRY  # messages still arrive: nothing to report yet
        log.warning('Renewing the subscription of space %s failed (attempt %s): %s', space.id, space.subscription_attempts, exc)
        return
    quick = space.subscription_attempts < MAX_QUICK_ATTEMPTS
    space.subscription_retry_at = now() + (timedelta(minutes=2 ** space.subscription_attempts) if quick else timedelta(hours=1))
    if space.subscription_attempts == MAX_QUICK_ATTEMPTS:
        space.subscription_state = 'failed'
        _alert(db, space, f'messages are not arriving, so nothing is recorded. {space.subscription_error}')
    log.warning('Knowledge base subscription for space %s failed (attempt %s): %s', space.id, space.subscription_attempts, exc)


def _active(db, space: ChatSpace, sub: dict) -> None:
    space.subscription = sub['name'][:200]
    space.subscription_expires_at = sub.get('expires_at')
    if sub.get('state') == 'SUSPENDED':
        _suspended(db, space, sub.get('reason') or '')
        return
    space.subscription_state = 'active'
    space.subscription_error, space.subscription_attempts, space.subscription_retry_at = '', 0, None
    if not space.notice_sent and space.app_member:
        space.recording_since = now()  # from the moment the space is told, not from the click on Approve
        by = _person(db, space.decided_by)
        google_chat.queue_space_message(
            db, space.google_space,
            f'I now record this space for the company knowledge base. {by} approved it.\n'
            '- I read only messages sent from now on. I never read direct messages.\n'
            f'- I keep message text for {config.KB_RAW_RETENTION_DAYS} days, and short notes on what is decided, finished or blocked.\n'
            '- Mention me with `recording status` to see this again. An administrator can stop recording at any time.',
            space.decided_by or space.requested_by)
        space.notice_sent = True


def ensure_subscription(db, space: ChatSpace) -> bool:
    try:
        sub = events.create_subscription(space.google_space)
    except events.GoogleError as exc:
        _failed(db, space, exc)
        return False
    again = space.notice_sent  # it was recording before: something may have been said in between
    _active(db, space, sub)
    db.commit()  # keep the subscription's name whatever happens next, and hold no lock during the calls below
    if again:
        _catch_up(db, space)
    sync_members(db, space)
    return True


def _catch_up(db, space: ChatSpace) -> None:
    from backend.app.services.knowledge.capture import catch_up_gap
    catch_up_gap(db, space)
    db.commit()


def _replace(db, space: ChatSpace) -> bool:
    """The subscription is gone at Google (expired subscriptions are deleted there): make a new one."""
    space.subscription, space.subscription_state, space.subscription_expires_at = '', 'pending', None
    space.subscription_attempts, space.subscription_retry_at = 0, None
    return ensure_subscription(db, space)


def _over(space: ChatSpace) -> bool:
    return bool(space.subscription_expires_at and space.subscription_expires_at <= now())


def _reactivate(db, space: ChatSpace) -> bool:
    """Suspended: ask Google to deliver again. Its end date does not move, so past it only a new subscription helps."""
    try:
        sub = events.get_subscription(space.subscription) if not _over(space) else None
        if sub and sub.get('state') != 'ACTIVE':
            sub = events.reactivate_subscription(space.subscription)
    except events.GoogleError as exc:
        if exc.status != 404 and not _over(space):
            space.subscription_retry_at = now() + SUSPENDED_RETRY
            log.warning('Reactivating the subscription of space %s failed: %s', space.id, exc)
            return False
        sub = None
    if sub is None:
        return _replace(db, space)
    _active(db, space, sub)
    db.commit()
    if space.subscription_state != 'active':
        return False
    _catch_up(db, space)
    return True


def _check_health(db, space: ChatSpace) -> None:
    """Every few minutes: does Google still deliver, and was the notice in the space really posted?"""
    if time.monotonic() - _health_checked.get(space.id, float('-inf')) < HEALTH_EVERY:
        return
    _health_checked[space.id] = time.monotonic()
    try:
        sub = events.get_subscription(space.subscription)
    except events.GoogleError as exc:
        if exc.status == 404:
            _replace(db, space)
        return
    if sub.get('state') == 'SUSPENDED':
        _suspended(db, space, sub.get('reason') or '')
    if db.scalar(select(OutboxMessage.id).where(OutboxMessage.space == space.google_space, OutboxMessage.status == 'Failed',
                                                OutboxMessage.created_at >= space.recording_since).limit(1)):
        _alert(db, space, 'the notice that TeamPulse records this space could not be posted there. Please tell its members.')


def renew(db, space: ChatSpace) -> bool:
    try:
        sub = events.renew_subscription(space.subscription)
    except events.GoogleError as exc:
        if exc.status == 404 or _over(space):
            return _replace(db, space)
        _failed(db, space, exc)
        return False
    _active(db, space, sub)
    return True


def refresh_members(db, spaces) -> None:
    """Before an answer: read the member lists that are not fresh. A space whose list cannot be read keeps its old
    members_synced_at, and search leaves it out once that is too old (retrieve.MEMBERS_TRUSTED)."""
    if not events.enabled():
        return
    for space in spaces:
        if space.app_member and (not space.members_synced_at or now() - space.members_synced_at > MEMBERS_FRESH):
            sync_members(db, space)
            db.commit()


def sync_members(db, space: ChatSpace) -> None:
    """Who is in the space now (Chat API, chat.bot scope). People who left keep their past messages."""
    try:
        people = events.list_members(space.google_space)
    except events.GoogleError as exc:
        log.warning('Members of space %s could not be listed: %s', space.id, exc)
        return
    from backend.app.services.knowledge.capture import resolve_sender
    present = {p['google_user'] for p in people}
    for p in people:
        try:  # one by one: a lookup can take a second, and a message of the same person may arrive meanwhile
            employee_id = resolve_sender(db, p['google_user'], {'displayName': p['display_name']}) if p['google_user'].startswith('users/') else None
            member = db.scalar(select(ChatSpaceMember).where(ChatSpaceMember.space_id == space.id, ChatSpaceMember.google_user == p['google_user']))
            if not member:
                db.add(ChatSpaceMember(space_id=space.id, google_user=p['google_user'], employee_id=employee_id))
            else:
                member.left_at, member.employee_id = None, member.employee_id or employee_id
            db.commit()
        except IntegrityError:
            db.rollback()  # the message just stored the same person
    for member in db.scalars(select(ChatSpaceMember).where(ChatSpaceMember.space_id == space.id, ChatSpaceMember.left_at.is_(None))):
        if member.google_user not in present:
            member.left_at = now()
    space.members_synced_at = now()


def sync_subscriptions(db) -> dict:
    """One pass: every space's subscription matches its recording state. Safe to run every minute; when a pass is already
    running (a click on Approve during the tick), this one leaves the work to it."""
    done = {'created': 0, 'renewed': 0, 'deleted': 0, 'reactivated': 0, 'members': 0}
    if not events.enabled() or not _sync_lock.acquire(blocking=False):
        return done
    try:
        return _sync(db, done)
    finally:
        _sync_lock.release()


def _sync(db, done: dict) -> dict:
    t = now()
    soon = t + timedelta(minutes=config.KB_RENEW_BEFORE_MINUTES)
    for space in list(db.scalars(select(ChatSpace).where(ChatSpace.subscription_state != ''))):
        due = not space.subscription_retry_at or space.subscription_retry_at <= t
        if space.recording != 'on':
            if space.subscription_state == 'deleting' and due:
                try:
                    events.delete_subscription(space.subscription)
                    space.subscription, space.subscription_state, space.subscription_error = '', '', ''
                    done['deleted'] += 1
                except events.GoogleError as exc:
                    space.subscription_retry_at = t + timedelta(minutes=15)
                    space.subscription_error = _explain(exc)[:200]
            elif space.subscription_state != 'deleting':
                _drop_subscription(space)
        elif space.subscription_state in ('pending', 'failed') and due:
            if space.subscription:
                done['renewed'] += renew(db, space)
            else:
                done['created'] += ensure_subscription(db, space)
        elif space.subscription_state == 'active' and space.subscription_expires_at and space.subscription_expires_at <= soon and due:
            done['renewed'] += renew(db, space)
        elif space.subscription_state == 'active':
            _check_health(db, space)
        elif space.subscription_state == 'suspended' and due:
            done['reactivated'] += _reactivate(db, space)
        db.commit()
    for space in list(db.scalars(select(ChatSpace).where(ChatSpace.recording == 'on', ChatSpace.subscription_state == 'active'))):
        if not space.members_synced_at or t - space.members_synced_at > MEMBERS_EVERY:
            sync_members(db, space)
            done['members'] += 1
            db.commit()
    return done


def lifecycle(db, event: events.PushEvent) -> str:
    """Google's notes about a subscription: expiring soon, expired, suspended."""
    name = event.subscription
    space = db.scalar(select(ChatSpace).where(ChatSpace.subscription == name)) if name else None
    if not space:
        return 'unknown subscription'
    kind = event.type.removeprefix(events.LIFECYCLE)
    if kind == 'expirationReminder':
        outcome = 'renewed' if space.recording == 'on' and renew(db, space) else 'not renewed'
    elif kind == 'expired':
        space.subscription, space.subscription_expires_at = '', None
        space.subscription_attempts, space.subscription_retry_at = 0, None  # the next tick makes a new one
        space.subscription_state = 'pending' if space.recording == 'on' else ''
        outcome = 'expired'
    elif kind == 'suspended' and space.recording == 'on':
        about = (event.data or {}).get('subscription') or {}
        _suspended(db, space, str(about.get('suspensionReason') or about.get('suspension_reason') or ''))
        outcome = 'suspended'
    else:
        outcome = 'ignored'
    db.commit()
    return outcome


def remind(db) -> int:
    """Requests nobody decided after KB_REQUEST_REMINDER_DAYS working days: ask the administrators once more."""
    reminded = 0
    for space in list(db.scalars(select(ChatSpace).where(ChatSpace.recording == 'requested', ChatSpace.reminded_at.is_(None)))):
        if space.requested_at and business_day(space.requested_at.date(), config.KB_REQUEST_REMINDER_DAYS) <= today():
            _ask_deciders(db, space, reminder=True)
            space.reminded_at = now()
            reminded += 1
    if reminded:
        db.commit()
    return reminded
