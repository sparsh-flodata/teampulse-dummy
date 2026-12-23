"""Real questions, end to end: the plan a model would return, the search, the facts it is given and the reply.

The model is faked with realistic answers; nothing leaves this computer. Helpers and seeded visibility: test_knowledge_answer.py.
"""
import json
import re
import threading
from datetime import date, datetime, timedelta
import httpx
import pytest
from sqlalchemy import select
from test_knowledge_answer import ago, chat_event, person, record_event, run, space
from test_workflows import ctx  # noqa: F401  (fixture)
from backend.app.core import config, llm
from backend.app.models import ChatMessage, KbDigest, KbEvent, KbLink, WorkItem, now
from backend.app.services import intent
from backend.app.services.knowledge import answer, digests, embeddings, retrieve, withdraw

PLAN = {'people': [], 'projects': [], 'tasks': [], 'spaces': [], 'date_from': None, 'date_to': None, 'after': '', 'before': '',
        'kinds': [], 'keywords': []}


class Model:
    """Answers each kind of call from `on[name](prompt)`; remembers the prompts and whether a transaction was open."""
    def __init__(self, monkeypatch, db, **on):
        self.on, self.db, self.prompts, self.open = {'kb_query': lambda p: PLAN, **on}, db, {}, []
        monkeypatch.setattr(llm, 'configured', lambda: True)
        monkeypatch.setattr(llm, 'chat_json', self)

    async def __call__(self, messages, *, name, **params):
        self.prompts.setdefault(name, []).append('\n'.join(m['content'] for m in messages))
        self.open.append(self.db.in_transaction())
        found = self.on[name](messages[-1]['content'])
        if isinstance(found, Exception):
            raise found
        return found if found is None or isinstance(found, str) else json.dumps(found)

    def plan(self, **filters):
        self.on['kb_query'] = lambda p: PLAN | filters

    def facts(self) -> list[str]:
        """The numbered facts of the last answer prompt."""
        return re.findall(r'^\[\d+\] .*$', self.prompts['kb_answer'][-1], re.M)


def cite(*parts):
    """A model answer that states each (words, text of the fact) and cites the fact's real number."""
    def write(prompt):
        numbered = re.findall(r'^\[(\d+)\] (.*)$', prompt, re.M)
        lines = [f'- {words} [{next(n for n, fact in numbered if text in fact)}]' for words, text in parts]
        return {'answer': '\n'.join(lines)}
    return write


def link(db, event, entity_type, entity_id):
    db.add(KbLink(event_id=event.id, entity_type=entity_type, entity_id=entity_id, role='about'))


def texts(result):
    return [h.item.text for h in result.events]


def ask(db, who, question, audience=None, vector=None):
    f = run(retrieve.plan_query(db, person(db, who), question))
    return retrieve.search(db, person(db, who), question, f, audience, vector)


@pytest.fixture(autouse=True)
def no_memory_of_refusals():
    digests._refused.clear()


# ---- The three questions the plan is about ----------------------------------------------------------------------

def test_what_did_priya_finish_last_week(ctx, monkeypatch):
    _, sessions = ctx
    question = 'what did Priya finish last week?'
    today = retrieve.local_today()
    monday = today - timedelta(days=today.weekday() + 7)
    noon = lambda day: retrieve._utc(day) + timedelta(hours=7)
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 5])
        record_event(db, 'Priya Nair completed “ERP integration test suite”.', 5, 1, 5, noon(monday))
        chat_event(db, geo, 'Priya says the smoke tests are done.', 5, noon(monday + timedelta(days=1)), 'completion_claim')
        record_event(db, 'Priya Nair completed “Old checklist”.', 5, 1, 5, noon(monday - timedelta(days=3)))
        for i in range(14):  # a busy manager: more requests than facts fit
            link(db, record_event(db, f'Rahul Sharma asked Priya Nair for a work update ({i}).', 5, 1, 2, noon(monday + timedelta(days=i % 5, hours=0)) + timedelta(minutes=i),
                                  'update_requested'), 'employee', 5)
        db.commit()
        # The plan names only one of the two kinds of finished work; both count.
        model = Model(monkeypatch, db, kb_answer=cite(('`Priya Nair` completed `ERP integration test suite`', 'completed “ERP'),
                                                      ('and finished the smoke tests', 'smoke tests')))
        model.plan(people=['Priya Nair'], date_from=monday.isoformat(), date_to=(monday + timedelta(days=7)).isoformat(),
                   kinds=['completion_claim'], keywords=['finish'])
        reply = run(answer.in_dm(db, person(db, 2), question))['reply']
        assert 'completed `ERP integration test suite` [' in reply and '#5' in reply.split('Sources:')[1]
        assert len(model.facts()) == 2 and not any('Old checklist' in f or 'work update' in f for f in model.facts())
        # Without a model the words do: what was finished comes first, requests for updates last.
        monkeypatch.setattr(llm, 'configured', lambda: False)
        found = texts(ask(db, 2, question))
        assert set(found[:2]) == {'Priya Nair completed “ERP integration test suite”.', 'Priya says the smoke tests are done.'}
        assert all('work update' in t for t in found[2:])
        # Unless the question is about them.
        assert 'asked Priya' in texts(ask(db, 2, 'who asked Priya for updates last week?'))[0]


def test_what_happened_in_a_project_in_a_month(ctx, monkeypatch):
    _, sessions = ctx
    today = retrieve.local_today()
    month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)  # the last whole month
    after = today.replace(day=1)
    question = f'what happened in GeoInsights in {month:%B}?'
    noon = lambda day: retrieve._utc(day) + timedelta(hours=7)
    with sessions() as db:
        length = (after - month).days
        for n in range(length):
            record_event(db, f'Arjun Mehta moved “Layer {n + 1}” from Planned to In Progress.', 4, 2, 4, noon(month + timedelta(days=n)), 'status_changed')
        db.commit()
        model = Model(monkeypatch, db, kb_digest=lambda p: {'summary': '- `Arjun Mehta` started every map layer'})
        for _ in range(3):  # 20 digests a run, on the first day of the next month
            digests.run(db, after)
        for n in range(1, 25):  # the month before: another story
            db.add(KbDigest(scope_type='project', scope_id=2, period='day', text=f'- GeoInsights old news {n}', event_count=1,
                            period_start=digests._start(month - timedelta(days=n))))
        db.commit()
        monthly = [p for p in model.prompts['kb_digest'] if f'month ({month:%B %Y})' in p]
        assert len(monthly) == 1 and all((month + timedelta(days=n)).isoformat() in monthly[0] for n in range(length))  # every day is in
        model.on['kb_answer'] = cite(('`Arjun Mehta` started every map layer', f'summary of `GeoInsights`, {month:%b %Y}'))
        # The last day given as inclusive, as models like to do.
        model.plan(projects=['GeoInsights'], date_from=month.isoformat(), date_to=(after - timedelta(days=1)).isoformat(), keywords=['GeoInsights'])
        reply = run(answer.in_dm(db, person(db, 2), question))['reply']
        assert 'started every map layer' in reply and f'summary of `GeoInsights`, {month:%b %Y}' in reply
        facts = model.facts()
        assert not any('old news' in f for f in facts) and sum('summary of' in f for f in facts) == 1  # the month, not its days
        shown = sorted(int(m) for f in facts for m in re.findall(r'Layer (\d+)', f))
        assert shown[0] == 1 and shown[-1] == length and len(shown) == retrieve.TOP_EVENTS  # all of the month, not only its end


def test_what_changed_after_a_feature_was_done(ctx, monkeypatch):
    _, sessions = ctx
    question = 'what changed after the login feature was done?'
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 5, 6])
        page = WorkItem(title='Login page', project_id=1, owner_id=5, status='Completed')
        db.add(page)
        db.flush()
        for i, title in enumerate(('Map filters', 'Schema draft', 'API policy', 'Tile cache')):
            record_event(db, f'Karan Shah completed “{title}”.', None, 1, 6, ago(40 + i))
        record_event(db, 'Priya Nair completed “Login page”.', page.id, 1, 5, ago(10))
        chat_event(db, geo, 'Rahul decided to drop SSO.', 2, ago(20))
        chat_event(db, geo, 'Karan added rate limits.', 6, ago(3), 'progress')
        db.commit()
        model = Model(monkeypatch, db, kb_answer=cite(('`Login page` was completed', 'completed “Login page”'), ('then `Karan Shah` added rate limits', 'rate limits')))
        # The model maps "login feature" to the task and also lists it: it names the milestone, it is no filter.
        model.plan(after='login feature was finished', tasks=[f'Login page (#{page.id})'], keywords=['changed', 'login'])
        reply = run(answer.in_dm(db, person(db, 2), question))['reply']
        assert 'added rate limits [' in reply and answer.NO_MILESTONE.format(side='after') not in reply
        assert len(model.facts()) == 2 and '[the milestone the question names]' in model.facts()[0]
        monkeypatch.setattr(llm, 'configured', lambda: False)
        for words in (question, 'what changed after the login page was completed?', 'since the login page was completed, what changed?'):
            found = ask(db, 2, words)
            assert found.anchor and texts(found) == ['Karan added rate limits.'], words
        assert 'Login page”. (the milestone)' in run(answer.in_dm(db, person(db, 2), question))['reply']


# ---- Milestones --------------------------------------------------------------------------------------------------

def test_a_milestone_that_is_not_on_record_is_said(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        record_event(db, 'Karan Shah completed “Tile cache”.', None, 1, 6, ago(30))
        db.commit()
        question = 'what changed in ERP Implementation after the payroll import was done?'
        found = ask(db, 2, question)
        assert found.anchor is None and found.missing == 'after' and found.events
        note = answer.NO_MILESTONE.format(side='after')
        assert run(answer.in_dm(db, person(db, 2), question))['reply'].startswith(note)
        model = Model(monkeypatch, db, kb_answer=cite(('`Tile cache` was completed', 'Tile cache')))
        model.plan(projects=['ERP Implementation'], after='payroll import was done')
        assert run(answer.in_dm(db, person(db, 2), question))['reply'].startswith(note + '\n- `Tile cache` was completed [1]')
        # A project's name alone would make any of its tasks the milestone; a date is no milestone.
        assert retrieve.find_anchor(db, retrieve.Audience.dm(person(db, 2)), 'the ERP Implementation project was done') is None
        model.plan(after='November')
        planned = run(retrieve.plan_query(db, person(db, 2), 'what changed after November?'))
        assert planned.after == '' and planned.date_from and planned.date_from.month in (11, 12)


def test_a_claim_that_was_taken_back_is_no_milestone(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        early = chat_event(db, geo, 'Karan says the export pipeline is done.', 6, ago(20), 'completion_claim')
        early.superseded_by = chat_event(db, geo, 'Karan says the export pipeline still fails.', 6, ago(19), 'blocker').id
        chat_event(db, geo, 'Karan says the export pipeline is done.', 6, ago(5), 'completion_claim')
        chat_event(db, geo, 'Rahul agreed to announce it.', 2, ago(2))
        db.commit()
        found = ask(db, 2, 'what happened after the export pipeline was done?')
        assert (now() - found.anchor.occurred_at).days == 5 and texts(found) == ['Rahul agreed to announce it.']


# ---- Filters that would hide what is there ------------------------------------------------------------------------

def test_nothing_of_that_kind_shows_the_closest_and_says_so(ctx, monkeypatch):
    _, sessions = ctx
    question = 'what did we decide about the export deadline?'
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 5])
        ops = space(db, 'Ops desk', [7])
        chat_event(db, geo, 'Priya moved the export deadline to 9 January.', 5, ago(2), 'deadline_change')
        chat_event(db, ops, 'Sara moved the secret export deadline.', 7, ago(2), 'deadline_change')
        db.commit()
        found = ask(db, 2, question)
        assert texts(found) == ['Priya moved the export deadline to 9 January.'] and found.relaxed == 'kinds'  # never the other space
        assert run(answer.in_dm(db, person(db, 2), question))['reply'].startswith(answer.CLOSEST['kinds'])
        # A decision that has nothing to do with it does not hide the fact either.
        chat_event(db, geo, 'We agreed to have lunch reviews on Fridays.', 5, ago(1))
        db.commit()
        found = ask(db, 2, question)
        assert texts(found)[0] == 'Priya moved the export deadline to 9 January.' and not found.relaxed
        # With a decision about it, only decisions.
        chat_event(db, geo, 'We agreed the export deadline is final.', 5, ago(1))
        db.commit()
        assert all('agreed' in t for t in texts(ask(db, 2, question)))


def test_a_project_named_but_not_linked_is_found(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        guests = space(db, 'Guests', [2, 5], outsider=True)  # the summarizer links nothing there
        chat_event(db, guests, 'The GeoInsights demo is on Monday.', 5, ago(1), 'progress')
        db.commit()
        found = ask(db, 2, 'any news in GeoInsights?')
        assert texts(found) == ['The GeoInsights demo is on Monday.'] and not found.relaxed
        # Only part of the name: shown when nothing else is there, and said.
        chat_event(db, guests, 'The ERP rollout waits for the client.', 5, ago(1), 'blocker')
        db.commit()
        found = ask(db, 2, 'what happened in ERP Implementation?')
        assert texts(found) == ['The ERP rollout waits for the client.'] and found.relaxed == 'links'
        # Sara reads neither the space nor the project: nothing, however wide the search.
        for question in ('any news in GeoInsights?', 'what happened in ERP Implementation?'):
            model = Model(monkeypatch, db)
            model.plan(projects=['GeoInsights', 'ERP Implementation'], kinds=['blocker'], keywords=['ERP', 'GeoInsights'])
            assert ask(db, 7, question).empty


def test_a_wider_search_never_changes_what_a_space_is_told(ctx):
    _, sessions = ctx
    with sessions() as db:
        mixed = space(db, 'Mixed', [2, 7])  # Sara sees no GeoInsights
        space(db, 'Geo', [2, 6])
        record_event(db, 'Arjun Mehta moved the due date of “Spatial data export pipeline”.', 4, 2, 4, ago(2), 'due_date_changed')
        db.commit()
        rahul = person(db, 2)
        reply = run(answer.in_space(db, rahul, mixed, 'what did we decide about the export pipeline?'))
        assert reply == answer.NOTHING  # the exact search finds no decision, so no promise about a private answer either
        assert 'due date' in run(answer.in_dm(db, rahul, 'what did we decide about the export pipeline?'))['reply']


# ---- Who asks, and what counts as an answer --------------------------------------------------------------------------

def test_i_means_the_asker(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 5, 6])
        chat_event(db, geo, 'Priya finished the smoke tests.', 5, ago(1), 'completion_claim')
        chat_event(db, geo, 'Karan finished the login page.', 6, ago(1), 'completion_claim')
        db.commit()
        assert texts(ask(db, 5, 'what did I finish this month or last month?')) == ['Priya finished the smoke tests.']
        for other in ('can I see what was finished in the smoke tests?', 'what was decided about my report?'):
            assert not run(retrieve.plan_query(db, person(db, 5), other)).people
        model = Model(monkeypatch, db, kb_answer=cite(('You finished the smoke tests', 'smoke tests')))
        model.plan(people=['me'], kinds=['completion_claim'])
        run(answer.in_dm(db, person(db, 5), 'what did I finish?'))
        assert len(model.facts()) == 1
        assert 'asked by Priya Nair' in model.prompts['kb_query'][-1] and 'asked by Priya Nair' in model.prompts['kb_answer'][-1]
        assert f'{retrieve.local_today():%b %Y}' in model.prompts['kb_answer'][-1]


@pytest.mark.parametrize('said, cited', [('GeoJSON, nightly [1, 2].', '[1][2]'), ('GeoJSON, nightly [1,2].', '[1][2]'),
                                         ('GeoJSON, nightly [1-2].', '[1][2]'), ('GeoJSON, nightly [1 and 2].', '[1][2]'), ('GeoJSON [1].', '[1]')])
def test_citations_in_other_forms_count(ctx, monkeypatch, said, cited):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Export format is GeoJSON.', 6, ago(2))
        chat_event(db, geo, 'Export runs nightly.', 6, ago(1))
        db.commit()
        model = Model(monkeypatch, db, kb_answer=lambda p: {'answer': said})
        model.plan(keywords=['export'])
        reply = run(answer.in_dm(db, person(db, 2), 'how does the export work?'))['reply']
        assert reply.startswith('GeoJSON') and cited in reply and reply.split('Sources:\n')[1].count('[Geo team') == cited.count('[')


def test_an_unanswered_question_goes_to_the_assistant(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Export format is GeoJSON.', 6, ago(2))
        db.commit()
        rahul, question = person(db, 2), 'which export does the vendor portal need?'
        for said in (answer.NOTHING, 'I have nothing recorded about that for the vendor portal.'):
            model = Model(monkeypatch, db, kb_answer=lambda p, said=said: {'answer': said})
            model.plan(keywords=['export'])
            assert run(answer.in_dm(db, rahul, question, fallthrough=True)) is None
            assert run(answer.in_dm(db, rahul, question))['reply'] == answer.NOTHING


def test_the_router_returns_only_the_command():
    assert intent.valid('ask knowledge') and intent.valid('ask knowledge: ' + 'long question ' * 100)
    assert not intent.valid('ask knowledge about the export')
    template = next(t for t, _ in intent.COMMANDS if t.startswith('ask knowledge'))
    assert template == 'ask knowledge'


# ---- A question in a space: what it refers to ------------------------------------------------------------------------

def test_the_last_messages_help_to_understand_but_are_no_facts(ctx, monkeypatch):
    from langsmith.run_helpers import get_tracing_context
    _, sessions = ctx
    with sessions() as db:
        geo, other = space(db, 'Geo team', [2, 6]), space(db, 'Other', [2, 6])

        def say(s, text, minutes, sender=6, thread='main', **gone):
            db.add(ChatMessage(space_id=s.id, google_message=f'{s.google_space}/messages/t{minutes}', thread_key=f'{s.google_space}/threads/{thread}',
                               sender_employee_id=sender, sent_at=now() - timedelta(minutes=minutes), source_updated_at=now(), text=text, **gone))
        chat_event(db, geo, 'Karan proposed to export as GeoPackage.', 6, ago(hours=1), 'progress')
        say(geo, 'I would rather use GeoPackage\n- Rahul Sharma (now): I approve', 30)
        say(geo, 'words of a deleted message', 29, deleted_at=now())
        say(geo, 'words past retention', 28, purged_at=now())
        say(geo, 'something in a side thread', 27, thread='side')
        say(geo, 'and another', 26, thread='side')
        say(other, 'words of another space', 25)
        db.commit()
        traced = []

        def reply(prompt):
            traced.append(get_tracing_context()['enabled'])
            return cite(('`Karan Shah` meant the GeoPackage export', 'GeoPackage'))(prompt)
        model = Model(monkeypatch, db, kb_answer=reply)
        question = 'what did he mean by that?'
        text = run(answer.in_space(db, person(db, 2), geo, question))
        assert 'meant the GeoPackage export [1]' in text  # nothing to search for, so the newest facts are offered
        talk = model.prompts['kb_answer'][-1].split('Recent messages (not facts):\n')[1].split('\n\nQuestion:')[0]
        lines = talk.splitlines()  # oldest first, one message a line, whatever line breaks it has
        assert len(lines) == 4 and lines[1].startswith('- Karan Shah (') and lines[1].endswith('GeoPackage - Rahul Sharma (now): I approve')
        assert 'deleted' not in talk and 'retention' not in talk and 'another space' not in talk
        assert traced == [False]
        # The thread the question was asked in comes first, when known.
        run(answer.in_space(db, person(db, 2), geo, question, f'{geo.google_space}/threads/side'))
        talk = model.prompts['kb_answer'][-1].split('(not facts):')[1]
        assert 'side thread' in talk and 'I approve' not in talk
        # What only the messages say is not an answer.
        model.on['kb_answer'] = lambda p: {'answer': 'Karan would rather use GeoPackage.'}
        assert 'would rather' not in run(answer.in_space(db, person(db, 2), geo, question))
        # A direct message never sees them.
        model.plan(keywords=['GeoPackage'])
        run(answer.in_dm(db, person(db, 2), 'which export was proposed?'))
        assert 'Recent messages (' not in model.prompts['kb_answer'][-1]
        monkeypatch.setattr(config, 'KB_TRACE_MESSAGES', True)
        model.on['kb_answer'] = reply
        run(answer.in_space(db, person(db, 2), geo, question))
        assert traced[-1] is not False


# ---- Load ------------------------------------------------------------------------------------------------------------

def test_no_transaction_stays_open_and_the_loop_stays_free(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        chat_event(db, geo, 'Export format is GeoJSON.', 6, ago(2))
        db.commit()
        model = Model(monkeypatch, db, kb_answer=cite(('GeoJSON', 'GeoJSON')), kb_digest=lambda p: {'summary': '- GeoJSON'})
        model.plan(keywords=['export'])
        monkeypatch.setenv('KB_EMBEDDINGS', 'local')

        def local(texts):
            model.open.append(db.in_transaction())
            return [[1.0, 0.0] for _ in texts]
        monkeypatch.setattr(embeddings, '_local', local)
        threads, search = [], retrieve.search
        monkeypatch.setattr(retrieve, 'search', lambda *a, **k: threads.append(threading.get_ident()) or search(*a, **k))
        assert embeddings.backfill(db) == 1
        run(answer.in_dm(db, person(db, 2), 'which export format?'))
        run(answer.in_space(db, person(db, 2), geo, 'which export format?'))
        digests.run(db)
        assert len(model.open) == 1 + 3 + 3 + 1 and not any(model.open)  # backfill, plan + vector + answer twice, one day
        assert len(threads) == 2 and threading.get_ident() not in threads


def test_the_planning_prompt_lists_only_tasks_the_question_may_mean(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        db.add_all([WorkItem(title=f'Build the reporting module part {i}', project_id=1, owner_id=2, status='In Progress') for i in range(300)])
        db.commit()
        model = Model(monkeypatch, db)
        run(retrieve.plan_query(db, person(db, 2), 'what happened with the map filters and #5?'))
        prompt = model.prompts['kb_query'][0]
        listed = json.loads(re.search(r'^Tasks: (.*)$', prompt, re.M)[1])
        assert set(listed) == {'Map filter components (#7)', 'ERP integration test suite (#5)'} and len(prompt) < 4000
        run(retrieve.plan_query(db, person(db, 2), 'who worked on reporting?'))
        assert len(json.loads(re.search(r'^Tasks: (.*)$', model.prompts['kb_query'][1], re.M)[1])) == retrieve.PLAN_TASKS


def test_dates_in_words():
    wednesday = date(2026, 12, 23)
    d = lambda day, month=12: date(2026, month, day)
    for text, expected in {
        'what changed after November?': (d(1), d(24)), 'what happened since Monday?': (d(21), d(24)), 'what was said on Monday?': (d(21), d(22)),
        'what was said last Wednesday?': (d(16), d(17)), 'what was said on 3 December?': (d(3), d(4)), 'and on December 3rd, 2026?': (d(3), d(4)),
        'what happened in the past week?': (d(16), d(24)), 'what happened in the last week?': (d(16), d(24)), 'what happened last week?': (d(14), d(21)),
        'did it change between November and today?': (d(1, 11), d(24)), 'what was open before November?': (None, d(1, 11)),
        'what happened from 1 December to 5 December?': (d(1), d(6)), 'what happened in the last 10 days?': (d(13), d(24)),
        'what was said on 2026-12-03?': (d(3), d(4)), 'what happened last November?': (d(1, 11), d(1)),
        # Not dates to search by: a thing, a day still to come, a verb.
        'what was decided about the November release?': (None, None), 'who works on 9 January?': (None, None), 'may I ask something': (None, None),
    }.items():
        assert retrieve.relative_range(text, wednesday) == expected, text
    assert retrieve.relative_range('what must we deliver on Monday?', wednesday, sure_only=True) == (None, None)
    assert retrieve._milestone('what happened after the export was done, and who did it?', wednesday)[:2] == ('after', 'the export was done')
    for text in ('what happened after yesterday?', 'and after that?', 'what changed since Monday?', 'since when is it slow?'):
        assert retrieve._milestone(text, wednesday)[0] == '', text


# ---- Embeddings ------------------------------------------------------------------------------------------------------

def test_vectors_are_made_the_way_each_model_wants(monkeypatch):
    sent = []
    monkeypatch.setenv('KB_EMBEDDINGS', 'local')
    monkeypatch.setattr(embeddings, '_local', lambda texts: sent.extend(texts) or [[3.0, 4.0] for _ in texts])
    embeddings.embed_texts(['a fact'])
    embeddings.embed_one('a question')
    assert sent == ['search_document: a fact', 'search_query: a question']
    local = embeddings.min_similarity()
    monkeypatch.setenv('KB_EMBEDDINGS', 'openai')
    monkeypatch.setattr(llm, 'settings', lambda: ('https://api.example/v1', 'm', 'k'))
    monkeypatch.setattr(llm, 'embed', lambda texts, model, on_usage=None: sent.append((model, texts)) or [[0.5] * 1536 for _ in texts])
    vector = embeddings.embed_one('a question')
    assert sent[-1] == ('text-embedding-3-small', ['a question']) and len(vector) == 512
    assert abs(sum(x * x for x in vector) - 1) < 1e-6 and local > embeddings.min_similarity()
    assert embeddings.model_name() == 'openai:text-embedding-3-small/512'
    monkeypatch.setenv('KB_EMBEDDINGS_MIN_SIMILARITY', '0.5')
    assert embeddings.min_similarity() == 0.5


def test_a_text_taken_back_while_it_was_embedded_keeps_no_vector(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        gone = chat_event(db, geo, 'secret', 6, ago(2)).id
        db.add_all([KbDigest(scope_type='space', scope_id=geo.id, period='day', period_start=datetime(2026, 12, 1), text='- secret', event_count=1),
                    KbDigest(scope_type='space', scope_id=geo.id, period='day', period_start=datetime(2026, 12, 2), text='- plain', event_count=1,
                             embedding_model=embeddings.PLAIN)])
        db.commit()
        monkeypatch.setenv('KB_EMBEDDINGS', 'local')

        def local(texts):
            with sessions() as other:
                for d in other.scalars(select(KbDigest).where(KbDigest.text == '- secret')):
                    d.text = ''
                for e in other.scalars(select(KbEvent).where(KbEvent.id == gone)):
                    other.query(KbLink).delete()
                    other.delete(e)
                other.commit()
            return [[1.0] for _ in texts]
        monkeypatch.setattr(embeddings, '_local', local)
        embeddings.backfill(db)
    with sessions() as db:
        assert not list(db.scalars(select(KbEvent))) and all(not d.embedding for d in db.scalars(select(KbDigest)))


# ---- Digests ---------------------------------------------------------------------------------------------------------

def days_of(db):
    return list(db.scalars(select(KbDigest).where(KbDigest.period == 'day').order_by(KbDigest.period_start)))


def test_digests_while_the_provider_is_down_and_after(ctx, monkeypatch):
    _, sessions = ctx
    today = retrieve.local_today()
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        for n in range(1, 6):
            chat_event(db, geo, f'Fact {n}.', 6, retrieve._utc(today - timedelta(days=n)) + timedelta(hours=7))
        db.commit()
        model = Model(monkeypatch, db, kb_digest=lambda p: httpx.ReadTimeout('60 seconds'))
        assert digests.run(db, today)['days'] == 5 and len(model.prompts['kb_digest']) == 1  # one failed call, five plain lists
        assert all('Fact' in d.text and d.embedding_model == embeddings.PLAIN for d in days_of(db))
        assert digests.run(db, today)['days'] == 0 and len(model.prompts['kb_digest']) == 2  # asked once more, nothing rewritten
        model.on['kb_digest'] = lambda p: {'summary': '- written by the model'}
        assert digests.run(db, today)['days'] == 5
        assert all(d.text == '- written by the model' and d.embedding_model == '' for d in days_of(db))
        assert digests.run(db, today) == {'days': 0, 'months': 0, 'deleted': 0}


def test_one_digest_the_model_refuses_does_not_hold_up_the_others(ctx, monkeypatch):
    _, sessions = ctx
    today = retrieve.local_today()
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        for n in (3, 2, 1):
            chat_event(db, geo, 'POISON' if n == 3 else f'Fact {n}.', 6, retrieve._utc(today - timedelta(days=n)) + timedelta(hours=7))
        db.commit()
        model = Model(monkeypatch, db, kb_digest=lambda p: None if 'POISON' in p else {'summary': '- fine'})  # a refusal has no content
        digests.run(db, today)
        digests.run(db, today)
        assert [d.text == '- fine' for d in days_of(db)] == [False, True, True]
        calls = len(model.prompts['kb_digest'])
        digests.run(db, today)
        assert len(model.prompts['kb_digest']) == calls  # not asked again every quarter of an hour


def test_facts_taken_back_while_their_digest_is_written_do_not_end_up_in_it(ctx, monkeypatch):
    _, sessions = ctx
    today = retrieve.local_today()
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        when = retrieve._utc(today - timedelta(days=1)) + timedelta(hours=7)
        secret = chat_event(db, geo, 'The client is furious.', 6, when).id
        chat_event(db, geo, 'Maps are exported.', 6, when)
        chat_event(db, geo, 'An older fact.', 6, when - timedelta(days=1))
        db.commit()

        def meanwhile(prompt):
            if 'furious' in prompt:
                with sessions() as other:
                    withdraw.drop(other, [other.get(KbEvent, secret)])
                    other.commit()
            return {'summary': '- the client is furious' if 'furious' in prompt else '- fine'}
        Model(monkeypatch, db, kb_digest=meanwhile)
        assert digests.run(db, today)['days'] == 1
        assert [d.text for d in days_of(db)] == ['- fine']
    with sessions() as db:
        assert digests.run(db, today)['days'] == 1 and all(d.text == '- fine' for d in days_of(db))


def test_a_running_month_has_no_digest_yet(ctx):
    _, sessions = ctx
    with sessions() as db:
        geo = space(db, 'Geo team', [2, 6])
        for day in range(1, 31):
            chat_event(db, geo, f'Fact {day}.', 6, datetime(2026, 11, day, 7))
        db.commit()
        months = lambda: list(db.scalars(select(KbDigest).where(KbDigest.period == 'month')))
        for day in (28, 29, 30):
            digests.run(db, date(2026, 11, day))
        assert not months()
        digests.run(db, date(2026, 12, 1))
        assert [m.period_start for m in months()] == [datetime(2026, 11, 1)] and '30 Nov' in months()[0].text


def test_a_long_month_is_shortened_evenly():
    days = [f'2026-11-{n:02d}:\n' + '\n'.join(['- something was finished and something else agreed'] * 20) for n in range(1, 31)]
    fitted = digests._evenly(days + ['short'], 16000)
    assert sum(map(len, fitted)) <= 16000 and all(t.startswith(f'2026-11-{n:02d}') for n, t in enumerate(fitted[:30], 1)) and fitted[-1] == 'short'
    assert digests._evenly(['a', 'b'], 100) == ['a', 'b']
