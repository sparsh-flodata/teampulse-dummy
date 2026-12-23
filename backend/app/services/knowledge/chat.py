"""Group chat recording in Google Chat (docs/KNOWLEDGE_BASE_PLAN.md, decision D3).

    space_message()   the app is mentioned in a group space: record this space / stop recording / recording status / help.
                      In a recorded space anything else is a question, answered only from that space and the records every
                      member may see (answer.in_space); elsewhere it gets the usual "message me directly".
    approval_card()   what each administrator gets in their DM, with Approve / Reject and an optional note
    handle_dm()       `recorded spaces` in a DM: requests waiting, spaces recorded, stopped ones
    click()           the buttons (op kb_*)

The model routes the words (services/intent.py); the keyword patterns below are used only when no model is configured.
"""
import re
from fastapi import HTTPException
from sqlalchemy import func, select
from backend.app.channels import workspace_events as events
from backend.app.core import config, permissions as perms
from backend.app.models import ChatMessage, ChatSpace, ChatSpaceMember, Employee
from backend.app.services import chat_style, manager_chat
from backend.app.services.chat_style import esc, note, row
from backend.app.services.knowledge import recording

OUTDATED = 'That button is out of date.'
PRIVATE = ('Message me directly to share updates or ask about work. I keep everyone’s work private, '
           'so I don’t discuss it in shared spaces.')
SPACE_HELP = ('In this space I can do three things:\n'
              '`record this space` asks an administrator to let me record it for the company knowledge base.\n'
              '`recording status` tells you if I record this space.\n'
              '`stop recording` stops it (administrators only).')
INTRO = ('Hi, I’m TeamPulse. I don’t read this space.\n'
         'To let me keep track of the work discussed here for the company knowledge base, mention me with `record this space`. '
         'An administrator then decides. I never read direct messages.\n'
         'For your own tasks, message me directly.')

# Keyword fallback, only when no model is configured (the model routes otherwise).
_OFFLINE = [
    (re.compile(r'\s*(?:please\s+|can you\s+|could you\s+)?(?:start\s+)?record(?:ing)?\s+(?:this|the|our)\s+'
                r'(?:space|chat|group|room|conversation)(?:\s*please)?\s*(?:[:\-–]\s*(?P<reason>.+?))?\s*[.!?]*\s*', re.I | re.S), 'record'),
    (re.compile(r'\s*(?:please\s+)?stop\s+recording(?:\s+(?:this|the)\s+(?:space|chat|group|room))?\s*[.!?]*\s*', re.I), 'stop'),
    (re.compile(r'\s*(?:recording\s+status|are\s+you\s+recording(?:\s+this(?:\s+(?:space|chat|group))?)?)\s*[.!?]*\s*', re.I), 'status'),
    (re.compile(r'\s*(?:help|hi|hello|hey)\s*[.!?]*\s*', re.I), 'help'),
]
_DM_OFFLINE = re.compile(r'\s*(?:show\s+(?:me\s+)?)?(?:the\s+)?(?:recorded\s+(?:spaces|chats|group chats)|recording\s+requests)\s*[.!?]*\s*', re.I)


def _offline(text: str) -> tuple[str | None, str]:
    for pattern, op in _OFFLINE:
        m = pattern.fullmatch(text or '')
        if m:
            return op, ((m.groupdict().get('reason') or '').strip() if op == 'record' else '')
    return None, ''


def _canonical(command: str) -> tuple[str | None, str]:
    low = command.strip().lower()
    if low.startswith('record this space'):
        _, _, reason = command.partition(':')
        return 'record', reason.strip()
    return {'stop recording': 'stop', 'recording status': 'status', 'help': 'help'}.get(low), ''


# ---- Mentions in a group space -----------------------------------------------------------------------------

async def space_message(db, user, google_space: str, space_name: str, text: str, thread_key: str = '') -> str:
    """The reply in the space to a message that mentions the app."""
    from backend.app.services import intent
    space = recording.space_for(db, google_space, space_name)
    space.app_member = True
    routed = await intent.route_space(text)
    op, reason = _offline(text) if routed is intent.OFFLINE else (_canonical(routed.command) if routed.command else (None, ''))
    if op == 'record':
        reply = recording.request(db, user, space, reason)
    elif op == 'stop':
        if not recording.can_decide(db, user):
            reply = 'Only an administrator can stop recording. ' + recording.describe(db, space)
        elif space.recording not in ('on', 'requested'):
            reply = recording.describe(db, space)
        else:
            recording.stop(db, user, space.id, 'Stopped from the space.', announce=False)
            reply = 'Stopped. I no longer read this space. ' + recording.STOPPED_KEEPS
    elif op == 'status':
        reply = recording.describe(db, space)
    elif op == 'help':
        reply = SPACE_HELP + '\n\n' + recording.describe(db, space)
    elif space.recording == 'on' and perms.allows(db, user, 'knowledge', 'view'):
        # A question about this space's work (steps 3–4): summarize what is new, then answer only from what every
        # member of the space may see (answer.in_space applies the group audience rule in SQL).
        from backend.app.services import guardrails
        from backend.app.services.knowledge import answer, summarize
        db.commit()
        if wait := guardrails.check_input(user, text):  # the same limit per person as in direct messages
            return wait
        await summarize.catch_up(db, space)
        reply = await answer.in_space(db, user, space, text, thread_key=thread_key)
    else:
        reply = PRIVATE + '\n\n' + SPACE_HELP
    db.commit()
    return reply


def added(db, google_space: str, space_name: str) -> str:
    space = recording.app_added(db, google_space, space_name)
    db.commit()
    return INTRO if space.recording in ('off', 'rejected', 'stopped') else recording.describe(db, space)


def removed(db, google_space: str) -> None:
    recording.app_removed(db, google_space)
    db.commit()


# ---- Cards ---------------------------------------------------------------------------------------------------

def _button(label: str, op: str, filled: bool = False, **params) -> dict:
    return manager_chat._button(label, 'kb_' + op, filled, **params)


def _card(title: str, subtitle: str, sections: list, fallback: str = '') -> dict:
    return chat_style.card('knowledge', title, subtitle, sections, fallback)


def _when(dt) -> str:
    return f'{dt.day} {dt.strftime("%b %Y")}' if dt else ''


def _name(db, employee_id) -> str:
    person = db.get(Employee, employee_id) if employee_id else None
    return person.name if person else 'someone'


def _members(db, space) -> int:
    return db.scalar(select(func.count(ChatSpaceMember.id)).where(ChatSpaceMember.space_id == space.id, ChatSpaceMember.left_at.is_(None))) or 0


def _kept(db, space) -> int:
    return db.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.space_id == space.id, ChatMessage.text != '')) or 0


def _setup_warning() -> dict | None:
    """Recording cannot start until an administrator finishes the Google setup. Bold, not red: red is only for late counts."""
    missing = events.missing_setup()
    if not missing:
        return None
    return chat_style.section(None, [note(f'<b>The Google setup is not finished.</b> Recording can start only after it is '
                                          f'(missing: {esc(", ".join(missing))}; see docs/KNOWLEDGE_BASE_SETUP.md). '
                                          'You can decline now. To approve later, send me <b>recorded spaces</b>.')])


def _approve_terms() -> list[dict]:
    """Exactly what an administrator approves, one fact per row."""
    days = config.KB_RAW_RETENTION_DAYS
    return [note('<b>Only new messages.</b> Messages sent before you approve, and direct messages, are never read.'),
            note(f'<b>Text kept for {days} days.</b> Short notes on what is decided, finished or blocked are kept after that.'),
            note('<b>The space is told.</b> TeamPulse posts who approved it. Any administrator can stop recording at any time.')]


_OUTCOMES = {
    'on': ('Approved', 'TeamPulse starts reading new messages once Google confirms, usually within a few minutes. It says so in the space.'),
    'rejected': ('Declined', 'TeamPulse does not read this space.'),
    'stopped': ('Stopped', 'TeamPulse no longer reads this space.'),
    'off': ('Withdrawn', 'Nothing is recorded.'),
}


def approval_card(db, space: ChatSpace, reminder: bool = False, problem: str = '') -> dict:
    """The decision card in an administrator's DM. After the decision it shows the outcome instead of buttons."""
    who, where = _name(db, space.requested_by), space.name or 'a group space'
    facts = [note(f'<b>{esc(who)}</b> asks to record <b>{esc(where)}</b> for the company knowledge base.')]
    members = _members(db, space)
    facts += [row(esc(value), top=label) for label, value in (
        ('Why they asked', space.request_reason), ('Asked on', _when(space.requested_at)),
        ('Members', '' if not members else '1 person' if members == 1 else f'{members} people')) if value]
    subtitle = ('Reminder · ' if reminder and space.recording == 'requested' else '') + (space.name or 'Group space')
    fallback = f'{who} asks to record {where}'
    if space.recording != 'requested':
        label, meaning = _OUTCOMES.get(space.recording, (space.recording.title(), ''))
        by = f' by {esc(_name(db, space.decided_by))}' if space.decided_by else ''
        end = [note(f'<b>{label}</b>{by}' + (f' on {_when(space.decided_at)}' if space.decided_at else '') + f'. {meaning}')]
        if space.decision_note:
            end.append(row(esc(space.decision_note), top='Reason for the decision'))
        return _card('Record a group chat', subtitle, [chat_style.section(None, facts), chat_style.section(None, end)], fallback)
    warning = _setup_warning()
    end = ([note(f'<b>Not approved:</b> {esc(problem)}')] if problem else []) + [
        {'textInput': {'name': 'note', 'label': f'Reason for {who.split()[0]} (optional)', 'type': 'SINGLE_LINE',
                       'hintText': f'Only {who.split()[0]} and administrators see this.'}},
        {'buttonList': {'buttons': [b for b in (
            None if warning else _button('Approve', 'decide', True, space_id=space.id, approve='yes'),
            _button('Decline', 'decide', False, space_id=space.id, approve='no')) if b]}}]
    sections = [chat_style.section(None, facts), chat_style.section('If you approve', _approve_terms()), warning,
                chat_style.section(None, end)]
    return _card('Record a group chat', subtitle, sections, fallback)


_FLOW = {'active': '', 'pending': 'Starting', 'suspended': 'Paused by Google', 'failed': 'Messages not arriving'}


def spaces_card(db, user) -> dict:
    """`recorded spaces`: administrators see every space; others only the spaces they are a member of."""
    decide = recording.can_decide(db, user)
    spaces = list(db.scalars(select(ChatSpace).order_by(ChatSpace.id)))
    if not decide:
        mine = set(db.scalars(select(ChatSpaceMember.space_id).where(ChatSpaceMember.employee_id == user.id, ChatSpaceMember.left_at.is_(None))))
        spaces = [s for s in spaces if s.id in mine]
    waiting, on, ended, troubled = [], [], [], False
    for s in spaces:
        title = f'<b>{esc(s.name or "Group space")}</b>'
        if s.recording == 'requested':
            waiting.append(row(title, bottom=f'Asked by {_name(db, s.requested_by)} on {_when(s.requested_at)}',
                               button=_button('Decide', 'open', space_id=s.id) if decide else None))
        elif s.recording == 'on':
            kept = _kept(db, s)
            bits = [_FLOW.get(s.subscription_state, 'Starting'), f'approved by {_name(db, s.decided_by)} on {_when(s.recording_since)}',
                    chat_style.plural(kept, 'message') + ' kept' if kept else '']
            line = ' · '.join(b for b in bits if b)
            on.append(row(title, bottom=line[:1].upper() + line[1:],
                          button=_button('Stop', 'stop', space_id=s.id) if decide else None))
            if decide and s.subscription_state in ('suspended', 'failed') and s.subscription_error:
                on.append(note(esc(s.subscription_error)))
                troubled = True
        elif s.recording in ('rejected', 'stopped'):
            ended.append((s.decided_at, s.id, row(title, bottom=f'{"Declined" if s.recording == "rejected" else "Stopped"} on {_when(s.decided_at)}')))
    empty = 'No space is recorded.' if decide else 'None of your spaces is recorded.'
    latest = [widget for *_, widget in sorted(ended, key=lambda x: x[:2], reverse=True)[:5]]
    settings = chat_style.link_button('Open settings', recording.SETTINGS_LINK) if troubled else None
    sections = [_setup_warning() if decide else None,
                chat_style.section('Waiting for a decision', waiting, keep=5),
                chat_style.section('Recorded', on, keep=8, empty=empty),
                chat_style.section(None, [{'buttonList': {'buttons': [settings]}}]) if settings else None,
                chat_style.section('Stopped or declined', latest, keep=3)]
    fallback = f'{len(on)} recorded, {len(waiting)} waiting for a decision' if decide else f'{len(on)} of your spaces recorded'
    return _card('Recorded group chats', 'All spaces' if decide else 'Spaces you are in', sections, fallback)


def stop_card(space: ChatSpace) -> dict:
    """Stopping is announced in the space and only a new request starts it again, so it takes a second press."""
    where = space.name or 'this space'
    return _card('Stop recording', where, [chat_style.section(None, [
        note(f'Stop recording <b>{esc(where)}</b>? The space is told. ' + esc(recording.STOPPED_KEEPS)
             + ' Recording starts again only if someone there asks and an administrator approves.'),
        {'buttonList': {'buttons': [_button('Stop recording', 'stop_yes', True, space_id=space.id), _button('Keep recording', 'keep')]}}])],
        f'Stop recording {where}?')


def _summary(db, user) -> str:
    """The plain line kept in the chat history (the card carries the details)."""
    states = list(db.scalars(select(ChatSpace.recording)))
    on, waiting = states.count('on'), states.count('requested')
    if not recording.can_decide(db, user):
        return 'Here are the recorded group chats you are in.'
    return (f'{chat_style.plural(on, "group chat")} recorded, '
            f'{chat_style.plural(waiting, "request")} waiting for a decision.')


def handle_dm(db, user, command: str | None, offline: bool) -> dict | None:
    """`recorded spaces` in a DM. None when the message is something else."""
    if not command:
        return None
    if not (_DM_OFFLINE.fullmatch(command) if offline else command.strip().lower() == 'recorded spaces'):
        return None
    return {'reply': _summary(db, user), 'chat': spaces_card(db, user)}


# ---- Buttons ------------------------------------------------------------------------------------------------

def owns(params: dict) -> bool:
    return (params.get('op') or '').startswith('kb_')


def _space(db, params) -> ChatSpace:
    try:
        space = db.get(ChatSpace, int(params.get('space_id', '')))
    except ValueError:
        space = None
    if not space:
        raise HTTPException(404, OUTDATED)
    return space


def click(db, user, params: dict, form: dict) -> tuple[dict, bool]:
    """A button press: (message, replace_the_clicked_message)."""
    op = (params.get('op') or '').removeprefix('kb_')
    try:
        if op == 'open':
            if not recording.can_decide(db, user):  # an old card, after the role changed
                raise HTTPException(403, 'Only administrators can approve or decline recording a space.')
            return approval_card(db, _space(db, params)), False
        if op == 'decide':
            space = _space(db, params)
            try:
                space = recording.decide(db, user, space.id, params.get('approve') == 'yes', (form.get('note') or '').strip())
                db.commit()
            except HTTPException as exc:
                db.rollback()
                if exc.status_code == 403:
                    raise
                return approval_card(db, db.get(ChatSpace, space.id), problem=str(exc.detail)), True
            return approval_card(db, space), True
        if op == 'keep':
            return spaces_card(db, user), True
        if op == 'stop':
            space = _space(db, params)
            if not recording.can_decide(db, user):
                raise HTTPException(403, 'Only administrators can stop recording a space.')
            return (stop_card(space) if space.recording in ('on', 'requested') else spaces_card(db, user)), True
        if op == 'stop_yes':
            recording.stop(db, user, _space(db, params).id, 'Stopped from Google Chat.')
            db.commit()
            return spaces_card(db, user), True
    except HTTPException as exc:
        db.rollback()
        return {'text': str(exc.detail)}, False
    return {'text': OUTDATED}, False
