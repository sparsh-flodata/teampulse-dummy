"""Keeping Google's delivery alive over time: renewals that fail, suspensions, gaps, member lists and threads.
Google is faked (test_knowledge.py)."""
import asyncio
import json
from datetime import timedelta
from sqlalchemy import func, select
from test_google_chat import chat, event, post  # noqa: F401  (fixtures)
from test_knowledge import SPACE, approved_space, at, chat_message, click, in_space, kb, link, push  # noqa: F401
from test_workflows import ctx, login  # noqa: F401
from backend.app.channels import google_chat, workspace_events as events
from backend.app.models import (ChatMessage, ChatSpace, ChatSpaceMember, ChatUser, Notification, OutboxMessage, now)
from backend.app.services.knowledge import recording, retrieve


def alerts(db):
    return db.scalar(select(func.count(Notification.id)).where(Notification.key.like('kb_problem:%')))


def test_a_failing_renewal_is_quiet_while_messages_still_arrive(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    fake.fail['renew'] = 503
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        space.subscription_expires_at = now() + timedelta(minutes=50)
        for _ in range(5):
            space.subscription_retry_at = None
            db.commit()
            recording.sync_subscriptions(db)
        assert space.subscription_state == 'active' and alerts(db) == 0
        assert space.subscription_retry_at - now() < timedelta(minutes=6)  # again soon, not in an hour
        # It ends anyway: a new subscription, and what was said in between is read.
        space.subscription_expires_at, space.subscription_retry_at = now() - timedelta(seconds=1), None
        db.commit()
        fake.missed = [chat_message(77, 'users/karan', 'said in the gap')]
        recording.sync_subscriptions(db)
        assert space.subscription == 'subscriptions/sub-2' and space.subscription_state == 'active'
        assert db.scalar(select(ChatMessage)).text == 'said in the gap'
        assert db.scalar(select(func.count(OutboxMessage.id)).where(OutboxMessage.text.like('%I now record this space%'))) == 1


def test_a_suspended_subscription_that_ends_is_replaced(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    push(c, events.LIFECYCLE + 'suspended', {'subscription': {'name': 'subscriptions/sub-1', 'suspension_reason': 'ENDPOINT_PERMISSION_DENIED'}})
    fake.state, fake.fail['reactivate'] = 'SUSPENDED', 403
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert alerts(db) == 1 and 'lost a permission' in space.subscription_error
        space.subscription_retry_at = None
        db.commit()
        recording.sync_subscriptions(db)
        assert space.subscription_state == 'suspended' and fake.count('create') == 1
        space.subscription_retry_at, space.subscription_expires_at = None, now() - timedelta(minutes=1)
        db.commit()
        recording.sync_subscriptions(db)
        assert space.subscription_state == 'active' and fake.count('create') == 2


def test_a_suspension_google_did_not_announce_is_noticed(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    with sessions() as db:
        recording.sync_subscriptions(db)
        checks = fake.count('get')
        recording.sync_subscriptions(db)
        assert checks == 1 == fake.count('get')  # every few minutes, not every tick
        recording._health_checked.clear()
        fake.state = 'SUSPENDED'
        recording.sync_subscriptions(db)
        assert db.get(ChatSpace, space_id).subscription_state == 'suspended' and alerts(db) == 1


def test_a_suspension_of_a_stopped_space_bothers_nobody(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    post(c, in_space('REMOVED_FROM_SPACE', 'rahul@teampulse.local'))
    push(c, events.LIFECYCLE + 'suspended', {'subscription': {'name': 'subscriptions/sub-1'}})
    with sessions() as db:
        space = db.scalar(select(ChatSpace))
        assert alerts(db) == 0 and space.subscription_state == 'deleting' and space.decided_by is None


def test_two_passes_do_not_both_create(kb):
    c, sessions, _, fake = kb
    link(c, 'nitish@teampulse.local')
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    with sessions() as db:
        click(c, 'nitish@teampulse.local', 'kb_decide', space_id=db.scalar(select(ChatSpace.id)), approve='yes')
        create = fake.create

        def during_the_first(space):
            with sessions() as other:
                assert recording.sync_subscriptions(other)['created'] == 0
            return create(space)
        events.create_subscription = during_the_first  # the kb fixture restores it
        assert recording.sync_subscriptions(db)['created'] == 1 and fake.count('create') == 1


def test_a_refused_lookup_does_not_make_someone_unknown_for_a_day(kb):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    fake.fail['directory'] = 403
    push(c, events.CREATED, {'message': chat_message(1, 'users/ananya', 'hello')})
    del fake.fail['directory']
    fake.directory['users/ananya'] = 'ananya@teampulse.local'
    with sessions() as db:
        assert db.get(ChatUser, 'users/ananya').source == 'failed'
        db.get(ChatUser, 'users/ananya').checked_at = now() - timedelta(minutes=20)
        db.commit()
    push(c, events.CREATED, {'message': chat_message(2, 'users/ananya', 'hello again')})
    with sessions() as db:
        assert {m.sender_employee_id for m in db.scalars(select(ChatMessage))} == {3}


def test_an_incomplete_member_list_shares_no_records(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    from backend.app.models import Employee
    with sessions() as db:
        space = db.get(ChatSpace, space_id)
        assert not retrieve.Audience.space(db, space, db.get(Employee, 2)).outsiders
        assert retrieve.Audience.space(db, space, db.get(Employee, 5)).outsiders  # Priya asks but is not on the list
        fake.members = fake.members + [{'google_user': 'groups/9', 'display_name': 'Google Group'}]
        recording.sync_members(db, space)
        assert retrieve.Audience.space(db, space, db.get(Employee, 2)).outsiders
        assert 'groups/9' not in {u.google_user for u in db.scalars(select(ChatUser))}


def test_a_late_answer_goes_to_the_thread_of_the_question(kb, monkeypatch):
    c, sessions, _, _ = kb
    with sessions() as db:
        google_chat.queue_space_message(db, SPACE, 'The **answer**', 1, thread='spaces/erp/threads/t9')
        db.commit()
        queued = db.scalar(select(OutboxMessage)).text
    sent = {}
    monkeypatch.undo()
    monkeypatch.setattr(google_chat._token, 'get', lambda: 'token')

    class Ok:
        raise_for_status, json = staticmethod(lambda: None), staticmethod(lambda: {})
    monkeypatch.setattr(google_chat.httpx, 'post', lambda url, **kw: sent.update(kw) or Ok)
    google_chat.send_message(SPACE, queued)
    assert sent['json'] == {'text': 'The *answer*', 'thread': {'name': 'spaces/erp/threads/t9'}}
    assert sent['params'] == {'messageReplyOption': 'REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD'}
    google_chat.send_message(SPACE, 'plain')
    assert sent['params'] is None


def test_the_reason_for_declining_stays_with_the_person_who_asked(kb):
    c, sessions, _, _ = kb
    link(c, 'nitish@teampulse.local', 'rahul@teampulse.local')
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    with sessions() as db:
        space_id = db.scalar(select(ChatSpace.id))
    click(c, 'nitish@teampulse.local', 'kb_decide', form={'note': 'between us: budget talks'}, space_id=space_id, approve='no')
    with sessions() as db:
        rows = [m for m in db.scalars(select(OutboxMessage)) if 'not to record' in m.text or 'declined recording' in m.text]
        assert {bool(m.space): 'budget talks' in m.text for m in rows} == {True: False, False: True}


def test_compose_passes_every_setting_to_the_container():
    import re
    from pathlib import Path
    from backend.app.core import config
    source = Path(config.__file__).read_text(encoding='utf-8')
    compose = (config.ROOT / 'compose.yaml').read_text(encoding='utf-8')
    missing = [n for n in set(re.findall(r"getenv\('(KB_[A-Z_]+)'", source)) if f'      {n}:' not in compose]
    assert not missing
