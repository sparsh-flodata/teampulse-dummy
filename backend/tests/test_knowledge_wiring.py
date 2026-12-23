"""How the knowledge base is reached: questions in a recorded space, `ask knowledge:` in a DM, the tick's pacing.
Google and the model are faked (see test_knowledge.py for the fixtures)."""
import json
import httpx
from sqlalchemy import select
from test_google_chat import chat, event, post  # noqa: F401
from test_knowledge import SPACE, approved_space, in_space, kb  # noqa: F401
from test_workflows import ctx, login  # noqa: F401
from backend.app.core import llm
from backend.app.models import ChatSpace, KbEvent, KbLink, PermissionOverride, now
from backend.app.services.knowledge import jobs


def _fact(db, space_id, text, kind='decision', actor=6):
    e = KbEvent(kind=kind, source='chat', occurred_at=now(), actor_employee_id=actor, space_id=space_id, text=text,
                thread_key=f'{SPACE}/threads/t1', source_ids='[]')
    db.add(e)
    db.flush()
    db.add(KbLink(event_id=e.id, entity_type='space', entity_id=space_id, role='about'))
    db.commit()
    return e.id


def test_a_question_in_a_recorded_space_is_answered_from_the_space(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    with sessions() as db:
        _fact(db, space_id, 'The team decided to export maps as GeoJSON only.')
    reply = post(c, in_space('MESSAGE', 'karan@teampulse.local', 'what did we decide about the export format?',
                             name='spaces/erp/messages/q1')).json()['text']
    assert 'GeoJSON' in reply and 'Message me directly' not in reply


def test_a_question_in_an_unrecorded_space_gets_the_privacy_reply(kb):
    c, sessions, _, _ = kb
    post(c, in_space('ADDED_TO_SPACE', 'rahul@teampulse.local'))
    reply = post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'what did we decide about the export format?')).json()['text']
    assert 'Message me directly' in reply


def test_without_knowledge_view_a_question_is_not_answered(kb):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    with sessions() as db:
        _fact(db, space_id, 'The team decided to export maps as GeoJSON only.')
        db.add(PermissionOverride(employee_id=6, resource='knowledge', action='view', effect='deny'))
        db.commit()
    reply = post(c, in_space('MESSAGE', 'karan@teampulse.local', 'what did we decide about the export format?',
                             name='spaces/erp/messages/q2')).json()['text']
    assert 'GeoJSON' not in reply and 'Message me directly' in reply


def _routing(monkeypatch, command):
    """The model routes the DM to `command`; every other model call fails (plain fallbacks take over)."""
    monkeypatch.setattr(llm, 'configured', lambda: True)

    async def fake(messages, *, name, **params):
        if name == 'intent_route':
            return json.dumps({'command': command})
        raise httpx.ConnectError('no model in tests')
    monkeypatch.setattr(llm, 'chat_json', fake)


def test_ask_knowledge_in_a_dm_answers_from_spaces_the_person_is_in(kb, monkeypatch):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    from backend.app.models import ChatSpaceMember
    with sessions() as db:
        _fact(db, space_id, 'The team decided to export maps as GeoJSON only.')
        db.add(ChatSpaceMember(space_id=space_id, google_user='users/karan', employee_id=6))
        db.commit()
    _routing(monkeypatch, 'ask knowledge: what did we decide about the export format?')
    reply = post(c, event('MESSAGE', 'karan@teampulse.local', 'what did we decide about the export format?',
                          name='spaces/karan/messages/k1')).json()
    assert 'GeoJSON' in json.dumps(reply)
    # Priya is not in the space: the knowledge base has nothing for her, so the assistant answers instead.
    _routing(monkeypatch, 'ask knowledge: what did we decide about the export format?')
    reply = post(c, event('MESSAGE', 'priya@teampulse.local', 'what did we decide about the export format?',
                          name='spaces/priya/messages/p1')).json()
    assert 'GeoJSON' not in json.dumps(reply)


def test_model_backed_steps_are_paced(kb, monkeypatch):
    c, sessions, _, fake = kb
    approved_space(c, sessions, fake)
    calls = []
    from backend.app.services.knowledge import digests, embeddings, summarize
    monkeypatch.setattr(summarize, 'run', lambda db: calls.append('summaries'))
    monkeypatch.setattr(embeddings, 'backfill', lambda db: calls.append('embeddings'))
    monkeypatch.setattr(digests, 'run', lambda db: calls.append('digests'))
    jobs._last_run.clear()
    with sessions() as db:
        jobs.run(db)
        jobs.run(db)
    assert calls == ['summaries', 'embeddings', 'digests']


def test_model_use_is_counted_per_space_and_shown_to_administrators(kb, monkeypatch):
    c, sessions, _, fake = kb
    space_id = approved_space(c, sessions, fake)
    with sessions() as db:
        _fact(db, space_id, 'The team decided to export maps as GeoJSON only.')
    replies = {'intent_route_space': {'command': None}, 'kb_query': {}, 'kb_answer': {'answer': 'Maps are exported as GeoJSON only [1].'},
               'kb_summarize': {'events': []}}
    monkeypatch.setattr(llm, 'configured', lambda: True)

    async def provider(messages, params=None, **kw):  # below chat_json, so its usage reporting really runs
        name = (kw.get('langsmith_extra') or {}).get('name')
        return {'choices': [{'message': {'content': json.dumps(replies[name])}}], 'usage': {'prompt_tokens': 100, 'completion_tokens': 10}}
    monkeypatch.setattr(llm, '_chat_completion', provider)
    reply = post(c, in_space('MESSAGE', 'karan@teampulse.local', 'what did we decide about the export format?',
                             name='spaces/erp/messages/u1')).json()['text']
    assert 'GeoJSON' in reply and 'Sources' in reply
    from backend.app.models import KbUsage
    with sessions() as db:
        rows = {(r.space_id, r.kind): (r.calls, r.tokens_in, r.tokens_out) for r in db.scalars(select(KbUsage))}
    assert rows[(space_id, 'query')] == (1, 100, 10) and rows[(space_id, 'answer')] == (1, 100, 10)
    login(c)
    space = next(s for s in c.get('/api/knowledge/spaces').json() if s['id'] == space_id)
    assert space['usage_30d'] == {'calls': 2, 'tokens_in': 200, 'tokens_out': 20}
    assert c.get('/api/knowledge/status').json()['usage_30d_unassigned'] == {'calls': 0, 'tokens_in': 0, 'tokens_out': 0}


def test_recording_notices_link_to_the_settings_page(kb):
    c, sessions, _, _ = kb
    post(c, in_space('MESSAGE', 'rahul@teampulse.local', 'record this space'))
    login(c)
    notices = [n for n in c.get('/api/state').json()['notifications'] if 'asks to record' in n['message']]
    assert notices and notices[0]['link'] == '/settings#group-chat-recording'
    login(c, 'rahul')
    assert all(n['link'] is None for n in c.get('/api/state').json()['notifications'])
