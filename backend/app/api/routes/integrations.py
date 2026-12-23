"""Google Chat app endpoint and per-person connection status.

Google Chat calls POST /api/integrations/google-chat/events for every interaction.
Supports the classic Chat app event format and the Workspace add-on format.
Private work is only discussed in direct messages, never in shared spaces.
"""
import asyncio
import hashlib
import json
import logging
import os
import time
import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.app.channels import google_chat
from backend.app.core.config import app_link
from backend.app.core.security import current_user, email_allowed, find_employee_by_email
from backend.app.db.session import get_db
from backend.app.models import ChatLink, Employee, MessageReceipt
from backend.app.services.formatting import has_status, to_chat_html, to_google_chat, to_plain
from backend.app.services.proactive import handle_inbound
from backend.app.services import voice

router = APIRouter()
log = logging.getLogger('teampulse.google_chat')

from backend.app.services.proactive import HELP

# Google Chat discards webhook replies after 30 seconds. Post slow answers in the DM instead.
REPLY_SECONDS = float(os.getenv('GOOGLE_CHAT_REPLY_SECONDS', '25'))
STILL_WORKING = 'Still working on that. I’ll send the answer here in a moment.'
_late_answers: set[asyncio.Task] = set()


def _normalize(event: dict) -> tuple[str, dict, dict, dict, bool]:
    """(type, user, space, message, addon) for both event formats."""
    if 'chat' in event:  # Workspace add-on
        chat = event['chat']
        user = chat.get('user', {})
        if 'messagePayload' in chat:
            p = chat['messagePayload']
            return 'MESSAGE', user, p.get('space', {}), p.get('message', {}), True
        if 'addedToSpacePayload' in chat:
            return 'ADDED_TO_SPACE', user, chat['addedToSpacePayload'].get('space', {}), {}, True
        if 'removedFromSpacePayload' in chat:
            return 'REMOVED_FROM_SPACE', user, chat['removedFromSpacePayload'].get('space', {}), {}, True
        if 'buttonClickedPayload' in chat:
            p = chat['buttonClickedPayload']
            return 'CARD_CLICKED', user, p.get('space', {}), p.get('message', {}), True
        return 'OTHER', user, {}, {}, True
    return event.get('type', 'OTHER'), event.get('user', {}), event.get('space', {}), event.get('message', {}), False


def _reply(text: str | None, addon: bool) -> dict:
    if text is None:
        return {}
    if has_status(text):
        # Lists of work with statuses go in a card so the statuses can be colored; everything else stays plain text.
        message = {'fallbackText': to_plain(text)[:500],
                   'cardsV2': [{'cardId': 'reply', 'card': {'sections': [{'widgets': [{'textParagraph': {'text': to_chat_html(text, calm=True)}}]}]}}]}
    else:
        message = {'text': to_google_chat(text)}
    if addon:
        return {'hostAppDataAction': {'chatDataAction': {'createMessageAction': {'message': message}}}}
    return message


def _report_reply(sections: list[dict], addon: bool) -> dict:
    """A status report as a card: a section per heading, long sections collapse after the first two groups."""
    from backend.app.services.chat_style import plain
    from backend.app.services.status_report import to_markdown
    from backend.app.services.work import today
    card_sections = []
    for section in sections:
        groups, current = [], []
        for line in section['lines'] + ['']:
            if line.strip():
                current.append(line)
            if current and (not line.strip() or len(current) >= 6):  # chunks of 6 lines, so long lists collapse
                groups.append(current)
                current = []
        widgets = [{'textParagraph': {'text': to_chat_html('\n'.join(g), calm=True)}} for g in groups] or [{'textParagraph': {'text': 'Nothing here.'}}]
        item = {'header': plain(section['header']), 'widgets': widgets}
        if len(widgets) > 2:
            item |= {'collapsible': True, 'uncollapsibleWidgetsCount': 2}
        card_sections.append(item)
    d = today()
    message = {'fallbackText': to_plain(to_markdown(sections))[:500], 'cardsV2': [{'cardId': 'status', 'card': {
        'header': {'title': 'TeamPulse status', 'subtitle': f'{d.strftime("%A")} {d.day} {d.strftime("%b")}'},
        'sections': card_sections}}]}
    if addon:
        return {'hostAppDataAction': {'chatDataAction': {'createMessageAction': {'message': message}}}}
    return message


def _click_params(event: dict) -> dict:
    """Button parameters for both event formats, as {key: value}."""
    params = (event.get('commonEventObject') or event.get('common') or {}).get('parameters') or {}
    if not params:
        params = {p.get('key'): p.get('value') for p in (event.get('action') or {}).get('parameters') or [] if isinstance(p, dict)}
    return {str(k): str(v) for k, v in params.items()}


def _button(label: str, decision: str, action_id: int, addon: bool, filled: bool = False) -> dict:
    # Add-ons call the endpoint URL; classic Chat apps get a function name back in the event.
    button = {'text': label, 'onClick': {'action': {
        'function': google_chat.GOOGLE_CHAT_ENDPOINT if addon else 'tp_decide',
        'parameters': [{'key': 'decision', 'value': decision}, {'key': 'action_id', 'value': str(action_id)}],
    }}}
    if filled:
        button['type'] = 'FILLED'
    return button


def _draft_reply(text: str, action_id: int, addon: bool) -> dict:
    """The assistant's reply plus a card with Confirm / Cancel, so nobody has to open the website."""
    buttons = [_button('Confirm', 'approve', action_id, addon, filled=True), _button('Cancel', 'reject', action_id, addon)]
    link = app_link('/chat')
    if link:
        buttons.append({'text': 'Review in TeamPulse', 'onClick': {'openLink': {'url': link}}})
    card = {'cardId': f'draft-{action_id}', 'card': {'sections': [{'widgets': [
        {'textParagraph': {'text': '<i>This is a draft. Nothing changes until you confirm.</i>'}},
        {'buttonList': {'buttons': buttons}},
    ]}]}}
    message = {'text': to_google_chat(text), 'cardsV2': [card]}
    if addon:
        return {'hostAppDataAction': {'chatDataAction': {'createMessageAction': {'message': message}}}}
    return message


def _update_clicked(original: str, outcome: str, addon: bool) -> dict:
    """Replace the clicked card with the outcome, so the buttons can't be pressed again."""
    message = {'text': f'{original}\n\n{outcome}'.strip(), 'cardsV2': []}
    if addon:
        return {'hostAppDataAction': {'chatDataAction': {'updateMessageAction': {'message': message}}}}
    return {'actionResponse': {'type': 'UPDATE_MESSAGE'}, **message}


_OUTCOME = {
    'Approved': '✅ *Confirmed.*', 'Rejected': '✖️ *Cancelled.* Nothing was changed.',
    'Dismissed': 'This draft expired, so nothing was changed.', 'Processing': 'Already being applied.',
}


def _send(message: dict, addon: bool, new: bool = True) -> dict:
    """A message as the response to an event: posted as a new message (or replacing the clicked one)."""
    if addon:
        key = 'createMessageAction' if new else 'updateMessageAction'
        return {'hostAppDataAction': {'chatDataAction': {key: {'message': message}}}}
    return {'actionResponse': {'type': 'NEW_MESSAGE' if new else 'UPDATE_MESSAGE'}, **message}


def _with_project_buttons(db: Session, employee: Employee, text: str, response: dict) -> dict:
    """Status of one project: add Ping / Overdue only / People buttons under the card."""
    from backend.app.services import manager_chat, references, status_report
    from backend.app.services.work import visible_projects
    project = status_report._project_named(visible_projects(db, employee), references.expand(db, employee, text))
    buttons = manager_chat.project_buttons(employee, project) if project else None
    inner = response.get('hostAppDataAction', {}).get('chatDataAction', {}).get('createMessageAction', {}).get('message', response)
    if buttons and inner.get('cardsV2'):
        inner['cardsV2'][0]['card']['sections'].append(buttons)
    return response


def _layout_reply(db: Session, employee: Employee, text: str, addon: bool) -> dict | None:
    """The status report in the person's chosen layout (`layout <name>`); None keeps the classic card."""
    from backend.app.services import chat_layouts, references, status_report
    layout = chat_layouts.current(employee.id)
    if layout == 'classic':
        return None
    data = status_report.structured(db, employee, references.expand(db, employee, text))
    if not data:
        return None
    message = chat_layouts.RENDER[layout](data, google_chat.GOOGLE_CHAT_ENDPOINT if addon else None)
    return {'hostAppDataAction': {'chatDataAction': {'createMessageAction': {'message': message}}}} if addon else message


def _person_card(db: Session, employee: Employee, person_id: str, addon: bool) -> dict:
    """Open button on the people layout: that person's tasks (only work the viewer can already see)."""
    from backend.app.services import chat_layouts, status_report
    try:
        data = status_report.structured(db, employee, '', person_id=int(person_id))
    except ValueError:
        return _send({'text': 'That button is out of date.'}, addon)
    return _send(chat_layouts.rows(data), addon)


def _handle_click(db: Session, employee: Employee, event: dict, message: dict, addon: bool) -> dict:
    params = _click_params(event)
    from backend.app.services import manager_chat
    handled = manager_chat.click(db, employee, params)
    if handled:
        reply, replace = handled
        return _send(reply, addon, new=not replace)
    if params.get('op') == 'person':
        return _person_card(db, employee, params.get('person_id', ''), addon)
    original = message.get('text') or ''
    try:
        action_id = int(params.get('action_id', ''))
    except ValueError:
        return _update_clicked(original, 'That button is out of date.', addon)
    decision = params.get('decision')
    if decision not in ('approve', 'reject'):
        return _update_clicked(original, 'That button is out of date.', addon)
    from backend.app.services.assistant import decide_proposal
    try:
        result = decide_proposal(db, employee, action_id, decision == 'approve')
    except HTTPException as exc:
        db.rollback()
        return _update_clicked(original, str(exc.detail), addon)
    outcome = _OUTCOME.get(result['status'], f"Status: {result['status']}.")
    if not result['changed'] and result['status'] in ('Approved', 'Rejected'):
        outcome = 'Already ' + ('confirmed.' if result['status'] == 'Approved' else 'cancelled.')
    if result.get('note'):
        outcome += ' ' + result['note']
    return _update_clicked(original, outcome, addon)


def _employee(db: Session, user: dict) -> Employee | None:
    email = (user.get('email') or '').strip().lower()
    if not email or not email_allowed(email):
        return None
    person = find_employee_by_email(db, email)
    return person if person and person.active else None


def _not_registered(user: dict) -> str:
    email = user.get('email') or 'this Google account'
    where = f' at {app_link("/login")}' if app_link('/login') else ''
    return (f'I couldn’t find an active TeamPulse account for {email}. '
            f'Register with your work email{where}, then message me again.')


def _flush_outbox():
    """Runs after the response is sent: delivers what the event queued (a reply to a ping, the pings themselves)
    now instead of on the next minute tick."""
    from backend.app.db.session import SessionLocal
    try:
        with SessionLocal() as db:
            google_chat.process_outbox(db)
    except Exception:
        log.exception('Immediate Google Chat delivery failed; the workflow tick will retry.')


def _sync_knowledge():
    """After a recording decision: create or delete the space's subscription, then send the notices it queued."""
    from backend.app.db.session import SessionLocal
    from backend.app.services.knowledge import recording
    try:
        with SessionLocal() as db:
            recording.sync_subscriptions(db)
            google_chat.process_outbox(db)
    except Exception:
        log.exception('Knowledge base subscription sync failed; the workflow tick will retry.')


SPACE_STILL_WORKING = 'Looking into it. I’ll post the answer here in a moment.'


async def _space_within_deadline(db: Session, employee_id: int, space_name: str, answer, addon: bool, started: float, thread: str = '') -> dict:
    """Like _within_deadline, for a group space: a question can need the summarizer and the model, so a slow answer is
    posted in the question's thread when ready instead of being lost after Google's 30 seconds."""
    late = asyncio.Event()

    async def run() -> str:
        with Session(bind=db.get_bind(), expire_on_commit=False) as session:
            try:
                reply = await answer(session, session.get(Employee, employee_id))
            except Exception:
                if not late.is_set():
                    raise
                log.exception('Late answer in a group space failed.')
                session.rollback()
                reply = 'Sorry, I couldn’t finish answering that. Please ask again.'
            if late.is_set() and reply:
                google_chat.queue_space_message(session, space_name, reply, employee_id, thread)
                session.commit()
                await asyncio.to_thread(google_chat.process_outbox, session)
            return reply

    db.commit()  # The worker owns a separate session for its transaction.
    task = asyncio.create_task(run())
    await asyncio.wait({task}, timeout=max(0.0, REPLY_SECONDS - (time.monotonic() - started)))
    late.set()
    if task.done():
        return _reply(task.result(), addon)
    _late_answers.add(task)
    task.add_done_callback(_late_answers.discard)
    log.warning('Group space answer exceeded %.0fs; it will be posted in the space when ready.', REPLY_SECONDS)
    return _reply(SPACE_STILL_WORKING, addon)


async def _space_event(db: Session, kind: str, user: dict, space: dict, message: dict, addon: bool, started: float) -> dict:
    """A group space (never a DM): the app was added, or mentioned. Recording commands are answered here, and in a
    recorded space questions too, from what every member may see; private work stays in direct messages
    (services/knowledge/chat.py)."""
    from backend.app.services.knowledge import chat as kb_chat
    space_name, title = space.get('name', ''), space.get('displayName', '')
    if not space_name or kind == 'CARD_CLICKED':
        return _reply(kb_chat.PRIVATE, addon)
    if kind == 'ADDED_TO_SPACE':
        return _reply(kb_chat.added(db, space_name, title), addon)
    employee = _employee(db, user)
    if not employee:  # no email in a shared space
        return _reply('I couldn’t find an active TeamPulse account for you. Register with your work email, then mention me again.', addon)
    text = (message.get('argumentText') or message.get('text') or '').strip()
    if not text:
        return _reply(kb_chat.SPACE_HELP, addon)
    thread = (message.get('thread') or {}).get('name') or ''
    answer = lambda session, person: kb_chat.space_message(session, person, space_name, title, text, thread)
    if not google_chat.outbound_enabled():
        return _reply(await answer(db, employee), addon)  # no channel for a late reply
    return await _space_within_deadline(db, employee.id, space_name, answer, addon, started, thread)


@router.post('/api/integrations/google-chat/events', include_in_schema=False)
async def google_chat_events(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    started = time.monotonic()
    background.add_task(_flush_outbox)
    if not google_chat.inbound_enabled():
        raise HTTPException(404, 'Google Chat is not configured.')
    try:
        google_chat.verify_event(request.headers.get('Authorization', ''))
    except (jwt.PyJWTError, jwt.PyJWKClientError):
        raise HTTPException(401, 'Invalid Google Chat token.')
    try:
        event = await request.json()
    except ValueError:
        raise HTTPException(400, 'Invalid event.')
    kind, user, space, message, addon = _normalize(event)
    google_user, space_name = user.get('name', ''), space.get('name', '')
    dm = google_chat.is_direct_message(space)

    if kind == 'REMOVED_FROM_SPACE':
        if dm and google_user:
            google_chat.unlink(db, google_user)
            db.commit()
        elif not dm and space_name:
            from backend.app.services.knowledge import chat as kb_chat
            kb_chat.removed(db, space_name)
        return {}
    if kind not in ('ADDED_TO_SPACE', 'MESSAGE', 'CARD_CLICKED'):
        return {}
    if not dm:
        return await _space_event(db, kind, user, space, message, addon, started)
    employee = _employee(db, user)
    if not employee:
        return _reply(_not_registered(user), addon)
    if google_user and space_name:
        google_chat.link_employee(db, employee, google_user, space_name)
        db.commit()
    if kind == 'ADDED_TO_SPACE':
        return _reply(f'Connected to TeamPulse as {employee.name}. ' + HELP, addon)
    if kind == 'CARD_CLICKED':
        from backend.app.services.talent import chat as talent_chat
        from backend.app.services.knowledge import chat as kb_chat
        params = _click_params(event)
        if kb_chat.owns(params):  # recording a group space: approve, reject, stop
            reply, replace = kb_chat.click(db, employee, params, talent_chat.form_values(event))
            background.add_task(_sync_knowledge)  # start (or end) the Google subscription now, not on the next tick
            return _send(reply, addon, new=not replace)
        if talent_chat.owns(params):  # may run the scoring model, so it can answer late like a message
            async def clicked(session, person):
                reply, replace = await talent_chat.click(session, person, params, talent_chat.form_values(event))
                return _send(reply, addon, new=not replace)
            if not google_chat.outbound_enabled():
                return await clicked(db, employee)
            return await _within_deadline(db, employee.id, clicked, addon, started)
        return _handle_click(db, employee, event, message, addon)

    text = (message.get('argumentText') or message.get('text') or '').strip()
    attachments = [a for a in (message.get('attachment') or []) if isinstance(a, dict)]
    if attachments:
        # Structure only, for verifying the real event shape (plan 9.1): field names, source and type.
        # Never URLs, file names or message text.
        log.info('Chat message with %s attachment(s): %s', len(attachments),
                 [{'fields': sorted(a), 'source': a.get('source'), 'type': str(a.get('contentType', ''))[:60]} for a in attachments])
    if not text and not attachments:
        return _reply(HELP, addon)
    if text.lower() in ('hi', 'hello', 'start'):
        return _reply(HELP, addon)

    # Google retries deliveries; the message name makes each one count once.
    request_id = ('gchat:' + (message.get('name') or hashlib.sha256((text + json.dumps(attachments, sort_keys=True)).encode()).hexdigest()))[:120]
    receipt = db.scalar(select(MessageReceipt).where(MessageReceipt.employee_id == employee.id, MessageReceipt.request_id == request_id))
    if receipt:
        return _reply(json.loads(receipt.response_json).get('reply', ''), addon)

    # A voice note becomes text first; from here on it is handled exactly like a typed message.
    heard = ''
    notes = voice.voice_notes(attachments)
    if notes:
        attachments = [a for a in attachments if a not in notes]  # the audio itself is not kept
        if not voice.enabled():
            return _reply('Voice notes need speech-to-text, which is not set up for this workspace yet. Please type your update.', addon)
        try:
            heard = await voice.transcribe(notes[0])
        except Exception as exc:  # the provider, the download or the time limit; never log the audio or the words
            log.warning('Voice note could not be transcribed (%s).', type(exc).__name__)
            return _reply('I couldn\'t make out that voice note. Please try again, or type it.', addon)
        if not heard:
            return _reply('I couldn\'t hear any words in that voice note. Please try again, or type it.', addon)
        text = f'{text}\n{heard}'.strip() if text else heard

    answer = lambda session, person: _answer(session, person, text, request_id, attachments, message, addon, heard)
    if not google_chat.outbound_enabled():
        return await answer(db, employee)  # There is no channel for a late reply.
    return await _within_deadline(db, employee.id, answer, addon, started)


async def _within_deadline(db: Session, employee_id: int, answer, addon: bool, started: float) -> dict:
    """Return before Google's deadline; deliver a completed slow response as a DM message."""
    late = asyncio.Event()

    async def run() -> dict:
        with Session(bind=db.get_bind(), expire_on_commit=False) as session:
            try:
                response = await answer(session, session.get(Employee, employee_id))
            except Exception:
                if not late.is_set():
                    raise
                log.exception('Late Google Chat answer failed.')
                session.rollback()
                response = _reply('Sorry, I couldn’t finish answering that. Please send it again.', addon)
            if late.is_set():
                body = _message_of(response)
                if body:
                    google_chat.queue_card(session, employee_id, body)
                    session.commit()
                    await asyncio.to_thread(google_chat.process_outbox, session)
            return response

    db.commit()  # The worker owns a separate session for its transaction.
    task = asyncio.create_task(run())
    await asyncio.wait({task}, timeout=max(0.0, REPLY_SECONDS - (time.monotonic() - started)))
    late.set()
    if task.done():
        return task.result()
    _late_answers.add(task)
    task.add_done_callback(_late_answers.discard)
    log.warning('Google Chat answer for employee %s exceeded %.0fs; it will be posted when ready.', employee_id, REPLY_SECONDS)
    return _reply(STILL_WORKING, addon)


def _message_of(response: dict) -> dict:
    """Extract the Chat message from either classic Chat or add-on event response formats."""
    action = response.get('hostAppDataAction', {}).get('chatDataAction', {})
    message = (action.get('createMessageAction') or action.get('updateMessageAction') or {}).get('message', response)
    return {key: value for key, value in message.items() if key != 'actionResponse'}


async def _answer(db: Session, employee: Employee, text: str, request_id: str, attachments: list, message: dict,
                  addon: bool, heard: str) -> dict:
    # Commands, a pending yes/no, a reply to a check-in or manager request, else the assistant (plan 6).
    # Only a reply to the bot's message (Quote in reply, or a reply in its thread) answers a ping or a check-in.
    from backend.app.services.proactive import reply_target
    quoted = (message.get('quotedMessageMetadata') or {}).get('name') or ''
    thread = (message.get('thread') or {}).get('name') or '' if message.get('threadReply') else ''
    reply_to = reply_target(db, employee, quoted, thread)
    try:
        result = await handle_inbound(db, employee, text[:4000], 'google_chat', request_id,
                                      chat_attachments=attachments, chat_message=message.get('name') or '', reply_to=reply_to)
    except HTTPException as exc:
        db.rollback()
        return _reply(f'{exc.detail}', addon)
    if result.get('chat_message'):
        message = result['chat_message']
        return {'hostAppDataAction': {'chatDataAction': {'createMessageAction': {'message': message}}}} if addon else message
    if result.get('report'):
        asked = result.get('command') or text  # what the router read the message as, e.g. "status of Atlas Retail"
        custom = _layout_reply(db, employee, asked, addon)
        return _with_project_buttons(db, employee, asked, custom or _report_reply(result['report'], addon))
    answer = result.get('reply', '')
    action = result.get('action')
    if heard:  # show what was heard, so a misheard word is easy to spot (and `undo` covers it)
        answer = f'Heard: "{heard[:500]}"\n\n{answer}'
    if action and action.get('status') == 'Proposed' and result.get('agent') != 'Check-in agent':
        return _draft_reply(answer, action['id'], addon)
    return _reply(answer, addon)


@router.get('/api/integrations/google-chat')
def google_chat_status(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    link = db.get(ChatLink, user.id)
    return google_chat.status() | {'connected': bool(link), 'connected_at': link.linked_at.isoformat() + 'Z' if link else None}


@router.post('/api/integrations/google-chat/disconnect')
def google_chat_disconnect(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    link = db.get(ChatLink, user.id)
    if link:
        db.delete(link)
        db.commit()
    return google_chat.status() | {'connected': False, 'connected_at': None}
