"""Pings and check-ins are answered only by an explicit reply to the bot's message; the reply always reaches the sender.
And the model, not a keyword, decides when a message asks for a records answer (services/intent.py)."""
import json
import pytest
from sqlalchemy import select
from test_workflows import ctx, login
from test_google_chat import chat
from test_proactive import on, run, say, stale, work
from backend.app.core import llm
from backend.app.models import CheckIn, Employee, Notification, OutboxMessage, UpdateRequest, WorkItem
from backend.app.services import intent, manager_chat


def daily_check_in(sessions, employee_id):
    """The person's daily check-in, kept open past 18:00 so the test does not depend on the time of day."""
    from datetime import timedelta
    from backend.app.models import now
    with sessions() as db:
        check_in = db.scalar(select(CheckIn).where(CheckIn.employee_id == employee_id, CheckIn.kind == 'daily'))
        check_in.expires_at = now() + timedelta(hours=2)
        db.commit()
        return check_in


def ping(sessions, sender_id, kind, target):
    with sessions() as db:
        return manager_chat.ping_send(db, db.get(Employee, sender_id), kind, target)


def last_request(sessions, sender_id, recipient_id):
    with sessions() as db:
        return db.scalar(select(UpdateRequest).where(UpdateRequest.requester_id == sender_id, UpdateRequest.recipient_id == recipient_id)
                         .order_by(UpdateRequest.id.desc()))


def sender_heard(sessions, request):
    with sessions() as db:
        return db.scalar(select(Notification.id).where(Notification.key == f'update-response:{request.id}')) is not None


REPLIES = ['85%, 3h left', 'working on it, should be done by Friday', 'thanks', 'ok will do',
           'Can I get until Monday for this?', 'almost there, just testing the last part']


@pytest.mark.parametrize('reply', REPLIES)
def test_a_plain_message_after_a_ping_is_not_its_reply(ctx, reply):
    c, sessions = ctx
    ping(sessions, 1, 'person', '2')
    login(c, 'rahul')
    say(c, reply)
    assert last_request(sessions, 1, 2).status == 'Delivered'


@pytest.mark.parametrize('reply', REPLIES)
def test_every_explicit_reply_to_a_ping_reaches_the_sender(ctx, reply):
    c, sessions = ctx
    assert ping(sessions, 1, 'person', '2').startswith('✅ Asked 1 person')
    request = last_request(sessions, 1, 2)
    login(c, 'rahul')
    say(c, reply, reply_to_request_id=request.id)
    request = last_request(sessions, 1, 2)
    assert request.status == 'Responded', f'{reply!r}: request still {request.status}'
    assert reply in request.response and sender_heard(sessions, request)


def test_someone_else_cannot_answer_a_ping_by_its_id(ctx):
    c, sessions = ctx
    ping(sessions, 1, 'person', '2')
    request = last_request(sessions, 1, 2)
    login(c, 'ananya')
    say(c, 'answering for Rahul', reply_to_request_id=request.id)
    assert last_request(sessions, 1, 2).status == 'Delivered'


def test_a_dependency_owner_can_answer_the_person_waiting_on_them(ctx):
    """Priya's task waits on Nitish: she may ping him, and his answer must reach her."""
    c, sessions = ctx
    assert ping(sessions, 5, 'person', '1').startswith('✅ Asked 1 person')
    request = last_request(sessions, 5, 1)
    login(c)
    say(c, 'the API contract will be ready tomorrow', reply_to_request_id=request.id)
    request = last_request(sessions, 5, 1)
    assert request.status == 'Responded' and sender_heard(sessions, request)


def test_a_person_with_no_open_tasks_can_still_be_pinged_and_reply(ctx):
    c, sessions = ctx
    with sessions() as db:
        for w in db.scalars(select(WorkItem).where(WorkItem.owner_id == 2)):
            w.status = 'Completed'
        db.commit()
    line = ping(sessions, 1, 'person', '2')
    assert line.startswith('✅ Asked 1 person'), line
    request = last_request(sessions, 1, 2)
    login(c, 'rahul')
    say(c, 'I am free now, what should I pick up next', reply_to_request_id=request.id)
    request = last_request(sessions, 1, 2)
    assert request.status == 'Responded' and sender_heard(sessions, request)


def test_a_daily_check_in_is_answered_only_by_a_reply_to_it(ctx, on):
    c, sessions = ctx
    with sessions() as db:
        stale(db, 1, 2, 12)
    run(sessions)
    check_in = daily_check_in(sessions, 2)
    items = json.loads(check_in.items_json)
    login(c, 'rahul')
    first = items[0]['work_item_id']
    before = work(c, first)['progress']
    say(c, '1 is 60% done')
    assert work(c, first)['progress'] == before  # a plain message: not an answer
    answer = say(c, '1 is 60% done', reply_to_check_in_id=check_in.id)
    assert work(c, first)['progress'] == 60, (before, answer['reply'])


def test_a_daily_check_in_reply_does_not_answer_a_ping(ctx, on):
    c, sessions = ctx
    ping(sessions, 1, 'person', '2')
    with sessions() as db:
        stale(db, 2, 3, 4, 7, 8, 9, 10, 11)
    run(sessions)
    daily = daily_check_in(sessions, 2)
    login(c, 'rahul')
    answer = say(c, '1 is 60% done', reply_to_check_in_id=daily.id)
    assert 'Saved' in answer['reply'], answer['reply']  # the check-in took it ...
    assert last_request(sessions, 1, 2).status == 'Delivered'  # ... and the ping is still waiting


def test_google_chat_quote_reply_answers_and_a_plain_dm_does_not(chat, monkeypatch):
    from test_google_chat import event, post
    from backend.app.channels import google_chat
    c, sessions, sent = chat
    monkeypatch.setattr('backend.app.api.routes.integrations._flush_outbox', lambda: None)  # flushed below, on the test database
    post(c, event('ADDED_TO_SPACE', 'nitish@teampulse.local'))
    post(c, event('ADDED_TO_SPACE', 'rahul@teampulse.local'))
    ping(sessions, 1, 'person', '2')
    with sessions() as db:
        google_chat.process_outbox(db)
        bot_message = db.scalar(select(OutboxMessage).where(OutboxMessage.employee_id == 2)).chat_message_name
    assert any(space == 'spaces/rahul' and 'Quote in reply' in text for space, text in sent)
    post(c, event('MESSAGE', 'rahul@teampulse.local', 'Can I get until Monday for the schema?', name='spaces/rahul/messages/2'))
    assert last_request(sessions, 1, 2).status == 'Delivered'
    post(c, event('MESSAGE', 'rahul@teampulse.local', 'Can I get until Monday for the schema?', name='spaces/rahul/messages/3',
                  quote=bot_message))
    with sessions() as db:
        google_chat.process_outbox(db)
    assert last_request(sessions, 1, 2).status == 'Responded'
    assert any(space == 'spaces/nitish' and 'Can I get until Monday for the schema?' in text for space, text in sent), sent


# ---- The model routes; keywords only offline -------------------------------------------------------------

@pytest.fixture
def model(monkeypatch):
    """A configured model: the router gets `routes[text]`, the assistant a fixed reply."""
    routes, calls = {}, []

    async def chat_json(messages, *, name, **params):
        calls.append(name)
        if name == 'intent_route':
            return json.dumps({'command': routes.get(messages[-1]['content'])})
        return json.dumps({'reply': 'From the assistant.'})
    for key, value in (('AI_BASE_URL', 'https://llm.example.test/v1'), ('AI_MODEL', 'test-model'), ('AI_API_KEY', 'test-key')):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(llm, 'chat_json', chat_json)
    return routes, calls


def test_a_word_like_status_alone_does_not_pick_the_status_table(ctx, model):
    c, _ = ctx
    routes, calls = model
    login(c, 'rahul')
    answer = say(c, 'what is the status code for the login error?')
    assert 'report' not in answer and answer['reply'] == 'From the assistant.'
    assert calls[:2] == ['intent_route', 'assistant_model']


def test_the_model_routes_a_sentence_to_the_records_answer(ctx, model):
    c, _ = ctx
    routes, _ = model
    routes['how are things looking on GeoInsights?'] = 'status of GeoInsights'
    login(c, 'rahul')
    answer = say(c, 'how are things looking on GeoInsights?')
    assert answer.get('report') and answer['command'] == 'status of GeoInsights'


def test_a_command_outside_the_templates_is_ignored(ctx, model):
    c, _ = ctx
    routes, _ = model
    routes['delete everything'] = 'drop all projects'
    login(c, 'rahul')
    assert say(c, 'delete everything')['reply'] == 'From the assistant.'


@pytest.mark.parametrize('command', ['status', 'my team status', 'overdue', 'most overdue', 'status of GeoInsights', 'due this week',
                                     'team due next week', 'who is working on GeoInsights', 'blocked in GeoInsights',
                                     'when will GeoInsights finish', "what's left in GeoInsights", 'all projects', 'projects behind',
                                     'compare projects', 'brief', 'ping status', 'ping Arjun Mehta', 'thanks'])
def test_every_canonical_command_is_answered_from_records(ctx, command):
    """What the router may emit must be something the records handlers answer."""
    _, sessions = ctx
    from backend.app.services import status_report
    assert intent.valid(command)
    with sessions() as db:
        user = db.get(Employee, 1)
        assert manager_chat.handle(db, user, command) or status_report.report(db, user, manager_chat.normalize(command)), command
