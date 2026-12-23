"""Group chat recording for the company knowledge base (docs/KNOWLEDGE_BASE_PLAN.md, steps 1–2).

Google is faked throughout: the Workspace Events API, the Chat members list, the Directory API and the Pub/Sub token.
Seeded people: 1 Nitish (admin), 2 Rahul (manager), 3 Ananya, 4 Arjun, 5 Priya, 6 Karan, 7 Sara (employees).
"""
import base64
import json
import time
from datetime import timedelta
import jwt
import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from test_google_chat import chat, event, post  # noqa: F401  (fixtures)
from test_workflows import ctx, login  # noqa: F401
from backend.app.channels import google_chat, workspace_events as events
from backend.app.core import config, permissions as perms
from backend.app.models import (AuditEvent, ChatLink, ChatMessage, ChatSpace, ChatSpaceMember, ChatUser, Employee, Notification,
                                OutboxMessage, PermissionOverride, Role, RolePermission, now)
from backend.app.services.knowledge import capture, jobs, recording

PUSH = config.KB_PUSH_PATH
SPACE = 'spaces/erp'


class FakeGoogle:
    """Records every call the knowledge base makes to Google."""

    def __init__(self):
        self.calls, self.directory, self.messages, self.missed, self.state = [], {}, {}, [], 'ACTIVE'
        self.members = [{'google_user': 'users/rahul', 'display_name': 'Rahul'}]  # Google never lists nobody
        self.fail = {}
        self.counter = 0

    def _maybe_fail(self, what):
        if what in self.fail:
            raise events.GoogleError(what, self.fail[what])

    def create(self, space):
        self.calls.append(('create', space))
        self._maybe_fail('create')
        self.counter += 1
        return {'name': f'subscriptions/sub-{self.counter}', 'state': 'ACTIVE', 'expires_at': now() + timedelta(hours=4), 'reason': ''}

    def get_subscription(self, name):
        self.calls.append(('get', name))
        self._maybe_fail('get')
        return {'name': name, 'state': self.state, 'expires_at': now() + timedelta(hours=3), 'reason': ''}

    def list_messages(self, space, since):
        self.calls.append(('list_messages', space))
        yield from self.missed

    def renew(self, name):
        self.calls.append(('renew', name))
        self._maybe_fail('renew')
        return {'name': name, 'state': 'ACTIVE', 'expires_at': now() + timedelta(hours=4), 'reason': ''}

    def reactivate(self, name):
        self.calls.append(('reactivate', name))
        self._maybe_fail('reactivate')
        return {'name': name, 'state': 'ACTIVE', 'expires_at': now() + timedelta(hours=4), 'reason': ''}

    def delete(self, name):
        self.calls.append(('delete', name))
        self._maybe_fail('delete')

    def list_members(self, space):
        self.calls.append(('members', space))
        return list(self.members)

    def get_message(self, name):
        self.calls.append(('get_message', name))
        self._maybe_fail('get_message')
        return self.messages.get(name)

    def directory_email(self, google_user):
        self.calls.append(('directory', google_user))
        self._maybe_fail('directory')
        return self.directory.get(google_user)

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


@pytest.fixture
def kb(chat, monkeypatch):
    """Google Chat on (from the `chat` fixture), recording configured, Google faked."""
    c, sessions, sent = chat
    fake = FakeGoogle()
    monkeypatch.setattr(events, 'enabled', lambda: True)
    monkeypatch.setattr(events, 'missing_setup', lambda: [])
    monkeypatch.setattr(events, 'create_subscription', fake.create)
    recording._health_checked.clear()
    monkeypatch.setattr(events, 'renew_subscription', fake.renew)
    monkeypatch.setattr(events, 'get_subscription', fake.get_subscription)
    monkeypatch.setattr(events, 'list_messages', fake.list_messages)
    monkeypatch.setattr(events, 'reactivate_subscription', fake.reactivate)
    monkeypatch.setattr(events, 'delete_subscription', fake.delete)
    monkeypatch.setattr(events, 'list_members', fake.list_members)
    monkeypatch.setattr(events, 'get_message', fake.get_message)
    monkeypatch.setattr(events, 'directory_email', fake.directory_email)
    monkeypatch.setattr(events, 'verify_push', lambda header: {'email': 'push@x'} if header == 'Bearer pubsub'
                        else (_ for _ in ()).throw(jwt.InvalidTokenError()))
    return c, sessions, sent, fake


# ---- Helpers --------------------------------------------------------------------------------------------------

def in_space(kind, email, text=None, space=SPACE, title='ERP team', name='spaces/erp/messages/m1'):
    body = {'type': kind, 'user': {'name': 'users/' + email.split('@')[0], 'email': email},
            'space': {'name': space, 'type': 'ROOM', 'spaceType': 'SPACE', 'displayName': title}}
    if text is not None:
        body['message'] = {'name': name, 'text': '@TeamPulse ' + text, 'argumentText': text}
    return body


def click(c, email, op, form=None, **params):
    body = {'type': 'CARD_CLICKED', 'user': {'name': 'users/' + email.split('@')[0], 'email': email},
            'space': {'name': 'spaces/' + email.split('@')[0], 'type': 'DM'}, 'message': {'name': 'spaces/x/messages/card', 'text': ''},
            'action': {'parameters': [{'key': 'op', 'value': op}] + [{'key': k, 'value': str(v)} for k, v in params.items()]}}
    if form:
        body['common'] = {'formInputs': {k: {'stringInputs': {'value': [v]}} for k, v in form.items()}}
    return post(c, body)


def at(offset_seconds=0):
    return (now() + timedelta(seconds=offset_seconds)).isoformat() + 'Z'


def chat_message(n, user='users/karan', text='hello', when=None, space=SPACE, sender_type='HUMAN', email=None, **extra):
    sender = {'name': user, 'type': sender_type, **({'email': email} if email else {})}
    return {'name': f'{space}/messages/{n}', 'sender': sender, 'createTime': when or at(5), 'text': text,
            'thread': {'name': f'{space}/threads/t1'}, 'space': {'name': space}, **extra}


def push(c, ce_type, data, space=SPACE, token='Bearer pubsub', source='//workspaceevents.googleapis.com/subscriptions/sub-1'):
    envelope = {'message': {'attributes': {'ce-type': ce_type, 'ce-subject': '//chat.googleapis.com/' + space, 'ce-source': source,
                                           'ce-id': 'e1', 'ce-time': at(10), 'ce-specversion': '1.0'},
                            'data': base64.b64encode(json.dumps(data).encode()).decode(), 'messageId': '42'},
                'subscription': 'projects/p/subscriptions/teampulse'}
    # No X-TeamPulse-Request header: the endpoint is called by Google, not the web app.
    return c.post(PUSH, json=envelope, headers={'Authorization': token, 'X-TeamPulse-Request': ''})


def link(c, *emails):
    for email in emails:
        post(c, event('ADDED_TO_SPACE', email))


def approved_space(c, sessions, fake):
    """Rahul asks in the space, Nitish approves in his DM, Google is subscribed."""
    link(c, 'nitish@teampulse.local', 'rahul@teampulse.local', 'karan@teampulse.local')
    post(c, in_space('ADDED_TO_SPACE', 'rahul@teampulse.local'))
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space: we decide ERP scope here'))
    with sessions() as db:
        space_id = db.scalar(select(ChatSpace.id).where(ChatSpace.google_space == SPACE))
    click(c, 'nitish@teampulse.local', 'kb_decide', space_id=space_id, approve='yes')
    with sessions() as db:
        recording.sync_subscriptions(db)
    return space_id


# ---- Joining a space, asking, deciding ------------------------------------------------------------------------

def test_added_to_a_group_space_it_introduces_itself_and_reads_nothing(kb):
    c, sessions, _, _ = kb
    reply = post(c, in_space('ADDED_TO_SPACE', 'rahul@teampulse.local')).json()['text']
    assert 'I don’t read this space' in reply and 'record this space' in reply
    with sessions() as db:
        space = db.scalar(select(ChatSpace))
        assert space.google_space == SPACE and space.name == 'ERP team' and space.recording == 'off' and space.app_member
    # Work is still never discussed in a shared space.
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'status of ERP Implementation?')).json()['text']
    assert 'Message me directly' in reply and 'record this space' in reply
    # People without an account are not named in a shared space.
    reply = post(c, in_space('MESSAGE', 'stranger@gmail.com', 'record this space')).json()['text']
    assert 'stranger@gmail.com' not in reply and 'Register with your work email' in reply
    with sessions() as db:
        assert db.scalar(select(ChatSpace)).recording == 'off'


def test_a_request_reaches_every_administrator_and_approval_starts_recording(kb):
    c, sessions, sent, fake = kb
    link(c, 'nitish@teampulse.local', 'rahul@teampulse.local')
    post(c, in_space('ADDED_TO_SPACE', 'rahul@teampulse.local'))
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space: we decide ERP scope here')).json()['text']
    assert 'asked the administrators' in reply and 'do not read it' in reply
    with sessions() as db:
        space = db.scalar(select(ChatSpace))
        assert (space.recording, space.requested_by, space.request_reason) == ('requested', 2, 'we decide ERP scope here')
        card = db.scalar(select(OutboxMessage).where(OutboxMessage.employee_id == 1, OutboxMessage.text.like('card:%')))
        body = json.loads(card.text.removeprefix('card:'))
        assert body['cardsV2'][0]['card']['header'] == {'title': 'Record a group chat', 'subtitle': 'ERP team'}
        assert body['fallbackText'] == 'Rahul Sharma asks to record ERP team' and 'If you approve' in card.text
        assert 'Approve' in card.text and 'we decide ERP scope here' in card.text
        assert db.scalar(select(Notification).where(Notification.recipient_id == 1, Notification.key.like('kb_request:%')))
        assert db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.message.like('Asked to record%'))) == 1
        space_id = space.id
    # Asking twice changes nothing.
    again = post(c, in_space('MESSAGE', 'priya@teampulse.local', 'record this space', name='spaces/erp/messages/m2')).json()['text']
    assert 'Rahul Sharma already asked' in again
    # A manager may not decide; an administrator may.
    login(c, 'rahul')
    assert c.post(f'/api/knowledge/spaces/{space_id}/decision', json={'approve': True}).status_code == 403
    outcome = click(c, 'nitish@teampulse.local', 'kb_decide', space_id=space_id, approve='yes').json()
    assert outcome['actionResponse']['type'] == 'UPDATE_MESSAGE' and 'Approved' in json.dumps(outcome)
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert space.recording == 'on' and space.decided_by == 1 and space.recording_since and space.subscription_state == 'pending'
        # The person who asked hears about it.
        assert db.scalar(select(OutboxMessage).where(OutboxMessage.employee_id == 2, OutboxMessage.text.like('%approved recording%')))
    # Clicking Approve again (a second admin, or a double click) keeps the first decision.
    click(c, 'nitish@teampulse.local', 'kb_decide', space_id=space_id, approve='no')
    fake.members = [{'google_user': 'users/rahul', 'display_name': 'Rahul'}, {'google_user': 'users/karan', 'display_name': 'Karan'}]
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'on'
        done = recording.sync_subscriptions(db)
        assert done['created'] == 1 and fake.calls[0] == ('create', SPACE)
        space = db.get(ChatSpace, space_id)
        assert space.subscription == 'subscriptions/sub-1' and space.subscription_state == 'active' and space.notice_sent
        # Members are known (Karan through the directory lookup is unknown here, Rahul through his Chat link).
        members = {m.google_user: m.employee_id for m in db.scalars(select(ChatSpaceMember).where(ChatSpaceMember.space_id == space_id))}
        assert members['users/rahul'] == 2 and 'users/karan' in members
        google_chat.process_outbox(db)
    notice = [text for space_name, text in sent if space_name == SPACE]
    assert len(notice) == 1 and 'I now record this space' in notice[0] and 'Nitish Kumar' in notice[0] and '60 days' in notice[0]
    # The notice is posted once, not on every renewal.
    with sessions() as db:
        db.get(ChatSpace, space_id).subscription_expires_at = now() + timedelta(minutes=5)
        db.commit()
        assert recording.sync_subscriptions(db)['renewed'] == 1
        google_chat.process_outbox(db)
    assert len([1 for space_name, _ in sent if space_name == SPACE]) == 1
    status = post(c, in_space('MESSAGE', 'karan@teampulse.local', 'recording status', name='spaces/erp/messages/m3')).json()['text']
    assert 'Nitish Kumar approved recording this space' in status and 'never direct messages' in status


def test_reject_with_a_note_then_ask_again(kb):
    c, sessions, sent, fake = kb
    link(c, 'nitish@teampulse.local', 'rahul@teampulse.local')
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    with sessions() as db:
        space_id = db.scalar(select(ChatSpace.id))
    click(c, 'nitish@teampulse.local', 'kb_decide', form={'note': 'This is a social channel'}, space_id=space_id, approve='no')
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert space.recording == 'rejected' and space.decision_note == 'This is a social channel' and not space.subscription_state
        texts = [m.text for m in db.scalars(select(OutboxMessage))]
        assert any('decided not to record' in t and 'social channel' not in t for t in texts)  # in the space, without the reason
        assert any('declined recording' in t and 'social channel' in t for t in texts)  # to Rahul
        assert recording.sync_subscriptions(db)['created'] == 0
    assert not fake.calls
    reply = post(c, in_space('MESSAGE', 'priya@teampulse.local', 'please record this chat', name='spaces/erp/messages/m9')).json()['text']
    assert 'asked the administrators' in reply
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'requested'


def test_stop_recording_and_removal(kb):
    c, sessions, sent, fake = kb
    space_id = approved_space(c, sessions, fake)
    # A manager cannot stop it; an administrator can, from the space.
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'stop recording', name='spaces/erp/messages/s1')).json()['text']
    assert 'Only an administrator' in reply
    reply = post(c, in_space('MESSAGE', 'nitish@teampulse.local', 'stop recording', name='spaces/erp/messages/s2')).json()['text']
    assert reply.startswith('Stopped.')
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert space.recording == 'stopped' and space.subscription_state == 'deleting'
        assert recording.sync_subscriptions(db)['deleted'] == 1
        space = db.get(ChatSpace, space_id)
        assert space.subscription == '' and space.subscription_state == ''
    assert ('delete', 'subscriptions/sub-1') in fake.calls
    # After stopping, deliveries are not stored.
    assert push(c, events.CREATED, {'message': chat_message('late')}).status_code == 204
    with sessions() as db:
        assert not db.scalar(select(func.count(ChatMessage.id)))
    # Approved again, then the app is removed from the space: recording stops and administrators are told.
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space', name='spaces/erp/messages/s3'))
    click(c, 'nitish@teampulse.local', 'kb_decide', space_id=space_id, approve='yes')
    with sessions() as db:
        recording.sync_subscriptions(db)
    post(c, in_space('REMOVED_FROM_SPACE', 'rahul@teampulse.local'))
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert space.recording == 'stopped' and not space.app_member and space.subscription_state == 'deleting'
        assert db.scalar(select(Notification).where(Notification.recipient_id == 1, Notification.key.like('kb_removed:%')))


def test_approval_waits_for_the_google_setup(kb, monkeypatch):
    c, sessions, _, fake = kb
    monkeypatch.setattr(events, 'missing_setup', lambda: ['KB_PUBSUB_TOPIC'])
    link(c, 'nitish@teampulse.local')
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    with sessions() as db:
        card = db.scalar(select(OutboxMessage).where(OutboxMessage.employee_id == 1, OutboxMessage.text.like('card:%'))).text
        space_id = db.scalar(select(ChatSpace.id))
    assert 'Google setup is not finished' in card and '"Approve"' not in card and '"Decline"' in card
    login(c)
    response = c.post(f'/api/knowledge/spaces/{space_id}/decision', json={'approve': True})
    assert response.status_code == 409 and 'KB_PUBSUB_TOPIC' in response.json()['detail']
    # A forged click on Approve shows the problem on the card instead of approving.
    shown = json.dumps(click(c, 'nitish@teampulse.local', 'kb_decide', space_id=space_id, approve='yes').json())
    assert 'KB_PUBSUB_TOPIC' in shown
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'requested'


def test_permission_to_ask_and_to_decide(kb):
    c, sessions, _, _ = kb
    with sessions() as db:
        db.add(PermissionOverride(employee_id=7, resource='knowledge', action='create', effect='deny'))
        db.commit()
    reply = post(c, in_space('MESSAGE', 'sara@teampulse.local', 'record this space')).json()['text']
    assert 'do not have permission' in reply
    with sessions() as db:
        assert db.scalar(select(ChatSpace)).recording == 'off'
    login(c, 'priya')
    assert c.get('/api/knowledge/spaces').status_code == 403
    login(c)
    spaces = c.get('/api/knowledge/spaces').json()
    assert spaces[0]['recording'] == 'off' and spaces[0]['name'] == 'ERP team'
    assert c.get('/api/knowledge/status').json()['retention_days'] == 60


# ---- Capture -------------------------------------------------------------------------------------------------

def test_push_needs_the_pubsub_token_and_configuration(kb, monkeypatch):
    c, _, _, _ = kb
    assert push(c, events.CREATED, {'message': chat_message(1)}, token='Bearer forged').status_code == 401
    assert push(c, events.CREATED, {'message': chat_message(1)}, token='').status_code == 401
    assert c.post(PUSH, json={'nonsense': True}, headers={'Authorization': 'Bearer pubsub'}).status_code == 204  # acked, ignored
    monkeypatch.setattr(events, 'enabled', lambda: False)
    assert push(c, events.CREATED, {'message': chat_message(1)}).status_code == 404


def test_messages_are_stored_once_edited_deleted_and_attributed(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    fake.directory['users/ananya'] = 'ananya@teampulse.local'
    assert push(c, events.CREATED, {'message': chat_message(1, 'users/karan', 'Schema review done, sending to Priya')}).status_code == 204
    assert push(c, events.CREATED, {'message': chat_message(1, 'users/karan', 'Schema review done, sending to Priya')}).status_code == 204
    push(c, events.CREATED, {'message': chat_message(2, 'users/priya-g', 'I will start the test suite tomorrow', email='priya@teampulse.local')})
    push(c, events.CREATED, {'message': chat_message(3, 'users/ananya', 'Map filters need the new API',
                                                     annotations=[{'type': 'USER_MENTION', 'userMention': {'user': {'name': 'users/karan', 'type': 'HUMAN'}}}])})
    push(c, events.CREATED, {'message': chat_message(4, 'users/9999', 'who is this')})
    push(c, events.CREATED, {'message': chat_message(5, 'users/bot', 'I now record this space', sender_type='BOT')})
    push(c, events.CREATED, {'message': chat_message(6, 'users/karan', 'before approval', when=(now() - timedelta(hours=1)).isoformat() + 'Z')})
    push(c, events.CREATED, {'message': chat_message(7, space='spaces/other')})  # names a message of another space
    with sessions() as db:
        rows = {m.google_message.rsplit('/', 1)[1]: m for m in db.scalars(select(ChatMessage))}
        assert set(rows) == {'1', '2', '3', '4'}
        assert rows['1'].sender_employee_id == 6 and rows['1'].thread_key == 'spaces/erp/threads/t1'  # Karan: Chat link
        assert rows['2'].sender_employee_id == 5  # Priya: email in the event
        assert rows['3'].sender_employee_id == 3 and json.loads(rows['3'].mentions) == ['users/karan']  # Ananya: directory
        assert rows['4'].sender_employee_id is None  # nobody in TeamPulse
        assert db.get(ChatUser, 'users/ananya').source == 'directory' and db.get(ChatUser, 'users/9999').source == 'unknown'
        assert db.get(ChatSpace, space_id).last_message_at
    # An edit replaces the text; an older delivery of the same message does not undo it.
    edited = chat_message(1, 'users/karan', 'Schema review done and sent', lastUpdateTime=at(60))
    push(c, events.UPDATED, {'message': edited})
    push(c, events.UPDATED, {'message': chat_message(1, 'users/karan', 'stale text', lastUpdateTime=at(30))})
    with sessions() as db:
        row = db.scalar(select(ChatMessage).where(ChatMessage.google_message == 'spaces/erp/messages/1'))
        assert row.text == 'Schema review done and sent' and row.edited_at
    # A delete is final.
    push(c, events.DELETED, {'message': {'name': 'spaces/erp/messages/1', 'deleteTime': at(90)}})
    push(c, events.UPDATED, {'message': chat_message(1, 'users/karan', 'back again?', lastUpdateTime=at(120))})
    with sessions() as db:
        row = db.scalar(select(ChatMessage).where(ChatMessage.google_message == 'spaces/erp/messages/1'))
        assert row.text == '' and row.deleted_at
    # Batches carry several messages.
    push(c, 'google.workspace.chat.message.v1.batchCreated',
         {'messages': [{'message': chat_message(10, text='one')}, {'message': chat_message(11, text='two')}]})
    with sessions() as db:
        assert db.scalar(select(func.count(ChatMessage.id))) == 6
    # The unknown sender is not looked up again for a day.
    before = fake.count('directory')
    push(c, events.CREATED, {'message': chat_message(12, 'users/9999', 'again')})
    assert fake.count('directory') == before


def test_a_sender_linked_later_is_attributed_backwards(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    push(c, events.CREATED, {'message': chat_message(1, 'users/arjun', 'export pipeline at 60%')})
    with sessions() as db:
        assert db.scalar(select(ChatMessage)).sender_employee_id is None
    link(c, 'arjun@teampulse.local')  # Arjun messages the app directly: now we know users/arjun
    push(c, events.CREATED, {'message': chat_message(2, 'users/arjun', 'export pipeline at 80%')})
    with sessions() as db:
        assert {m.sender_employee_id for m in db.scalars(select(ChatMessage))} == {4}


def test_events_with_only_the_message_name_fetch_it(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    fake.messages['spaces/erp/messages/20'] = chat_message(20, 'users/karan', 'fetched text')
    assert push(c, events.CREATED, {'message': {'name': 'spaces/erp/messages/20'}}).status_code == 204
    with sessions() as db:
        assert db.scalar(select(ChatMessage)).text == 'fetched text'
    fake.fail['get_message'] = 500
    assert push(c, events.CREATED, {'message': {'name': 'spaces/erp/messages/21'}}).status_code == 503  # Pub/Sub retries


def test_subscription_lifecycle(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    lifecycle = lambda kind, data: push(c, events.LIFECYCLE + kind, data)
    assert lifecycle('expirationReminder', {'subscription': {'name': 'subscriptions/sub-1'}}).status_code == 204
    assert ('renew', 'subscriptions/sub-1') in fake.calls
    lifecycle('suspended', {'subscription': {'name': 'subscriptions/sub-1', 'suspensionReason': 'ENDPOINT_PERMISSION_DENIED'}})
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert space.subscription_state == 'suspended' and 'lost a permission' in space.subscription_error
        assert db.scalar(select(Notification).where(Notification.recipient_id == 1, Notification.key.like('kb_problem:%')))
        assert recording.sync_subscriptions(db)['reactivated'] == 0  # waits before retrying
        space.subscription_retry_at = now() - timedelta(minutes=1)
        db.commit()
        assert recording.sync_subscriptions(db)['reactivated'] == 1
        assert db.get(ChatSpace, space_id).subscription_state == 'active'
    lifecycle('expired', {'subscription': {'name': 'subscriptions/sub-1'}})
    with sessions() as db:
        assert db.get(ChatSpace, space_id).subscription_state == 'pending'
        assert recording.sync_subscriptions(db)['created'] == 1
        assert db.get(ChatSpace, space_id).subscription == 'subscriptions/sub-2'
    # An unknown subscription is acknowledged and ignored.
    assert lifecycle('expired', {'subscription': {'name': 'subscriptions/nope'}}).status_code == 204


def test_failures_retry_then_tell_the_administrators(kb):
    c, sessions, _, fake = kb
    fake.fail['create'] = 403
    space_id = approved_space(c, sessions, fake)  # first attempt fails
    with sessions() as db:
        for _ in range(recording.MAX_QUICK_ATTEMPTS - 1):
            db.get(ChatSpace, space_id).subscription_retry_at = now() - timedelta(seconds=1)
            db.commit()
            recording.sync_subscriptions(db)
        space = db.get(ChatSpace, space_id)
        assert space.subscription_state == 'failed' and 'has to approve it' in space.subscription_error
        alerts = list(db.scalars(select(Notification).where(Notification.key.like('kb_problem:%'))))
        assert len(alerts) == 1 and alerts[0].recipient_id == 1
        del fake.fail['create']
        space.subscription_retry_at = now() - timedelta(seconds=1)
        db.commit()
        assert recording.sync_subscriptions(db)['created'] == 1
        assert db.get(ChatSpace, space_id).subscription_state == 'active'


# ---- Retention, deletion, reminders, the DM list ------------------------------------------------------------

def test_retention_and_forgetting_a_person(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    push(c, events.CREATED, {'message': chat_message(1, 'users/karan', 'old news')})
    push(c, events.CREATED, {'message': chat_message(2, 'users/karan', 'fresh news')})
    push(c, events.CREATED, {'message': chat_message(3, 'users/rahul', 'from Rahul')})
    with sessions() as db:
        old = db.scalar(select(ChatMessage).where(ChatMessage.google_message.like('%/1')))
        old.sent_at = now() - timedelta(days=61)
        db.commit()
        assert capture.purge_expired(db) == 1
        assert capture.purge_expired(db) == 0
        texts = {m.google_message.rsplit('/', 1)[1]: m.text for m in db.scalars(select(ChatMessage))}
        assert texts == {'1': '', '2': 'fresh news', '3': 'from Rahul'}
    login(c, 'rahul')
    assert c.post('/api/knowledge/people/6/forget').status_code == 403
    login(c)
    assert c.post('/api/knowledge/people/6/forget').json() == {'emptied': 1, 'notes': 0}
    with sessions() as db:
        texts = {m.google_message.rsplit('/', 1)[1]: m.text for m in db.scalars(select(ChatMessage))}
        assert texts == {'1': '', '2': '', '3': 'from Rahul'}
        assert db.scalar(select(AuditEvent).where(AuditEvent.message.like('Deleted the recorded group chat messages of Karan Shah%')))


def test_undecided_requests_are_reminded_once(kb):
    c, sessions, _, fake = kb
    link(c, 'nitish@teampulse.local')
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    with sessions() as db:
        assert recording.remind(db) == 0  # not yet
        db.scalar(select(ChatSpace)).requested_at = now() - timedelta(days=7)
        db.commit()
        cards = lambda: db.scalar(select(func.count(OutboxMessage.id)).where(OutboxMessage.employee_id == 1, OutboxMessage.text.like('card:%')))
        before = cards()
        assert recording.remind(db) == 1 and cards() == before + 1
        assert 'Reminder' in db.scalars(select(OutboxMessage).order_by(OutboxMessage.id.desc())).first().text
        assert recording.remind(db) == 0


def test_recorded_spaces_in_a_dm(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    post(c, in_space('ADDED_TO_SPACE', 'priya@teampulse.local', space='spaces/qa', title='QA'))
    post(c, in_space('MESSAGE', 'priya@teampulse.local', 'record this space', space='spaces/qa', title='QA', name='spaces/qa/messages/1'))
    reply = post(c, event('MESSAGE', 'nitish@teampulse.local', 'recorded spaces', name='spaces/nitish/messages/r1')).json()
    shown = json.dumps(reply)
    assert 'Recorded group chats' in shown and 'ERP team' in shown and 'QA' in shown and 'Waiting for a decision' in shown
    # Karan is a member of the ERP space only, and may not decide.
    with sessions() as db:
        db.add(ChatSpaceMember(space_id=space_id, google_user='users/karan', employee_id=6))
        db.commit()
    shown = json.dumps(post(c, event('MESSAGE', 'karan@teampulse.local', 'recorded spaces', name='spaces/karan/messages/r1')).json())
    assert 'ERP team' in shown and 'QA' not in shown and '"Stop"' not in shown
    # Stop from the list.
    shown = json.dumps(click(c, 'nitish@teampulse.local', 'kb_stop', space_id=space_id).json())
    assert 'Keep recording' in shown and 'The space is told' in shown  # one press only asks
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'on'
    click(c, 'karan@teampulse.local', 'kb_stop_yes', space_id=space_id)  # a forged press changes nothing
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'on'
    click(c, 'nitish@teampulse.local', 'kb_stop_yes', space_id=space_id)
    with sessions() as db:
        assert db.get(ChatSpace, space_id).recording == 'stopped'


def test_the_model_routes_space_messages(kb, monkeypatch):
    c, sessions, _, _ = kb
    from backend.app.core import llm
    answers = {'please keep notes of this chat for the wiki': {'command': 'record this space: notes for the wiki'},
               'can you record the meeting minutes in the doc?': {'command': None}}
    monkeypatch.setattr(llm, 'configured', lambda: True)

    async def fake_chat_json(messages, *, name, **params):
        assert name == 'intent_route_space'
        return json.dumps(answers[messages[-1]['content']])
    monkeypatch.setattr(llm, 'chat_json', fake_chat_json)
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'can you record the meeting minutes in the doc?')).json()['text']
    assert 'Message me directly' in reply
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'please keep notes of this chat for the wiki', name='spaces/erp/messages/m2')).json()['text']
    assert 'asked the administrators' in reply
    with sessions() as db:
        assert db.scalar(select(ChatSpace)).request_reason == 'notes for the wiki'


def test_the_tick_runs_the_knowledge_jobs_safely(kb, monkeypatch):
    c, sessions, _, fake = kb
    jobs._last_run.clear()  # the model-backed steps are paced per process
    with sessions() as db:
        jobs.run(db)  # no spaces yet: nothing happens
    assert not fake.calls
    approved_space(c, sessions, fake)
    monkeypatch.setattr(capture, 'purge_expired', lambda db: (_ for _ in ()).throw(RuntimeError('disk full')))
    with sessions() as db:
        space = db.scalar(select(ChatSpace))
        space.subscription_expires_at = now() + timedelta(minutes=1)
        db.commit()
        jobs.run(db)  # the failing retention step does not stop the others
    assert fake.count('renew') == 1


# ---- Schema ------------------------------------------------------------------------------------------------

def test_migration_gives_stored_roles_the_knowledge_permissions():
    from backend.app.db.migrations import migrate
    from backend.app.db.session import Base
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    migrate(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        perms.ensure_default_roles(db)
        db.add(Role(key='contractor', name='Contractor', description=''))
        db.execute(delete(RolePermission).where(RolePermission.resource == 'knowledge'))
        db.commit()
    with engine.begin() as conn:
        conn.exec_driver_sql('DELETE FROM schema_migrations WHERE version = 12')
    migrate(engine)
    with sessions() as db:
        def held(key):
            role = db.scalar(select(Role).where(Role.key == key))
            return {(p.action, p.reach) for p in db.scalars(select(RolePermission).where(RolePermission.role_id == role.id, RolePermission.resource == 'knowledge'))}
        assert held('admin') == {('view', 'everyone'), ('create', 'everyone'), ('approve', 'everyone')}
        assert held('manager') == held('employee') == held('contractor') == {('view', 'everyone'), ('create', 'everyone')}
    engine.dispose()


def test_the_push_endpoint_is_public_and_exempt_from_the_app_header():
    from backend.app.main import CSRF_EXEMPT
    assert config.KB_PUSH_PATH in config.PUBLIC_PATHS and config.KB_PUSH_PATH in CSRF_EXEMPT


def test_decoding_pubsub_and_google_times():
    data = {'message': chat_message(1)}
    envelope = {'message': {'attributes': {'ce-type': events.CREATED, 'ce-subject': '//chat.googleapis.com/spaces/erp',
                                           'ce-source': '//workspaceevents.googleapis.com/subscriptions/abc', 'ce-time': '2026-12-23T10:00:00.123456789Z'},
                            'data': base64.b64encode(json.dumps(data).encode()).decode(), 'messageId': '1'}}
    e = events.decode_push(envelope)
    assert e.type == events.CREATED and e.space == 'spaces/erp' and e.subscription == 'subscriptions/abc'
    assert e.time.isoformat() == '2026-12-23T10:00:00.123456' and events.messages_in(e)[0]['name'] == 'spaces/erp/messages/1'
    with pytest.raises(ValueError):
        events.decode_push({'message': {'attributes': {}, 'data': ''}})
    assert events.parse_time('2026-12-23T15:30:00+05:30').isoformat() == '2026-12-23T10:00:00'


# ---- The Google calls themselves (HTTP faked at the transport) ------------------------------------------------

class _Response:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body
        self.content = b'' if body is None else json.dumps(body).encode()

    def json(self):
        return self._body


def test_google_requests_follow_the_documented_shapes(monkeypatch):
    monkeypatch.setattr(google_chat, 'token_for', lambda scope, subject='': f'token:{scope.rsplit("/", 1)[1]}:{subject}')
    monkeypatch.setattr(config, 'KB_PUBSUB_TOPIC', 'projects/p/topics/teampulse-chat')
    monkeypatch.setattr(config, 'KB_INCLUDE_RESOURCE', True)
    monkeypatch.setattr(config, 'KB_DIRECTORY_ADMIN', 'admin@teampulse.local')
    seen, answers = [], []
    monkeypatch.setattr(events.httpx, 'request', lambda method, url, **kw: (seen.append((method, url, kw)), answers.pop(0))[1])
    # Create: a completed long-running operation holding the subscription.
    answers.append(_Response(200, {'name': 'operations/1', 'done': True, 'response': {
        'name': 'subscriptions/abc', 'state': 'ACTIVE', 'expireTime': '2026-12-23T14:00:00Z'}}))
    sub = events.create_subscription('spaces/erp')
    method, url, kw = seen[-1]
    assert (method, url) == ('POST', 'https://workspaceevents.googleapis.com/v1/subscriptions')
    assert kw['json'] == {'targetResource': '//chat.googleapis.com/spaces/erp', 'eventTypes': list(events.MESSAGE_EVENTS),
                          'notificationEndpoint': {'pubsubTopic': 'projects/p/topics/teampulse-chat'}, 'payloadOptions': {'includeResource': True}}
    assert kw['headers']['Authorization'] == 'Bearer token:chat.app.messages.readonly:'
    assert sub['name'] == 'subscriptions/abc' and sub['expires_at'].isoformat() == '2026-12-23T14:00:00'
    # Already exists: the existing one is found and used.
    answers.extend([_Response(409, {'error': {'status': 'ALREADY_EXISTS'}}),
                    _Response(200, {'subscriptions': [{'name': 'subscriptions/old', 'state': 'ACTIVE', 'expireTime': '2026-12-23T15:00:00Z'}]})])
    assert events.create_subscription('spaces/erp')['name'] == 'subscriptions/old'
    assert 'target_resource="//chat.googleapis.com/spaces/erp"' in seen[-1][2]['params']['filter']
    assert seen[-1][2]['headers']['Authorization'] == 'Bearer token:chat.bot:'  # Google refuses the messages scope here
    # One made with other settings cannot be changed: it is replaced.
    done = {'done': True, 'response': {'name': 'subscriptions/new', 'state': 'ACTIVE'}}
    answers.extend([_Response(409, {}), _Response(200, {'subscriptions': [{'name': 'subscriptions/old', 'state': 'ACTIVE',
                                                                          'notificationEndpoint': {'pubsubTopic': 'projects/p/topics/other'}}]}),
                    _Response(200, {'done': True}), _Response(200, done)])
    assert events.create_subscription('spaces/erp')['name'] == 'subscriptions/new'
    assert [m for m, *_ in seen[-4:]] == ['POST', 'GET', 'DELETE', 'POST']
    assert seen[-2][2]['headers']['Authorization'] == 'Bearer token:chat.bot:'
    # A slow operation is asked for with the app's ordinary scope.
    monkeypatch.setattr(events.time, 'sleep', lambda s: None)
    answers.extend([_Response(200, {'name': 'operations/2'}), _Response(200, done)])
    events.create_subscription('spaces/erp')
    assert seen[-1][1].endswith('/operations/2') and seen[-1][2]['headers']['Authorization'] == 'Bearer token:chat.bot:'
    answers.append(_Response(200, {'done': True, 'error': {'code': 7, 'status': 'PERMISSION_DENIED'}}))
    with pytest.raises(events.GoogleError) as refused:
        events.create_subscription('spaces/erp')
    assert refused.value.status == 403
    # Renew to the longest lifetime.
    answers.append(_Response(200, {'done': True, 'response': {'name': 'subscriptions/abc', 'state': 'ACTIVE', 'expireTime': '2026-12-23T18:00:00Z'}}))
    events.renew_subscription('subscriptions/abc')
    method, url, kw = seen[-1]
    assert (method, url, kw['params'], kw['json']) == ('PATCH', 'https://workspaceevents.googleapis.com/v1/subscriptions/abc', {'updateMask': 'ttl'}, {'ttl': '0s'})
    # Delete: already gone is fine; anything else is an error.
    answers.append(_Response(404, {}))
    events.delete_subscription('subscriptions/abc')
    answers.append(_Response(500, {}))
    with pytest.raises(events.GoogleError):
        events.delete_subscription('subscriptions/abc')
    # Members: people only, joined only, every page.
    answers.extend([_Response(200, {'memberships': [{'member': {'name': 'users/1', 'type': 'HUMAN', 'displayName': 'A'}, 'state': 'JOINED'},
                                                    {'member': {'name': 'users/app', 'type': 'BOT'}, 'state': 'JOINED'},
                                                    {'member': {'name': 'users/2', 'type': 'HUMAN'}, 'state': 'INVITED'}], 'nextPageToken': 'p2'}),
                    _Response(200, {'memberships': [{'member': {'name': 'users/3', 'type': 'HUMAN'}}]})])
    assert [m['google_user'] for m in events.list_members('spaces/erp')] == ['users/1', 'users/3']
    assert seen[-1][2]['params']['pageToken'] == 'p2' and seen[-1][2]['headers']['Authorization'] == 'Bearer token:chat.bot:'
    # A Google Group is one entry; its people stay unknown. A hidden list comes back empty.
    answers.append(_Response(200, {'memberships': [{'member': {'name': 'users/1', 'type': 'HUMAN'}}, {'groupMember': {'name': 'groups/9'}}]}))
    assert [m['google_user'] for m in events.list_members('spaces/erp')] == ['users/1', 'groups/9']
    answers.extend([_Response(400, {}), _Response(200, {'memberships': [{'member': {'name': 'users/1', 'type': 'HUMAN'}}]})])
    assert len(events.list_members('spaces/erp')) == 1 and 'showGroups' not in seen[-1][2]['params']
    answers.append(_Response(200, {}))
    with pytest.raises(events.GoogleError):
        events.list_members('spaces/erp')
    # Missed messages, oldest first.
    answers.append(_Response(200, {'messages': [{'name': 'spaces/erp/messages/1'}]}))
    assert len(list(events.list_messages('spaces/erp', events.parse_time('2026-12-23T10:00:00Z')))) == 1
    assert seen[-1][2]['params']['filter'] == 'createTime > "2026-12-23T10:00:00Z"'
    # Directory: the Chat user id, acting as the configured administrator; refused lookups are "unknown".
    answers.append(_Response(200, {'primaryEmail': 'Ananya@TeamPulse.local'}))
    assert events.directory_email('users/123') == 'ananya@teampulse.local'
    assert seen[-1][1] == 'https://admin.googleapis.com/admin/directory/v1/users/123'
    assert seen[-1][2]['headers']['Authorization'] == 'Bearer token:admin.directory.user.readonly:admin@teampulse.local'
    answers.append(_Response(404, {}))
    assert events.directory_email('users/123') is None
    answers.append(_Response(403, {}))
    with pytest.raises(events.GoogleError):  # refused is not "nobody"
        events.directory_email('users/123')
    assert events.directory_email('users/not-a-number') is None  # never sent
    assert not answers


def test_pubsub_tokens_are_checked_for_audience_and_sender(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class _Jwks:
        def get_signing_key_from_jwt(self, token):
            return type('K', (), {'key': key.public_key()})()
    monkeypatch.setattr(google_chat, '_jwk_client', lambda url: _Jwks())
    monkeypatch.setattr(config, 'KB_PUSH_AUDIENCE', 'https://tp.example/api/integrations/google-chat/pubsub')
    monkeypatch.setattr(config, 'KB_PUSH_SERVICE_ACCOUNT', 'pubsub-push@p.iam.gserviceaccount.com')

    def token(**claims):
        base = {'iss': 'https://accounts.google.com', 'aud': config.KB_PUSH_AUDIENCE, 'email': config.KB_PUSH_SERVICE_ACCOUNT,
                'email_verified': True, 'iat': int(time.time()) - 10, 'exp': int(time.time()) + 3600}
        return 'Bearer ' + jwt.encode(base | claims, key, algorithm='RS256')
    assert events.verify_push(token())['email'] == config.KB_PUSH_SERVICE_ACCOUNT
    for bad in (dict(aud='https://elsewhere'), dict(email='someone@else.com'), dict(email_verified=False), dict(iss='https://evil.example')):
        with pytest.raises(jwt.PyJWTError):
            events.verify_push(token(**bad))
    with pytest.raises(jwt.PyJWTError):
        events.verify_push('Basic abc')


def test_admin_api_counts_a_persons_messages_and_how_senders_were_recognised(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    fake.directory['users/ananya'] = 'ananya@teampulse.local'
    push(c, events.CREATED, {'message': chat_message(1, 'users/karan', 'one')})
    push(c, events.CREATED, {'message': chat_message(2, 'users/karan', 'two')})
    push(c, events.CREATED, {'message': chat_message(3, 'users/ananya', 'three')})
    push(c, events.CREATED, {'message': chat_message(4, 'users/9999', 'four')})
    login(c, 'rahul')
    assert c.get('/api/knowledge/people/6').status_code == 403
    login(c)
    assert c.get('/api/knowledge/people/6').json() == {'employee_id': 6, 'kept': 2, 'notes': 0}
    assert c.get('/api/knowledge/people/999').status_code == 404
    senders = c.get('/api/knowledge/status').json()['senders']
    assert senders['chat_link'] >= 1 and senders['directory'] == 1 and senders['unknown'] >= 1
    c.post('/api/knowledge/people/6/forget')
    assert c.get('/api/knowledge/people/6').json()['kept'] == 0
