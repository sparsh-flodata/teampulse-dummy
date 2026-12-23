"""How recorded messages reach the model: batches, context, what happens when it refuses or is down, and counting its cost.
Google and the model are faked (test_knowledge_summarize.py)."""
import asyncio
import json
from datetime import timedelta
import httpx
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from test_google_chat import chat, event, post  # noqa: F401  (fixtures)
from test_knowledge import SPACE, approved_space, at, chat_message, in_space, kb, push  # noqa: F401
from test_knowledge_summarize import FakeModel, ev, message_id, run_now, space  # noqa: F401
from test_workflows import ctx, login, work_body  # noqa: F401
from backend.app.channels import workspace_events as events
from backend.app.core import llm
from backend.app.db.session import Base
from backend.app.models import ChatMessage, ChatSpace, Employee, KbEvent, KbUsage, Project, WorkItem, now
from backend.app.services.knowledge import summarize, usage
from backend.app.services.work import patch_work
from backend.app.schemas import WorkPatch


def say(c, n, text, thread=None, user='users/karan', seconds=None, **extra):
    """In the main line of a space Google Chat gives every message a thread of its own."""
    message = chat_message(n, user, text, when=at(seconds if seconds is not None else 5 + n), **extra)
    message['thread'] = {'name': f'{SPACE}/threads/{thread or f"own{n}"}'}
    push(c, events.CREATED, {'message': message})


def prompts(model):
    return [call['messages'][-1]['content'] for call in model.calls]


def http_error(status, body=''):
    return httpx.HTTPStatusError('refused', request=httpx.Request('POST', 'https://ai'), response=httpx.Response(status, text=body))


def test_the_main_line_is_one_conversation_and_threads_stay_apart(space, monkeypatch):
    c, sessions, _, space_id = space
    say(c, 1, 'Is the vendor API still down?')
    say(c, 2, 'Yes, since this morning')
    say(c, 3, 'Release notes?', thread='t9')
    say(c, 4, 'Drafted them', thread='t9')
    model = FakeModel().install(monkeypatch)
    with sessions() as db:
        run_now(db, space_id)
    assert len(model.calls) == 2
    main, thread = sorted(prompts(model), key=lambda p: 'Release' in p)
    assert 'vendor API' in main and 'since this morning' in main and 'Drafted' not in main
    assert 'Release notes' in thread and 'Drafted' in thread
    # What was read before comes along as context, and can never become a source.
    say(c, 5, 'It is back up')
    model.respond = lambda prompt, ids: {'events': [ev('progress', ids, actor=6, text='The vendor API is back.')]} if len(ids) == 1 else {'events': []}
    with sessions() as db:
        assert run_now(db, space_id) == 1
        assert json.loads(db.scalar(select(KbEvent)).source_ids) == [message_id(db, 5)]
    assert '[earlier]' in prompts(model)[-1] and 'since this morning' in prompts(model)[-1].split('Messages:')[0]


def test_a_message_the_model_refuses_does_not_stop_the_others(space, monkeypatch):
    c, sessions, _, space_id = space
    for n in range(1, 9):
        say(c, n, 'POISON' if n == 3 else f'fact {n}')
    model = FakeModel().install(monkeypatch)

    def respond(prompt, ids):
        if 'POISON' in prompt.split('Messages:')[1]:
            raise http_error(400, 'content_filter')
        return {'events': [ev('progress', [i], actor=6, text=f'Fact {i}.') for i in ids]}
    model.respond = respond
    with sessions() as db:
        assert run_now(db, space_id) == 7  # everything but the refused one, in the first run
        left = [m.text for m in db.scalars(select(ChatMessage).where(ChatMessage.summarized.is_(False)))]
        assert left == ['POISON']
        for _ in range(summarize.GIVE_UP - 1):
            run_now(db, space_id)
        assert not db.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.summarized.is_(False)))
        calls = len(model.calls)
        run_now(db, space_id)
        assert len(model.calls) == calls  # no longer paid for


@pytest.mark.parametrize('status', [401, 429, 500])
def test_an_outage_costs_one_call_and_loses_nothing(space, monkeypatch, status):
    c, sessions, _, space_id = space
    for n in range(1, 5):
        say(c, n, f'fact {n}', thread=f'pair{n % 2}')
    model = FakeModel().install(monkeypatch)
    model.fail = http_error(status)
    with sessions() as db:
        for _ in range(4):
            assert run_now(db, space_id) == 0
        assert len(model.calls) == 4
        assert db.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.summarized.is_(False))) == 4


def test_a_model_without_json_schemas_still_works(space, monkeypatch):
    c, sessions, _, space_id = space
    say(c, 1, 'Extraction is done')
    model = FakeModel().install(monkeypatch)
    monkeypatch.setattr(summarize, '_plain_json', set())
    plain = model.__call__

    async def picky(messages, *, name, **params):
        if 'response_format' in params:
            raise http_error(400, "Unsupported parameter: 'response_format.json_schema'")
        assert 'source_message_ids' in messages[0]['content']  # the schema is told in words
        return await plain(messages, name=name, **params)
    monkeypatch.setattr(llm, 'chat_json', picky)
    model.respond = lambda prompt, ids: {'events': [ev('completion_claim', ids, actor=6, text='Karan finished extraction.')]}
    with sessions() as db:
        assert run_now(db, space_id) == 1


def test_long_messages_are_cut_and_batches_have_a_size(space, monkeypatch):
    c, sessions, _, space_id = space
    for n in range(1, 21):
        say(c, n, 'x' * 9000)
    model = FakeModel().install(monkeypatch)
    with sessions() as db:
        run_now(db, space_id)
    assert len(model.calls) > 1 and max(len(p) for p in prompts(model)) < summarize.CHARS + 25000
    assert sum(p.count('[msg ') for p in prompts(model)) == 20


def test_an_old_member_list_is_renewed_before_summarizing(space, monkeypatch):
    c, sessions, _, space_id = space
    say(c, 1, 'Extraction is done')
    model = FakeModel().install(monkeypatch)
    with sessions() as db:
        db.get(ChatSpace, space_id).members_synced_at = now() - timedelta(hours=2)
        db.commit()
        run_now(db, space_id)
    assert 'Document extraction workflow (task 6)' in prompts(model)[0]


def test_a_project_named_in_a_message_is_linked_without_telling_the_model(space, monkeypatch):
    c, sessions, _, space_id = space
    with sessions() as db:
        db.add(Project(id=900, name='Payroll restructure', team_id=1))
        db.commit()
        secret = db.scalar(select(Project.id).where(Project.name == 'Payroll restructure'))
    say(c, 1, 'The payroll restructure starts in May')
    model = FakeModel().install(monkeypatch)
    model.respond = lambda prompt, ids: {'events': [ev('decision', ids, actor=6, text='It starts in May.')]}
    with sessions() as db:
        run_now(db, space_id)
        assert db.scalar(select(KbEvent)).project_id == secret
    assert 'Payroll restructure (project' not in prompts(model)[0]


def test_a_question_to_the_bot_is_not_a_fact(space, monkeypatch):
    c, sessions, _, space_id = space
    say(c, 1, '@TeamPulse what did we decide about the export?',
        annotations=[{'type': 'USER_MENTION', 'userMention': {'user': {'name': 'users/app', 'type': 'BOT'}}}])
    model = FakeModel().install(monkeypatch)
    with sessions() as db:
        run_now(db, space_id)
        assert not model.calls and db.scalar(select(ChatMessage)).text  # kept as context, not read as news


def test_dates_are_local_and_sentences_stay_whole():
    from datetime import datetime
    # 19:30 UTC on Tuesday is 01:00 on Wednesday in India: "tomorrow" is Thursday.
    assert '[Wed 2026-12-23 01:00]' in summarize.line(1, 'Karan (employee 6)', datetime(2026, 12, 22, 19, 30), 'moved to tomorrow')
    assert summarize._sentence('Priya agreed with Dr. Rao to drop Mongo.') == 'Priya agreed with Dr. Rao to drop Mongo.'
    long = summarize._sentence('One fact. ' + 'word ' * 100)
    assert len(long) <= summarize.TEXT_LIMIT + 1 and long.endswith('…')


def test_an_older_message_does_not_replace_a_newer_fact(space, monkeypatch):
    c, sessions, _, space_id = space
    say(c, 1, 'The deadline is Monday', seconds=100)
    model = FakeModel().install(monkeypatch)
    model.respond = lambda prompt, ids: {'events': [ev('deadline_change', ids, actor=6, text='The deadline is Monday.')]}
    with sessions() as db:
        run_now(db, space_id)
        monday = db.scalar(select(KbEvent.id))
    say(c, 2, 'The deadline is Friday', seconds=50)  # sent earlier, delivered late
    model.respond = lambda prompt, ids: {'events': [ev('deadline_change', ids, actor=6, text='The deadline is Friday.', supersedes=monday)]}
    with sessions() as db:
        run_now(db, space_id)
        assert db.get(KbEvent, monday).superseded_by is None


def test_reopening_a_task_makes_its_completion_history(ctx):
    _, sessions = ctx
    with sessions() as db:
        karan, work = db.get(Employee, 6), db.get(WorkItem, 6)
        patch_work(db, karan, work, WorkPatch(status='Completed'))
        db.commit()
        done = db.scalar(select(KbEvent).where(KbEvent.kind == 'task_completed'))
        patch_work(db, karan, work, WorkPatch(status='In Progress'))
        db.commit()
        db.refresh(done)
        assert db.get(KbEvent, done.superseded_by).kind == 'status_changed'


def test_counting_does_not_hold_a_lock_while_the_model_works(tmp_path):
    """Two questions in one space: the second must not wait for the first one's answer."""
    engine = create_engine(f'sqlite:///{tmp_path / "usage.sqlite"}', connect_args={'timeout': 1})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as first, sessions() as second:
        usage.tracker(first, None, 'query')({'prompt_tokens': 5})
        first.scalar(select(func.count(KbUsage.id)))  # the first question goes on and waits for the model ...
        usage.tracker(second, None, 'query')({'prompt_tokens': 7})  # ... and the second counts at once
    with sessions() as db:
        assert [(r.calls, r.tokens_in) for r in db.scalars(select(KbUsage))] == [(2, 12)]
    engine.dispose()


def test_a_reply_without_content_is_still_counted(monkeypatch):
    async def refusal(messages, params=None, **kw):
        return {'choices': [{'message': {'content': None}}], 'usage': {'prompt_tokens': 9}}
    monkeypatch.setattr(llm, '_chat_completion', refusal)
    seen = []
    with pytest.raises(summarize.BatchRefused):
        asyncio.run(summarize._ask([{'role': 'system', 'content': ''}], seen.append))
    assert seen == [{'prompt_tokens': 9}]


def test_knowledge_jobs_do_not_run_in_the_workflow_tick():
    import inspect
    from backend.app import main
    assert 'knowledge' not in inspect.getsource(main.workflow_tick) and 'jobs.run' in inspect.getsource(main.knowledge_tick)
