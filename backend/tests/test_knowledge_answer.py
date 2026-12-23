"""Knowledge base steps 4–5: who may read what, answers in a space and in a DM, digests and embeddings.

Events are inserted directly (the summarizer that writes them is tested on its own). No model or embedding service is
called: llm.chat_json and the embedding functions are faked where a test needs them.
Seeded visibility: Nitish (1) sees everything; Rahul (2), Ananya (3), Arjun (4), Priya (5), Karan (6) see every project
except Internal Operations (4) and its task #10; Sara (7) sees only Internal Operations and #10.
"""
import asyncio
import itertools
import json
from datetime import date, datetime, timedelta
import httpx
import pytest
from sqlalchemy import func, select
from test_workflows import ctx  # noqa: F401  (fixture)
from backend.app.core import llm
from backend.app.models import ChatMessage, ChatSpace, ChatSpaceMember, Employee, KbDigest, KbEvent, KbLink, now
from backend.app.services.knowledge import answer, digests, embeddings, retrieve


_ids = itertools.count(1)


def ago(days=0, hours=0):
    return datetime.utcnow() - timedelta(days=days, hours=hours)


def space(db, name, members, outsider=False):
    s = ChatSpace(google_space=f'spaces/{name.lower().replace(" ", "")}', name=name, recording='on', members_synced_at=now())
    db.add(s)
    db.flush()
    for m in members:
        db.add(ChatSpaceMember(space_id=s.id, google_user=f'users/{m}', employee_id=m))
    if outsider:
        db.add(ChatSpaceMember(space_id=s.id, google_user='users/guest', employee_id=None))
    db.flush()
    return s


def chat_event(db, s, text, actor, when, kind='decision', project_id=None, work_item_id=None, thread='t1'):
    msg = ChatMessage(space_id=s.id, google_message=f'{s.google_space}/messages/{next(_ids)}',
                      thread_key=f'{s.google_space}/threads/{thread}', sender_employee_id=actor, sent_at=when, source_updated_at=when, text=text)
    db.add(msg)
    db.flush()
    e = KbEvent(kind=kind, source='chat', occurred_at=when, actor_employee_id=actor, space_id=s.id, project_id=project_id,
                work_item_id=work_item_id, text=text, source_ids=json.dumps([msg.id]), thread_key=msg.thread_key, created_at=when)
    db.add(e)
    db.flush()
    db.add(KbLink(event_id=e.id, entity_type='employee', entity_id=actor, role='actor'))
    return e


def record_event(db, text, work_item_id=None, project_id=None, actor=None, when=None, kind='task_completed'):
    when = when or ago(1)
    e = KbEvent(kind=kind, source='record', occurred_at=when, actor_employee_id=actor, work_item_id=work_item_id,
                project_id=project_id, text=text, record_key=f'{kind}:{work_item_id}:{when.isoformat()}', created_at=when)
    db.add(e)
    db.flush()
    return e


def person(db, pid):
    return db.get(Employee, pid)


def run(coro):
    return asyncio.run(coro)


def texts(result):
    return {h.item.text for h in result.events}


def find(db, who, question, audience=None):
    f = run(retrieve.plan_query(db, person(db, who), question))
    return retrieve.search(db, person(db, who), question, f, audience)


# ---- Who may read what -----------------------------------------------------------------------------------------

def test_a_dm_reads_only_the_persons_spaces_and_visible_records(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        ops = space(db, 'Ops desk', [7, 1])
        chat_event(db, geo, 'We decided the export format is GeoJSON', 6, ago(2))
        chat_event(db, ops, 'We decided the handover checklist stays weekly', 7, ago(2))
        record_event(db, 'Monthly operations handover was completed', work_item_id=10, actor=7)
        record_event(db, 'Spatial data export pipeline was completed', work_item_id=4, actor=4)
        db.commit()
        rahul = texts(find(db, 2, 'what was decided or completed?'))
        assert rahul == {'We decided the export format is GeoJSON', 'Spatial data export pipeline was completed'}
        sara = texts(find(db, 7, 'what was decided or completed?'))
        assert sara == {'We decided the handover checklist stays weekly', 'Monthly operations handover was completed'}
        # Nitish sees every record, but chat only from the space he is in.
        nitish = texts(find(db, 1, 'what was decided or completed?'))
        assert 'We decided the export format is GeoJSON' not in nitish and 'Monthly operations handover was completed' in nitish
        # Leaving a space ends access to its chat.
        db.scalar(select(ChatSpaceMember).where(ChatSpaceMember.space_id == geo.id, ChatSpaceMember.employee_id == 2)).left_at = datetime.utcnow()
        db.commit()
        assert 'We decided the export format is GeoJSON' not in texts(find(db, 2, 'what was decided?'))


def test_a_group_answer_uses_only_what_every_member_may_see(ctx):
    _, sessions = ctx
    with sessions() as db:
        mixed = space(db, 'Mixed', [2, 7])      # Rahul sees GeoInsights, Sara does not
        geo = space(db, 'Geo', [2, 6])          # both see GeoInsights
        guests = space(db, 'Guests', [2, 6], outsider=True)
        chat_event(db, mixed, 'Export format decision moved to Friday', 2, ago(1), kind='deadline_change')
        geo_record = record_event(db, 'Spatial data export pipeline was completed', work_item_id=4, actor=4, when=ago(2))
        db.commit()
        rahul = person(db, 2)
        shared = find(db, 2, 'what about the export?', retrieve.Audience.space(db, mixed, rahul))
        assert texts(shared) == {'Export format decision moved to Friday'}  # not the GeoInsights record
        both = find(db, 2, 'what about the export?', retrieve.Audience.space(db, geo, rahul))
        assert geo_record.text in texts(both)
        # A member outside TeamPulse can see no records, so none are used.
        assert geo_record.text not in texts(find(db, 2, 'what about the export?', retrieve.Audience.space(db, guests, rahul)))
        # An answer from shared facts is just the answer.
        reply = run(answer.in_space(db, rahul, mixed, 'what about the export?'))
        assert 'moved to Friday' in reply and 'Spatial data export' not in reply and answer.MORE_IN_DM not in reply
        # Nothing to share, but Rahul could hear more in private: the space learns that, not what it is.
        reply = run(answer.in_space(db, rahul, mixed, 'was the pipeline completed?'))
        assert reply == f'{answer.NOTHING} {answer.MORE_IN_DM}'
        reply = run(answer.in_space(db, rahul, geo, 'was the pipeline completed?'))
        assert 'Spatial data export pipeline' in reply and answer.MORE_IN_DM not in reply
        # Chat from another space never reaches a group answer, even when every member is in that space too.
        assert 'moved to Friday' not in reply


def test_relative_dates_and_a_milestone(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 4, 6])
        chat_event(db, geo, 'Started on the export pipeline mapping', 4, ago(20), kind='progress')
        chat_event(db, geo, 'The export pipeline is finished and deployed', 4, ago(10), kind='completion_claim', work_item_id=4)
        chat_event(db, geo, 'Users report slow exports for large maps', 6, ago(5), kind='risk')
        chat_event(db, geo, 'Agreed to add pagination to exports', 2, ago(2), kind='decision')
        db.commit()
        after = find(db, 2, 'what happened after the export pipeline was finished?')
        assert after.anchor and after.anchor.text == 'The export pipeline is finished and deployed'
        assert texts(after) == {'Users report slow exports for large maps', 'Agreed to add pagination to exports'}
        before = find(db, 2, 'what happened before the export pipeline was finished?')
        assert texts(before) == {'Started on the export pipeline mapping'}
        recent = find(db, 2, 'what was said in the last 7 days?')
        assert texts(recent) == {'Users report slow exports for large maps', 'Agreed to add pagination to exports'}
        decided = find(db, 2, 'what did we decide?')
        assert texts(decided) == {'Agreed to add pagination to exports'}
        assert retrieve.relative_range('in November', date(2026, 12, 23)) == (date(2026, 11, 1), date(2026, 12, 1))
        assert retrieve.relative_range('last month', date(2026, 1, 15)) == (date(2025, 12, 1), date(2026, 1, 1))
        assert retrieve.relative_range('may I ask something', date(2026, 12, 23)) == (None, None)


def test_people_projects_and_tasks_named_in_the_question(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 4, 6])
        chat_event(db, geo, 'Shared the dashboard mockups', 6, ago(3), kind='progress', project_id=2)
        chat_event(db, geo, 'Mapping done for half the layers', 4, ago(3), kind='progress', work_item_id=4)
        record_event(db, 'Document extraction workflow due date moved', work_item_id=6, kind='due_date_changed')
        db.commit()
        assert texts(find(db, 2, 'what did Karan say?')) == {'Shared the dashboard mockups'}
        assert texts(find(db, 2, 'any news on the Spatial data export pipeline?')) == {'Mapping done for half the layers'}
        assert 'Document extraction workflow due date moved' in texts(find(db, 2, 'what changed in AI Automation?'))
        # Sara cannot name what she cannot see: the filter does not resolve, and nothing leaks.
        assert not find(db, 7, 'what changed in AI Automation?').events


# ---- Answers ---------------------------------------------------------------------------------------------------

def test_nothing_recorded_is_said_plainly(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        db.commit()
        rahul = person(db, 2)
        assert run(answer.in_dm(db, rahul, 'what did the board say about the merger?')) == {'reply': answer.NOTHING, 'chat': None}
        assert run(answer.in_dm(db, rahul, 'what did the board say about the merger?', fallthrough=True)) is None
        assert run(answer.in_space(db, rahul, geo, 'what did the board say about the merger?')) == answer.NOTHING


def test_superseded_facts_are_history(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 4])
        old = chat_event(db, geo, 'The export pipeline is done', 4, ago(3), kind='completion_claim')
        new = chat_event(db, geo, 'Not done yet, the export pipeline needs a fix for large files', 4, ago(2), kind='progress')
        old.superseded_by = new.id
        db.commit()
        result = find(db, 2, 'is the export pipeline done?')
        assert {h.item.id for h in result.events} == {old.id, new.id}
        assert result.events[0].item.id == new.id  # the current fact ranks first
        reply = run(answer.in_dm(db, person(db, 2), 'is the export pipeline done?'))['reply']
        assert '(later replaced)' in reply and reply.index('Not done yet') < reply.index('The export pipeline is done')
        assert 'https://chat.google.com/room/geoteam/t1' in reply


def test_the_model_writes_cited_answers_or_the_facts_are_shown(ctx, monkeypatch):
    _, sessions = ctx
    replies = {}

    async def fake_chat_json(messages, *, name, **params):
        if name == 'kb_query':
            return json.dumps({'people': ['Karan Shah'], 'projects': [], 'tasks': [], 'spaces': [], 'date_from': None,
                               'date_to': None, 'after': '', 'before': '', 'kinds': [], 'keywords': ['dashboard']})
        assert name == 'kb_answer' and 'Shared the dashboard mockups' in messages[-1]['content']
        return json.dumps({'answer': replies['answer']})
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', fake_chat_json)
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Shared the dashboard mockups', 6, ago(3), kind='progress')
        db.commit()
        rahul = person(db, 2)
        replies['answer'] = '`Karan Shah` shared the dashboard mockups on 3 Dec [1].'
        reply = run(answer.in_dm(db, rahul, 'what did Karan do on the dashboard?'))['reply']
        assert reply.startswith('`Karan Shah` shared') and 'Sources:\n[1] [Geo team' in reply
        replies['answer'] = 'Karan finished the whole project and got promoted.'  # cites nothing: not trusted
        reply = run(answer.in_dm(db, rahul, 'what did Karan do on the dashboard?'))['reply']
        assert reply.startswith('Here is what I have recorded:') and 'promoted' not in reply
        replies['answer'] = answer.NOTHING
        assert run(answer.in_dm(db, rahul, 'what did Karan do on the dashboard?'))['reply'] == answer.NOTHING
        replies['answer'] = 'Mockups shared [1], budget approved [7].'  # a fact number that does not exist is dropped
        reply = run(answer.in_dm(db, rahul, 'what did Karan do on the dashboard?'))['reply']
        assert '[7]' not in reply and '[1]' in reply


def test_a_failing_model_falls_back_to_the_words(ctx, monkeypatch):
    _, sessions = ctx

    async def broken(messages, *, name, **params):
        raise httpx.ConnectError('down')
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', broken)
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Shared the dashboard mockups', 6, ago(3), kind='progress')
        db.commit()
        reply = run(answer.in_dm(db, person(db, 2), 'what did Karan share?'))['reply']
        assert 'Shared the dashboard mockups' in reply


# ---- Embeddings ------------------------------------------------------------------------------------------------

def test_vectors_rank_when_available_and_keywords_work_without_them(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        a = chat_event(db, geo, 'Client wants maps in dark mode', 6, ago(3), kind='request')
        b = chat_event(db, geo, 'Client wants faster maps', 6, ago(3), kind='request')
        db.commit()
        monkeypatch.setenv('KB_EMBEDDINGS', 'local')
        vectors = {a.text: [1.0, 0.0], b.text: [0.0, 1.0], 'what does the client want about speed?': [0.1, 0.9]}
        monkeypatch.setattr(embeddings, 'embed_texts', lambda texts, on_usage=None, question=False: [vectors[t] for t in texts])
        assert embeddings.backfill(db) == 2
        question = 'what does the client want about speed?'
        f = run(retrieve.plan_query(db, person(db, 2), question))
        ranked = retrieve.search(db, person(db, 2), question, f, None, embeddings.embed_one(question))
        assert ranked.events[0].item.id == b.id
        # Embeddings failing: keyword ranking still answers.
        monkeypatch.setattr(embeddings, 'embed_texts', lambda texts, on_usage=None, question=False: None)
        assert run(answer.in_dm(db, person(db, 2), 'what does the client want about maps?'))['reply'] != answer.NOTHING


def test_embedding_providers_fail_softly(monkeypatch):
    monkeypatch.setenv('KB_EMBEDDINGS', 'local')
    monkeypatch.setattr(embeddings.httpx, 'post', lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError('no ollama')))
    assert embeddings.embed_texts(['x']) is None
    monkeypatch.setenv('KB_EMBEDDINGS', 'openai')
    monkeypatch.setattr(llm, 'settings', lambda: ('', '', ''))
    assert not embeddings.available() and embeddings.embed_texts(['x']) is None
    monkeypatch.setattr(llm, 'settings', lambda: ('https://api.example/v1', 'm', 'k'))
    monkeypatch.setattr(llm, 'embed', lambda texts, model, on_usage=None: [[0.5]])  # one vector for two texts: malformed
    assert embeddings.embed_texts(['x', 'y']) is None
    monkeypatch.setenv('KB_EMBEDDINGS', 'off')
    assert embeddings.embed_texts(['x']) is None


def test_backfill_re_embeds_after_a_model_switch(ctx, monkeypatch):
    _, sessions = ctx
    calls = []
    monkeypatch.setenv('KB_EMBEDDINGS', 'openai')
    monkeypatch.setattr(llm, 'settings', lambda: ('https://api.example/v1', 'chat-model', 'key'))
    monkeypatch.setattr(llm, 'embed', lambda texts, model, on_usage=None: (calls.append((model, len(texts))), [[0.1, 0.2] for _ in texts])[1])
    with sessions() as db:
        geo = space(db, 'Geo team', [2])
        for n in range(3):
            chat_event(db, geo, f'fact {n}', 2, ago(n + 1))
        db.add(KbDigest(scope_type='space', scope_id=geo.id, period='day', period_start=datetime(2026, 12, 1), text='a digest', event_count=1))
        db.commit()
        assert embeddings.backfill(db) == 4 and calls == [('text-embedding-3-small', 3), ('text-embedding-3-small', 1)]
        assert embeddings.backfill(db) == 0
        monkeypatch.setenv('KB_EMBEDDINGS_MODEL', 'text-embedding-3-large')
        assert embeddings.backfill(db, limit=2) == 2 and embeddings.backfill(db) == 2
        assert {e.embedding_model for e in db.scalars(select(KbEvent))} == {'openai:text-embedding-3-large/512'}


# ---- Digests ---------------------------------------------------------------------------------------------------

def test_digests_are_written_once_and_again_only_when_their_day_changes(ctx):
    _, sessions = ctx
    today = retrieve.local_today().replace(day=1)  # the days before it belong to a finished month
    noon = lambda days: retrieve._utc(today - timedelta(days=days)) + timedelta(hours=12)
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Agreed on GeoJSON', 6, noon(2))
        chat_event(db, geo, 'Mockups shared', 6, noon(1), kind='progress', project_id=2)
        chat_event(db, geo, 'Said today, not digested yet', 6, noon(0))
        record_event(db, 'Spatial data export pipeline was completed', work_item_id=4, when=noon(1))
        db.commit()
        first = digests.run(db, today)
        assert first['days'] == 3  # two space days, one project day
        days = list(db.scalars(select(KbDigest).where(KbDigest.period == 'day')))
        assert {(d.scope_type, d.period_start.date()) for d in days} == {('space', today - timedelta(days=2)), ('space', today - timedelta(days=1)),
                                                                          ('project', today - timedelta(days=1))}
        project_day = next(d for d in days if d.scope_type == 'project')
        assert 'Spatial data export pipeline' in project_day.text and 'Mockups' not in project_day.text  # records only
        assert first['months'] == 2  # the space's and the project's
        again = digests.run(db, today)
        assert again == {'days': 0, 'months': 0, 'deleted': 0}
        # A late event for a finished day rewrites that day and its month.
        late = chat_event(db, geo, 'Late note about GeoJSON', 6, noon(2))
        late.created_at = datetime.utcnow()
        db.commit()
        third = digests.run(db, today)
        assert third['days'] == 1 and third['months'] == 1
        day = db.scalar(select(KbDigest).where(KbDigest.scope_type == 'space', KbDigest.period == 'day',
                                               KbDigest.period_start == datetime.combine(today - timedelta(days=2), datetime.min.time())))
        assert 'Late note' in day.text and day.event_count == 2 and day.embedding == ''
        # The project's only event is superseded: its digests go.
        for e in db.scalars(select(KbEvent).where(KbEvent.source == 'record')):
            e.superseded_by = e.id
        db.commit()
        assert digests.run(db, today)['deleted'] == 2  # the day's and, with no other day left, the month's


def test_long_ranges_read_digests_within_the_same_visibility(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        ops = space(db, 'Ops desk', [7])
        start = datetime.combine(retrieve.local_today().replace(day=1) - timedelta(days=1), datetime.min.time()).replace(day=1)
        db.add_all([KbDigest(scope_type='space', scope_id=geo.id, period='day', period_start=start + timedelta(days=3), text='- GeoJSON agreed', event_count=1),
                    KbDigest(scope_type='space', scope_id=ops.id, period='day', period_start=start + timedelta(days=3), text='- Ops handover moved', event_count=1),
                    KbDigest(scope_type='project', scope_id=4, period='day', period_start=start + timedelta(days=4), text='- Ops task done', event_count=1),
                    KbDigest(scope_type='project', scope_id=2, period='day', period_start=start + timedelta(days=4), text='- Geo task done', event_count=1)])
        db.commit()
        got = find(db, 2, 'what happened last month?')
        assert {h.item.text for h in got.digests} == {'- GeoJSON agreed', '- Geo task done'}
        reply = run(answer.in_dm(db, person(db, 2), 'what happened last month?'))['reply']
        assert 'GeoJSON agreed' in reply and 'Ops' not in reply
