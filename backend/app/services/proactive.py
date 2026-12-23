"""The proactive assistant: daily check-ins, and one inbound router for Google Chat and the in-app chat
(plan sections 5 and 6).

Outbound: run_check_ins (every workflow tick) sends at most one daily check-in per person per day. The
unique (employee_id, kind, period) constraint on check_ins makes a second tick, a restart or a second
process unable to send twice.

Inbound: handle_inbound sees every message first: commands, then a pending confirmation, then a reply
to an open check-in, and otherwise the normal assistant (converse).

Never log message text or model output here; ids, counts and timings only.
"""
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from backend.app.core import config, permissions as perms, tracing
from backend.app.models import (
    AgentAction, CheckIn, Conversation, Dependency, Employee, MessageReceipt, Project, UpdateRequest, WorkItem, now,
)
from backend.app.services import attachments as files
from backend.app.services import checkin_reply
from backend.app.services import manager_chat, references, status_report
from backend.app.services.checkin_reply import AGENT, NO, YES, short_date, short_title, _md
from backend.app.services.formatting import sanitize
from backend.app.services.work import ACTIVE, OPEN_DEP, business_day, latest_commitment, notify, today

log = logging.getLogger('teampulse.checkin')

OPEN_STATES = ('Open', 'Clarifying', 'Confirming')
REPLY_HOW = 'Reply to this message (Quote in reply) in your own words'
ASKED_STATES = ('Clarifying', 'Confirming')  # the bot asked a question inside a check-in someone replied to
REQUEST_ITEMS = 6
REQUEST_DAYS = 7
FILE_QUESTION_HOURS = 24
HELP = ('Hi, I\'m TeamPulse. Tell me how your work is going in your own words, for example '
        '"the Atlas review is 60% done, 4 hours left". On weekdays I check in about work that needs your word.\n\n'
        '- `status`: your projects, tasks and team at a glance\n- `status of <project>`: one project in detail\n'
        '- Short names: `#190` for a task, `#ARI` for a project (its initials), as shown in `status`\n'
        '- `brief`: your morning summary now (`brief you` / `brief projects` / `brief people` picks its layout; `brief off`, `brief at 9:00`)' + chr(10) +
        '- `all projects`, `projects behind`, `who is working on #ari`, `what is left in atlas`' + chr(10) +
        '- `due today` / `due this week` / `deadlines this month` / `most overdue`' + chr(10) +
        '- `ping the atlas team` (optionally `: your message`), `ping everyone with overdue tasks`, `nudge Rohit`, `ping status`' + chr(10) +
        '- `remind me tomorrow about #196`' + chr(10) +
        '- `my skills`, `add skill Python 4 3 years`' + chr(10) +
        '- Managers: `talent pool`, `rating of <person>`, `who is best at Python`, and `match project` with a PDF, a Word file or text' + chr(10) +
        '- `layout`: choose how status cards look' + chr(10) +
        '- `team status`: what your team is on\n- `overdue`: only what needs attention\n'
        '- `pause`: no check-ins until tomorrow\n- `resume`: check-ins back on\n- `undo`: reverse my last automatic update\n'
        '- `help`: this message')


# ---- Time --------------------------------------------------------------------------------------

def org_now() -> datetime:
    return datetime.now(ZoneInfo(config.ORG_TIMEZONE))


def to_utc(local: datetime) -> datetime:
    return local.astimezone(timezone.utc).replace(tzinfo=None)


# ---- Selection -----------------------------------------------------------------------------------

def _recently_confirmed(work, hours: int) -> bool:
    return bool(work.confirmed_at and (now() - work.confirmed_at).total_seconds() <= hours * 3600)


def select_items(db, person) -> list[dict]:
    """What needs this person's word, in order, up to CHECKIN_MAX_ITEMS:
    1. owned active work overdue or due within 1 business day, not confirmed in the last 24h;
    2. open dependencies they owe that are overdue or due within 1 business day (through the commitment behind them);
    3. owned active work whose confirmation is stale (>36h, the work_health rule).
    Completed work, work awaiting verification, unaccepted commitments and archived projects are skipped."""
    base = today()
    soon = business_day(base, 1)
    owned = list(db.scalars(select(WorkItem).join(Project).where(
        Project.archived.is_(False), WorkItem.owner_id == person.id,
        WorkItem.status.in_([s for s in ACTIVE if s != 'Awaiting Verification'])).order_by(WorkItem.id)))
    commitments = {w.id: latest_commitment(db, w.id) for w in owned}
    owned = [w for w in owned if commitments[w.id] and commitments[w.id].confirmed_by]
    by_due = sorted(owned, key=lambda w: (commitments[w.id].due_date, w.id))
    chosen, items = set(), []

    def add(work, dependency=None):
        if work.id in chosen or len(items) >= config.CHECKIN_MAX_ITEMS:
            return
        chosen.add(work.id)
        items.append({'n': len(items) + 1, 'work_item_id': work.id, 'dependency_id': dependency.id if dependency else None})

    for work in by_due:
        if commitments[work.id].due_date <= soon and not _recently_confirmed(work, 24):
            add(work)
    owed = db.scalars(select(Dependency).where(Dependency.owner_id == person.id, Dependency.status.in_([s for s in OPEN_DEP if s != 'Delivered']),
                                               Dependency.due_date <= soon).order_by(Dependency.due_date, Dependency.id))
    owned_ids = {w.id: w for w in owned}
    for dep in owed:
        work = owned_ids.get(dep.upstream_work_id)
        waiting = db.get(WorkItem, dep.work_item_id)
        project = db.get(Project, waiting.project_id) if waiting else None
        if work and project and not project.archived and not _recently_confirmed(work, 24):
            add(work, dep)
    for work in by_due:
        if not _recently_confirmed(work, 36):
            add(work)
    return items


# ---- Composing --------------------------------------------------------------------------------------

def _due(d) -> str:
    base = today()
    if d < base:
        return 'was due ' + short_date(d, base)
    return 'due ' + short_date(d, base)


def item_line(db, item) -> str:
    work = db.get(WorkItem, item['work_item_id'])
    if item.get('dependency_id'):
        dep = db.get(Dependency, item['dependency_id'])
        requester = db.get(Employee, dep.requester_id)
        first = requester.name.split()[0] if requester else 'Someone'
        return f'{item["n"]}. `{short_title(_md(dep.deliverable))}` ({first} is waiting): {_due(dep.due_date)}'
    c = latest_commitment(db, work.id)
    return f'{item["n"]}. `{short_title(_md(work.title))}`: {work.progress}%, ' + (_due(c.due_date) if c else 'no due date yet')


def _example(count: int) -> str:
    return '`80%, 2h left` or `done`' if count == 1 else f'`1 is 80%, 2h left. {count} is done`'


def compose_daily(db, person, items, local: datetime | None = None) -> str:
    local = local or org_now()
    first = person.name.split()[0]
    greeting = 'Morning' if local.hour < 12 else 'Hi'
    things = '1 thing' if len(items) == 1 else f'{len(items)} things'
    lines = '\n'.join(item_line(db, i) for i in items)
    return (f'{greeting}, {first}. A quick check on {things}:\n\n{lines}\n\n'
            f'{REPLY_HOW}, for example {_example(len(items))}.\nSay `pause` to skip check-ins until tomorrow.')


# ---- Outbound -------------------------------------------------------------------------------------

def expire_check_ins(db) -> int:
    """Open check-ins past expires_at, or whose manager request was cancelled, become Expired;
    their unconfirmed proposals become Dismissed."""
    stale = list(db.scalars(select(CheckIn).where(CheckIn.status.in_(OPEN_STATES), CheckIn.expires_at <= now())))
    for ci in db.scalars(select(CheckIn).join(UpdateRequest, UpdateRequest.id == CheckIn.update_request_id)
                         .where(CheckIn.status.in_(OPEN_STATES), UpdateRequest.status == 'Cancelled')):
        if ci not in stale:
            stale.append(ci)
    for ci in stale:
        ci.status = 'Expired'
        for action in db.scalars(select(AgentAction).where(AgentAction.check_in_id == ci.id, AgentAction.status == 'Proposed')):
            action.status = 'Dismissed'
    if stale:
        db.commit()
    return len(stale)


def _paused(person, day) -> bool:
    return bool(person.checkins_paused_until and day < person.checkins_paused_until)


def run_check_ins(db, at: datetime | None = None) -> int:
    """Called every tick. Sends at most one daily check-in per person per day. Returns how many were created."""
    expire_check_ins(db)
    if not config.PROACTIVE_ENABLED:
        return 0
    local = at or org_now()
    if local.weekday() >= 5 or not (config.CHECKIN_HOUR <= local.hour < 18):
        return 0
    period = local.date().isoformat()
    expires = to_utc(datetime.combine(local.date(), time(18, 0), tzinfo=local.tzinfo))
    from backend.app.channels import google_chat
    created = 0
    people = list(db.scalars(select(Employee).where(Employee.active.is_(True), Employee.proactive_checkins.is_(True)).order_by(Employee.id)))
    if config.PROACTIVE_PILOT_EMAILS:
        people = [p for p in people if p.email.lower() in config.PROACTIVE_PILOT_EMAILS]
    from backend.app.services.lifecycle import checkins_paused
    people = [p for p in people if not checkins_paused(db, p)]  # onboarding or on leave
    for person in people:
        if _paused(person, local.date()):
            continue
        if db.scalar(select(CheckIn.id).where(CheckIn.employee_id == person.id, CheckIn.kind == 'daily', CheckIn.period == period)):
            continue
        items = select_items(db, person)
        if not items:
            continue  # no message is good news
        text = compose_daily(db, person, items, local)
        check_in = CheckIn(employee_id=person.id, kind='daily', period=period, items_json=json.dumps(items),
                           status='Open', expires_at=expires, message=text, last_message_at=now())
        try:
            with db.begin_nested():
                db.add(check_in)
                db.flush()
        except IntegrityError:
            continue  # another tick or process won the race
        db.add(Conversation(employee_id=person.id, role='assistant', message=text, agent=AGENT))
        things = '1 commitment needs' if len(items) == 1 else f'{len(items)} commitments need'
        notify(db, person.id, f'checkin:{check_in.id}', f'Daily check-in: {things} your word. Reply to the check-in message.')
        google_chat.queue_message(db, person.id, text, check_in_id=check_in.id, dry_run=config.PROACTIVE_DRY_RUN)
        db.commit()
        created += 1
    if created:
        log.info('Created %s daily check-in(s) for %s.', created, period)
    return created


def open_request_check_in(db, request, recipient, work_ids=None) -> CheckIn | None:
    """A manager's update request becomes a check-in, so the reply also updates the work.
    Items: the request's work item, or the recipient's active owned work (soonest first)."""
    if work_ids:
        works = [w for w in (db.get(WorkItem, i) for i in work_ids) if w and w.owner_id == recipient.id and w.status in ACTIVE]
    elif request.work_item_id:
        works = [w for w in [db.get(WorkItem, request.work_item_id)] if w and w.owner_id == recipient.id and w.status in ACTIVE]
    else:
        works = list(db.scalars(select(WorkItem).join(Project).where(
            Project.archived.is_(False), WorkItem.owner_id == recipient.id,
            WorkItem.status.in_([s for s in ACTIVE if s != 'Awaiting Verification']))))
        works.sort(key=lambda w: ((c := latest_commitment(db, w.id)) and c.due_date or today(), w.id))
    items = [{'n': i + 1, 'work_item_id': w.id, 'dependency_id': None} for i, w in enumerate(works[:REQUEST_ITEMS])]
    if not items:
        return None
    check_in = CheckIn(employee_id=recipient.id, kind='request', period=f'r{request.id}', update_request_id=request.id,
                       items_json=json.dumps(items), status='Open', expires_at=now() + timedelta(days=REQUEST_DAYS), last_message_at=now())
    try:
        with db.begin_nested():
            db.add(check_in)
            db.flush()
    except IntegrityError:
        return db.scalar(select(CheckIn).where(CheckIn.employee_id == recipient.id, CheckIn.kind == 'request', CheckIn.period == f'r{request.id}'))
    return check_in


def request_items_text(db, check_in) -> str:
    items = json.loads(check_in.items_json or '[]')
    if not items:
        return ''
    example = _example(len(items))
    return 'Your work:\n' + '\n'.join(item_line(db, i) for i in items) + f'\n\n{REPLY_HOW}, for example {example}.'


def record_request_message(db, check_in, sender, request):
    """The request as an assistant turn in the recipient's AI chat, with the numbered items."""
    text = f'{sender.name} asked for an update:\n{request.prompt}\n\n' + request_items_text(db, check_in)
    check_in.message = text
    db.add(Conversation(employee_id=check_in.employee_id, role='assistant', message=sanitize(text), agent=AGENT))
    return text


# ---- Inbound ----------------------------------------------------------------------------------------

def newest_check_in(db, employee, states=OPEN_STATES, skip_kind: str | None = None) -> CheckIn | None:
    query = select(CheckIn).where(CheckIn.employee_id == employee.id, CheckIn.status.in_(states), CheckIn.expires_at > now())
    if skip_kind:
        query = query.where(CheckIn.kind != skip_kind)
    for check_in in db.scalars(query.order_by(CheckIn.id.desc())):
        if check_in.update_request_id:
            request = db.get(UpdateRequest, check_in.update_request_id)
            if not request or request.status == 'Cancelled':
                continue
        return check_in
    return None


def reply_target(db, employee, quoted: str = '', thread: str = '') -> dict | None:
    """The bot message a Google Chat message replies to (quoted, or in its thread): {'update_request_id', 'check_in_id'}."""
    from backend.app.models import OutboxMessage
    if not quoted and not thread:
        return None
    match = (OutboxMessage.chat_message_name == quoted) if quoted else (OutboxMessage.chat_thread_name == thread)
    sent = db.scalar(select(OutboxMessage).where(OutboxMessage.employee_id == employee.id, OutboxMessage.status == 'Sent', match)
                     .order_by(OutboxMessage.id.desc()))
    if not sent or not (sent.update_request_id or sent.check_in_id):
        return None
    return {'update_request_id': sent.update_request_id, 'check_in_id': sent.check_in_id}


def relay_reply(db, employee, request, text) -> str:
    """Send the message to the person who asked, as the answer to their request (or as a follow-up to it)."""
    from backend.app.channels import google_chat
    from backend.app.schemas import UpdateReply
    from backend.app.services.coordination import reply_to_request
    sender = db.get(Employee, request.requester_id)
    name = sender.name if sender else 'the requester'
    if request.status == 'Responded':
        if not sender or not sender.active:
            return f'I couldn\'t send that to {name}: they are no longer active.'
        request.response = ((request.response or '') + '\n' + text.strip())[:8000]
        notify(db, sender.id, f'update-response:{request.id}:{now().timestamp()}', f'{employee.name} added to their reply.', request.work_item_id)
        google_chat.queue_message(db, sender.id, f'💬 {employee.name} added to their reply:\n{text.strip()[:1500]}')
        return f'Thanks. I sent that to {name} too.'
    try:
        with db.begin_nested():
            reply_to_request(db, employee, request, UpdateReply(message=text.strip()[:4000]))
    except HTTPException as exc:
        return f'I couldn\'t send that to {name}: {exc.detail}'
    return f'Thanks. I sent your reply to {name}.'


async def _explicit_reply(db, employee, reply_to, typed, text, channel, chat_attachments, chat_message) -> dict | None:
    """Answer the ping, request or check-in the message replies to. None when the target is not this person's."""
    request = db.get(UpdateRequest, reply_to['update_request_id']) if reply_to.get('update_request_id') else None
    if request and (request.recipient_id != employee.id or request.status == 'Cancelled'):
        request = None
    check_in = db.get(CheckIn, reply_to['check_in_id']) if reply_to.get('check_in_id') else None
    if not check_in and request:
        check_in = db.scalar(select(CheckIn).where(CheckIn.update_request_id == request.id))
    if check_in and (check_in.employee_id != employee.id or check_in.status not in OPEN_STATES or check_in.expires_at <= now()):
        check_in = None
    if check_in:
        result = await tracing.span('checkin_reply', checkin_reply.handle)(db, employee, check_in, text, channel=channel,
                                                                         chat_attachments=chat_attachments, chat_message=chat_message)
        if not result.get('handoff'):
            return result
    if request:
        return {'reply': relay_reply(db, employee, request, typed)}
    if reply_to.get('check_in_id') or reply_to.get('update_request_id'):
        return {'reply': 'That request is closed or has expired, so I didn\'t send your reply. Message me normally for anything else.'}
    return None


def _fingerprint(message, work_id, recipient_ids) -> str:
    # The same formula as converse(), so one request id has one fingerprint whichever path answered it.
    return hashlib.sha256(json.dumps([message, work_id, sorted(recipient_ids or [])]).encode()).hexdigest()


QUESTION = re.compile(r"\?\s*$|^\s*(what|which|who|whom|whose|when|where|why|how|can|could|would|should|show|list|give|tell|explain)\b", re.I)
PROGRESS_WORDS = re.compile(r"\d+\s*%|\b\d+(\.\d+)?\s*h(ours?|rs?)?\b|\b(done|finished|completed|blocked|waiting)\b", re.I)


def looks_like_question(text: str) -> bool:
    """A question or request to the bot, not an answer to a check-in: "what projects am I on?", "show my tasks"."""
    return bool(QUESTION.search(text or '')) and not PROGRESS_WORDS.search(text or '')


def _is_new_command(db, employee, text) -> bool:
    from backend.app.services.coordination import coordination_intent
    if text.lower().startswith('plan:'):
        return True
    try:
        intent = coordination_intent(db, employee, text)
    except HTTPException:
        return True
    if not intent:
        return False
    return bool(intent.get('proposal')) or not re.search(r'\d|done|finish|complete|block|waiting|late', text, re.I)


def _action_json(action):
    return {'id': action.id, 'payload': json.loads(action.payload), 'status': action.status} if action else None


# Who answered, by the first step of the turn; the web chat shows it. Every other step belongs to a check-in.
ANSWERED_BY = dict.fromkeys(('manager_chat', 'status_report', 'knowledge', 'knowledge_answer', 'talent'), 'Briefing agent') \
    | dict.fromkeys(('guide', 'guardrail'), 'Assistant guide')


def _finish(db, employee, text, reply, request_id, fingerprint, *, actions=(), auto_applied=False, mode='offline', steps=('checkin',)):
    reply = sanitize(reply) or 'Thanks.'
    agent = ANSWERED_BY.get(steps[0], AGENT)
    db.add_all([Conversation(employee_id=employee.id, role='user', message=text),
                Conversation(employee_id=employee.id, role='assistant', message=reply, agent=agent)])
    response = {'reply': reply, 'mode': mode, 'auto_applied': auto_applied, 'agent': agent, 'steps': list(steps),
                'action': _action_json(actions[0]) if actions else None, 'actions': [_action_json(a) for a in actions]}
    db.add(MessageReceipt(employee_id=employee.id, request_id=request_id, fingerprint=fingerprint, response_json=json.dumps(response)))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        from backend.app.services.assistant import receipt_response
        receipt = db.scalar(select(MessageReceipt).where(MessageReceipt.employee_id == employee.id, MessageReceipt.request_id == request_id))
        if not receipt:
            raise
        return receipt_response(db, receipt, fingerprint)
    return response


def _command(db, employee, cmd) -> str | None:
    from backend.app.services import chat_layouts
    if (reply := chat_layouts.command(employee.id, cmd)) is not None:
        return reply
    if cmd == 'pause':
        employee.checkins_paused_until = org_now().date() + timedelta(days=1)
        return 'Paused. I\'ll check in again tomorrow. Say `resume` to turn check-ins back on.'
    if cmd == 'resume':
        employee.checkins_paused_until = None
        if not employee.proactive_checkins:
            return 'Daily check-ins are off in your Settings. Turn on "Daily check-ins" there to get them again.'
        return 'Check-ins are back on.'
    if cmd == 'undo':
        return checkin_reply.undo(db, employee)
    if cmd == 'help':
        return HELP
    return None


def _owned_active(db, employee, limit=5):
    works = list(db.scalars(select(WorkItem).join(Project).where(Project.archived.is_(False), WorkItem.owner_id == employee.id,
                                                                  WorkItem.status.in_(ACTIVE)).order_by(WorkItem.id)))
    works.sort(key=lambda w: ((c := latest_commitment(db, w.id)) and c.due_date or today(), w.id))
    return works[:limit]


def _ask_for_file_target(db, employee, refs, text) -> str | None:
    """A file (or a bare link) in Chat with no check-in open: ask which commitment it is for."""
    works = _owned_active(db, employee)
    if not works:
        return None
    items = [{'n': i + 1, 'work_item_id': w.id, 'dependency_id': None} for i, w in enumerate(works)]
    pending = {'answered': [i['n'] for i in items], 'action_ids': [], 'question': {'ambiguity': 'which_item_for_file', 'n': None, 'asked': True},
               'queue': [], 'files': [{k: v for k, v in r.items() if k != 'start'} for r in refs], 'note': (text or '')[:300],
               'type': 'clarify', 'ambiguity': 'which_item_for_file', 'n': None}
    check_in = CheckIn(employee_id=employee.id, kind='file', period=now().strftime('%Y%m%d%H%M%S%f')[:20], items_json=json.dumps(items),
                       status='Clarifying', clarify_rounds=1, pending_json=json.dumps(pending), expires_at=now() + timedelta(hours=FILE_QUESTION_HOURS),
                       last_message_at=now())
    db.add(check_in)
    db.flush()
    lines = '\n'.join(f'{i["n"]}. `{short_title(_md(db.get(WorkItem, i["work_item_id"]).title))}`' for i in items)
    return f'Which of your commitments is this for? Reply with its number:\n\n{lines}'


def _file_answer(db, check_in, text) -> str | None:
    """The answer to "which commitment is this file for?": its number, or its name (small typos allowed)."""
    items = json.loads(check_in.items_json or '[]')
    number = checkin_reply.NUMBER_ONLY.match(text or '')
    if number:
        return text if any(i['n'] == int(number[1]) for i in items) else None
    works = {i['n']: db.get(WorkItem, i['work_item_id']) for i in items}
    match = checkin_reply.match_title([w for w in works.values() if w], text)
    return str(next(n for n, w in works.items() if w is match)) if match else None


def _with_prefix(db, employee, request_id, result, prefix) -> dict:
    """converse() has stored its turn; put the attachment line in front of its reply wherever it was kept."""
    result = dict(result)
    result['reply'] = sanitize(prefix + '\n\n' + (result.get('reply') or ''))
    row = db.scalar(select(Conversation).where(Conversation.employee_id == employee.id, Conversation.role == 'assistant')
                    .order_by(Conversation.id.desc()))
    if row:
        row.message = result['reply']
    receipt = db.scalar(select(MessageReceipt).where(MessageReceipt.employee_id == employee.id, MessageReceipt.request_id == request_id))
    if receipt:
        stored = json.loads(receipt.response_json)
        stored['reply'] = result['reply']
        receipt.response_json = json.dumps(stored)
    db.commit()
    return result


async def handle_inbound(db, employee, text, channel, request_id=None, *, work_id=None, recipient_ids=None,
                         chat_attachments=None, chat_message='', reply_to: dict | None = None) -> dict:
    """Every message from a person, from Google Chat or the in-app chat, goes through here first.
    Returns {'reply': str (markdown subset), 'action': ...} in the same shape converse() returns.
    With LangSmith tracing on, each call is one `chat_turn` trace in the person's thread (core/tracing.py)."""
    from backend.app.services.talent import chat as talent_chat
    with talent_chat.tracing_for(text, chat_attachments):  # a pasted or attached project document is not traced
        return await _chat_turn(db, employee, text, channel, request_id, work_id=work_id, recipient_ids=recipient_ids,
                                chat_attachments=chat_attachments, chat_message=chat_message, reply_to=reply_to,
                                langsmith_extra={'metadata': tracing.person(employee) | {'channel': channel}, 'tags': [channel]})


def _turn_inputs(inputs: dict) -> dict:
    """What LangSmith records about a message: never the session, the ORM employee or raw Chat payloads."""
    attachments = [a for a in (inputs.get('chat_attachments') or []) if isinstance(a, dict)]
    return {'text': inputs.get('text'), 'channel': inputs.get('channel'), 'request_id': inputs.get('request_id'),
            'work_id': inputs.get('work_id'), 'recipient_ids': inputs.get('recipient_ids'),
            'attachments': [a.get('contentName') or a.get('name') or 'file' for a in attachments]}


def _turn_outputs(outputs: dict) -> dict:
    keep = ('reply', 'agent', 'steps', 'mode', 'auto_applied', 'action', 'duplicate')
    return {k: outputs[k] for k in keep if k in (outputs or {})}


@tracing.traceable(name='chat_turn', process_inputs=_turn_inputs, process_outputs=_turn_outputs)
async def _chat_turn(db, employee, text, channel, request_id=None, *, work_id=None, recipient_ids=None,
                     chat_attachments=None, chat_message='', reply_to: dict | None = None) -> dict:
    from backend.app.services.assistant import converse, receipt_response
    text = (text or '').strip()[:4000]
    chat_attachments = [a for a in (chat_attachments or []) if isinstance(a, dict)]
    request_id = request_id or str(uuid.uuid4())
    fingerprint = _fingerprint(text, work_id, recipient_ids)
    receipt = db.scalar(select(MessageReceipt).where(MessageReceipt.employee_id == employee.id, MessageReceipt.request_id == request_id))
    if receipt:
        return receipt_response(db, receipt, fingerprint)
    shown_text = text
    text = tracing.span('expand_references', references.expand)(db, employee, text)  # "#190" / "#ARI" -> the full task or project name
    shown = shown_text or ('Sent ' + ', '.join(f['name'] for f in files.chat_files(chat_attachments)) if chat_attachments else '')

    # 1. Commands.
    cmd = text.lower().strip(' .!')
    if not recipient_ids and (reply := tracing.span('command', _command)(db, employee, cmd)) is not None:
        return _finish(db, employee, shown, reply, request_id, fingerprint, steps=('command',))

    # 1. An explicit reply to a message the bot sent (a ping, an update request, a check-in): only these answer it.
    if reply_to and not recipient_ids:
        answered = await _explicit_reply(db, employee, reply_to, shown_text or text, text, channel, chat_attachments, chat_message)
        if answered:
            return _finish(db, employee, shown, answered['reply'], request_id, fingerprint, actions=answered.get('actions', ()),
                           auto_applied=answered.get('auto_applied', False), mode=answered.get('mode', 'offline'), steps=('reply',))

    # 1a/1b. Records answers: projects, deadlines, pings, the brief, reminders, status reports (no AI writes).
    #    With a model configured it decides what the message asks for (services/intent.py); a word like "status"
    #    alone no longer picks the answer. Without one, the keyword handlers read the message as before.
    command, offline = None, False
    from backend.app.services import intent
    from backend.app.services.talent import chat as talent_chat
    if not recipient_ids and not chat_attachments and not work_id and text:
        # The answer to a "which one?" question ("singh") completes the earlier message; it is not a new request for the router.
        command = manager_chat.resolve_choice(employee.id, text) or talent_chat.exact(db, employee, text)
        if not command:
            routed = await tracing.span('intent_route', intent.route)(db, employee, talent_chat.for_router(text))
            offline = routed is intent.OFFLINE
            command = text if offline else routed.command
    elif not recipient_ids and not work_id and talent_chat.may_match_file(db, employee, text, chat_attachments):
        # "Find people for this project" sent with its document; any other words leave the file to the steps below.
        command = talent_chat.exact(db, employee, text)
        if not command:
            routed = await tracing.span('intent_route', intent.route)(db, employee, talent_chat.for_router(text))
            offline = routed is intent.OFFLINE
            command = text if offline else routed.command
        command = command if talent_chat.is_match(command) else None
    if command and not offline and command.lower().startswith('ask knowledge'):
        # A question about what was said or decided in group chats, or past work over time: the knowledge base answers
        # from what this person may see. When nothing recorded answers it, the assistant below does (never a keyword handler).
        from backend.app.services.knowledge import answer as knowledge_answer
        if perms.allows(db, employee, 'knowledge', 'view'):
            found = await knowledge_answer.in_dm(db, employee, shown_text or text, fallthrough=True)
            if found:
                response = _finish(db, employee, shown, found['reply'], request_id, fingerprint, steps=('knowledge_answer',))
                return response | ({'chat_message': found['chat']} if found.get('chat') else {})
        command = None
    if command:
        talent = await talent_chat.handle(db, employee, command, shown_text, chat_attachments, channel, offline)
        if talent:  # the history keeps a neutral line; scores and project needs are only in the card
            response = _finish(db, employee, talent['asked'] or shown, talent['note'], request_id, fingerprint, steps=('talent',))
            return response | ({'chat_message': talent['chat']} if talent['chat'] else {})
        from backend.app.services.knowledge import chat as knowledge_chat
        recorded = knowledge_chat.handle_dm(db, employee, command, offline)
        if recorded:  # which group spaces are recorded; the card carries the names
            response = _finish(db, employee, shown, recorded['reply'], request_id, fingerprint, steps=('knowledge',))
            return response | ({'chat_message': recorded['chat']} if recorded['chat'] else {})
        answer = tracing.span('manager_chat', manager_chat.handle)(db, employee, command, confirming=newest_check_in(db, employee, ('Confirming',)) is not None)
        if answer:
            response = _finish(db, employee, shown, answer['reply'], request_id, fingerprint, steps=('manager_chat',))
            return response | ({'chat_message': answer['chat']} if answer.get('chat') else {}) | {'command': command}
        sections = tracing.span('status_report', status_report.report)(db, employee, manager_chat.normalize(command))
        if sections:
            response = _finish(db, employee, shown, status_report.to_markdown(sections), request_id, fingerprint, steps=('status_report',))
            return response | {'report': sections, 'command': command}

    # 2. A pending confirmation: yes applies, no dismisses, anything else is read again.
    confirming = newest_check_in(db, employee, ('Confirming',))
    if confirming and not recipient_ids and not chat_attachments and (YES.match(text) or NO.match(text)):
        reply = tracing.span('checkin_confirmation', checkin_reply.resolve_confirmation)(db, employee, confirming, bool(YES.match(text)))
        return _finish(db, employee, shown, reply, request_id, fingerprint, steps=('checkin', 'confirmation'))

    # 3. The answer to a question the bot just asked inside a check-in it was replied to (Clarifying, Confirming).
    #    A check-in nobody has replied to yet (Open) is answered only by an explicit reply (step 1).
    #    A pending "which commitment is this file for?" is answered by a number or by naming the commitment.
    #    Anything else leaves that question open (the file is not dropped; it expires with the question) and moves on.
    check_in = newest_check_in(db, employee, ASKED_STATES)
    if check_in and check_in.kind == 'file':
        answer = _file_answer(db, check_in, text)
        if answer:
            result = await tracing.span('checkin_reply', checkin_reply.handle)(db, employee, check_in, answer, channel=channel, chat_attachments=chat_attachments,
                                                chat_message=chat_message)
            return _finish(db, employee, shown, result['reply'], request_id, fingerprint, actions=result['actions'],
                           auto_applied=result['auto_applied'], mode=result['mode'])
        check_in = newest_check_in(db, employee, ASKED_STATES, skip_kind='file')
    selected_elsewhere = False
    if check_in and work_id:
        selected_elsewhere = work_id not in {i['work_item_id'] for i in json.loads(check_in.items_json or '[]')}
    if check_in and not recipient_ids and not selected_elsewhere and (chat_attachments or text) and not looks_like_question(text) \
            and not _is_new_command(db, employee, text):
        result = await tracing.span('checkin_reply', checkin_reply.handle)(db, employee, check_in, text, channel=channel, chat_attachments=chat_attachments,
                                            chat_message=chat_message)
        if not result.get('handoff'):
            return _finish(db, employee, shown, result['reply'], request_id, fingerprint, actions=result['actions'],
                           auto_applied=result['auto_applied'], mode=result['mode'])

    # 4. The normal assistant. Files and links still find their commitment.
    refs = files.chat_files(chat_attachments) + files.links_in(text)
    if refs and channel == 'in_app' and work_id:
        work = db.get(WorkItem, work_id)
        if work and work.owner_id == employee.id:
            files.capture(db, employee, refs=refs, work_item_ids=[work.id], note=text, channel=channel)
    elif refs and channel == 'google_chat':
        bare = len(files.URL.sub('', text).strip()) < 3
        if chat_attachments or bare:
            # The words sent with the file may name the commitment ("media testing screenshot"): attach it there.
            target = checkin_reply.match_title(_owned_active(db, employee, limit=50), text) if text else None
            if target:
                files.capture(db, employee, refs=refs, chat_message=chat_message, work_item_ids=[target.id], note=text, channel=channel)
                db.commit()
                attached = f'Attached to `{short_title(_md(target.title))}`: ' + ', '.join(r['name'] for r in refs)
                if bare:
                    return _finish(db, employee, shown, attached, request_id, fingerprint, steps=('attachments',))
                return _with_prefix(db, employee, request_id, await converse(db, employee, text, work_id, request_id, recipient_ids), attached)
            question = _ask_for_file_target(db, employee, refs, text)
            if question:
                return _finish(db, employee, shown, question, request_id, fingerprint, steps=('attachments',))
    if not text:
        return _finish(db, employee, shown, HELP, request_id, fingerprint, steps=('guide',))
    # Guardrails: off-topic, prompt injection and the per-person rate limit are refused before the AI is called.
    from backend.app.services import guardrails
    from backend.app.services.assistant import known_names
    refusal = tracing.span('guardrails', guardrails.check_input)(employee, text, known_names(db, employee))
    if refusal:
        return _finish(db, employee, shown, refusal, request_id, fingerprint, steps=('guardrail',))
    return await converse(db, employee, text, work_id, request_id, recipient_ids)


# ---- Admin preview -------------------------------------------------------------------------------------

def preview(db, day) -> list[dict]:
    """Check-ins composed for one org-local day (daily ones by period, others by creation date)."""
    start = to_utc(datetime.combine(day, time(0, 0), tzinfo=ZoneInfo(config.ORG_TIMEZONE)))
    rows = list(db.scalars(select(CheckIn).where((CheckIn.period == day.isoformat()) |
                                                 ((CheckIn.kind != 'daily') & (CheckIn.created_at >= start) & (CheckIn.created_at < start + timedelta(days=1))))
                           .order_by(CheckIn.id)))
    from backend.app.models import OutboxMessage
    out = []
    for ci in rows:
        person = db.get(Employee, ci.employee_id)
        outbox = db.scalar(select(OutboxMessage).where(OutboxMessage.check_in_id == ci.id).order_by(OutboxMessage.id.desc()))
        items = json.loads(ci.items_json or '[]')
        out.append({'id': ci.id, 'employee_id': ci.employee_id, 'employee_name': person.name if person else 'Former teammate',
                    'kind': ci.kind, 'status': ci.status, 'period': ci.period, 'clarify_rounds': ci.clarify_rounds,
                    'items': [{'n': i['n'], 'work_item_id': i['work_item_id'], 'title': checkin_reply.item_title(db, i)} for i in items],
                    'message': ci.message, 'chat_delivery': outbox.status if outbox else 'Not linked',
                    'created_at': ci.created_at.isoformat() + 'Z', 'expires_at': ci.expires_at.isoformat() + 'Z'})
    return out
