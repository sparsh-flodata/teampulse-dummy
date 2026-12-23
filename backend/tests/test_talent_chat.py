"""The talent pool in Google Chat: ratings, skills, matching a new project from a document, approvals and suggestions.
Everything runs against the real services; only the AI reader, Google's download and a slow model are faked."""
import asyncio
import itertools
import json
import time
from datetime import timedelta
import httpx
import pytest
from langsmith import tracing_context
from sqlalchemy import select
from test_permissions import ctx, NITISH, RAHUL, ANANYA, PRIYA, KARAN, SARA  # noqa: F401  (sets the test environment first)
from test_google_chat import chat, event, post  # noqa: F401  (chat is a fixture)
from test_tracing import Recorder
import backend.app.api.routes.integrations as integrations
from backend.app.channels import google_chat
from backend.app.core import llm
from backend.app.models import (
    CheckIn, Conversation, Employee, EmployeeSkill, MessageReceipt, OutboxMessage, Project, ProjectMatch, ProjectMember, Skill,
    SkillSuggestion, StaffingRequest, Team, now,
)
from backend.app.services import intent, proactive
from backend.app.services.talent import chat as talent_chat
from backend.app.services.talent import skills

DOCUMENT = ('Harbour Forecast. We will build a dashboard that predicts container volumes for the port of Mundra. The team needs two '
            'data engineers with strong Python, some SQL would help, and one tester who can automate checks.')
ANSWER = {'title': 'Harbour Forecast', 'summary': 'A dashboard that predicts container volumes.', 'roles': [
    {'title': 'Data engineer', 'people_needed': 2, 'skills': [{'skill': 'Python', 'min_level': 4, 'importance': 'required'},
                                                              {'skill': 'SQL', 'min_level': 3, 'importance': 'preferred'}]},
    {'title': 'Tester', 'people_needed': 1, 'skills': [{'skill': 'Testing', 'min_level': 3, 'importance': 'required'}]}]}
FILE = {'contentName': 'harbour.txt', 'contentType': 'text/plain', 'attachmentDataRef': {'resourceName': 'media/abc'}, 'source': 'UPLOADED_CONTENT'}
message_ids = itertools.count(1)


@pytest.fixture
def provider(monkeypatch):
    """The AI provider: reads every document as ANSWER, and routes to what is put in `routes`. Collects what it was sent."""
    class Provider(list):
        routes = []
    seen = Provider()

    async def chat_json(messages, *, name, **params):
        seen.append((name, json.dumps(messages, ensure_ascii=False)))
        return json.dumps(ANSWER if name == 'project_needs' else {'command': seen.routes.pop(0) if seen.routes else None})
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', chat_json)
    return seen


@pytest.fixture
def reader(provider, monkeypatch):
    """The provider reads documents, while messages are routed offline by their exact words."""
    async def offline(db, user, text):
        return intent.OFFLINE
    monkeypatch.setattr(intent, 'route', offline)
    return provider


@pytest.fixture
def upload(monkeypatch):
    """Google's media endpoint, returning DOCUMENT (or whatever is put in the box)."""
    box = {'data': DOCUMENT.encode()}
    monkeypatch.setattr(google_chat, 'media_request', lambda name: ('https://chat.example.test/' + name, {}))
    real = httpx.AsyncClient
    monkeypatch.setattr(talent_chat.httpx, 'AsyncClient',
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=box['data'])), **kw))
    return box


def say(c, who, text, attachment=None, quote=None):
    body = event('MESSAGE', f'{who}@teampulse.local', text, name=f'spaces/{who}/messages/t{next(message_ids)}', quote=quote)
    if attachment:
        body['message']['attachment'] = [attachment]
    response = post(c, body)
    assert response.status_code == 200, response.text
    return response.json()


def press(c, who, button, form=None, addon=False):
    """Press a card button, with the form values Google would send."""
    params = {p['key']: p['value'] for p in button['onClick']['action']['parameters']}
    common = {'parameters': params, 'formInputs': {k: {'stringInputs': {'value': [v]}} for k, v in (form or {}).items()}}
    user = {'name': f'users/{who}', 'email': f'{who}@teampulse.local'}
    space = {'name': f'spaces/{who}', 'type': 'DM'}
    if addon:
        body = {'commonEventObject': common, 'chat': {'user': user, 'buttonClickedPayload': {'space': space, 'message': {}}}}
    else:
        body = {'type': 'CARD_CLICKED', 'user': user, 'space': space, 'message': {}, 'common': common}
    response = post(c, body)
    assert response.status_code == 200, response.text
    return response.json()


def widgets(message):
    return [w for entry in message['cardsV2'] for s in entry['card']['sections'] for w in s['widgets']]


def words(message):
    """Everything on a card, as one text."""
    return json.dumps(message, ensure_ascii=False)


def buttons(message):
    found = [w['decoratedText']['button'] for w in widgets(message) if w.get('decoratedText', {}).get('button')]
    return found + [b for w in widgets(message) for b in w.get('buttonList', {}).get('buttons', [])]


def button(message, label):
    return next(b for b in buttons(message) if b['text'] == label)


def dm(sessions, person_id):
    """The cards queued for this person's DM, oldest first."""
    with sessions() as db:
        rows = db.scalars(select(OutboxMessage).where(OutboxMessage.employee_id == person_id).order_by(OutboxMessage.id))
        return [json.loads(m.text[len(google_chat.CARD_PREFIX):]) for m in rows if m.text.startswith(google_chat.CARD_PREFIX)]


def join(c, *names):
    for name in names:
        post(c, event('ADDED_TO_SPACE', f'{name}@teampulse.local'))


def give(sessions, person_id, *held):
    with sessions() as db:
        person = db.get(Employee, person_id)
        for name, level in held:
            skills.set_skill(db, person, person_id, name, level=level)
        db.commit()


def name_of(sessions, person_id):
    with sessions() as db:
        return db.get(Employee, person_id).name


# ---- Ratings and skills ------------------------------------------------------------------------------------

def test_a_manager_sees_only_their_own_people_in_the_talent_pool(chat):
    c, sessions, _ = chat
    pool = say(c, 'rahul', 'talent pool')
    text = words(pool)
    assert 'Priya' in text and 'Karan' in text and 'Overall' in text and 'project' in text
    assert 'Ananya' not in text and 'Sara' not in text and '<b>Rahul' not in text
    assert talent_chat.PLACEHOLDER in text
    opened = words(press(c, 'rahul', button(pool, 'Open')))
    assert 'Capability' in opened and 'Skills' in opened
    assert 'Ananya' in words(say(c, 'nitish', 'talent pool'))


def test_a_team_narrows_the_pool_and_an_unknown_team_is_explained(chat):
    c, sessions, _ = chat
    with sessions() as db:
        team = db.get(Team, db.get(Employee, PRIYA).team_id).name
    assert 'Priya' in words(say(c, 'rahul', f'talent pool {team}'))
    with sessions() as db:  # what the router reads as a team; offline such a message is not a command (see below)
        answer = asyncio.run(talent_chat.handle(db, db.get(Employee, RAHUL), 'talent pool Moonbase', 'how is team moonbase doing on skills'))
    assert 'I don’t know that team' in answer['note']


def test_an_employee_gets_no_ratings_and_only_their_skills(chat):
    c, sessions, _ = chat
    for ask in ('talent pool', 'who is best at python', f'rating of {name_of(sessions, RAHUL)}'):
        answer = say(c, 'priya', ask)
        assert 'cardsV2' not in answer and 'visible to managers' in answer['text'], ask
    mine = words(say(c, 'priya', 'my skills'))
    assert 'Your skills' in mine
    for hidden in ('Overall', 'Capability', 'Delivery', 'n time'):
        assert hidden not in mine


def test_my_skills_never_shows_a_rating_even_to_an_administrator(chat):
    c, _, _ = chat
    for ask in ('my skills', 'rating of me'):
        mine = words(say(c, 'nitish', ask))
        assert 'Your skills' in mine and 'Overall' not in mine and 'Delivery' not in mine


def test_adding_a_skill_and_having_it_confirmed(chat):
    c, sessions, _ = chat
    assert 'level 4, 3 years' in say(c, 'priya', 'add skill Kubernetes 4 3 years')['text']
    assert 'your level from 1' in say(c, 'priya', 'add skill Kubernetes')['text']
    card = say(c, 'rahul', f'rating of {name_of(sessions, PRIYA)}')
    row = next(w['decoratedText'] for w in widgets(card) if 'Kubernetes' in w.get('decoratedText', {}).get('text', ''))
    assert 'not confirmed' in row['bottomLabel']
    after = press(c, 'rahul', row['button'])
    assert after['actionResponse']['type'] == 'UPDATE_MESSAGE'
    with sessions() as db:
        saved = db.scalar(select(EmployeeSkill).join(Skill).where(Skill.key == 'kubernetes'))
        assert saved.manager_confirmed and saved.confirmed_by == RAHUL and saved.level == 4
    # The same button from someone who is not above Priya changes nothing.
    assert 'Only a manager above' in press(c, 'ananya', row['button'])['text']


def test_who_is_best_at_a_skill_orders_the_managers_own_people(chat):
    c, sessions, _ = chat
    give(sessions, PRIYA, ('Terraform', 2))
    give(sessions, KARAN, ('Terraform', 5))
    give(sessions, ANANYA, ('Terraform', 5))
    text = words(say(c, 'rahul', 'who is best at terraform'))
    assert text.index('Karan') < text.index('Priya') and 'Ananya' not in text and 'only from your reporting line' in text
    assert 'Nobody in your reporting line' in say(c, 'rahul', 'who is best at cobol')['text']


def test_a_shared_first_name_is_asked_about_and_the_answer_completes_the_question(chat):
    c, sessions, _ = chat
    with sessions() as db:
        db.add(Employee(name='Priya Singh', email='priya.singh@teampulse.local', password_hash='x', team_id=1, manager_id=RAHUL))
        db.commit()
    assert 'Which one' in say(c, 'rahul', 'rating of Priya')['text']
    assert say(c, 'rahul', 'singh')['cardsV2'][0]['card']['header']['title'] == 'Priya Singh'


def test_a_full_card_stays_under_googles_size_limit(chat):
    _, sessions, _ = chat
    room = {'state': 'Partially available', 'available_hours': 12.5, 'confirmed': True, 'projects': 11, 'open_tasks': 9}
    people = [{'employee_id': PRIYA, 'name': 'Someone With A Long Name', 'title': 'Senior Geospatial Data Engineer', 'team_id': 1, 'fit_score': 88.0,
               'confidence': 0.8, 'in_line': False, 'needs_approval': True, 'availability': room, 'factor_score': None, 'reasons': None,
               'skills': None} for _ in range(90)]
    view = {'id': 1, 'title': 'Project ' * 15, 'model_version': 'placeholder-1', 'needs': {'summary': '', 'roles': []}, 'factors': [{'key': f'factor_{i}', 'label': f'Factor {i}', 'group': 'skill'} for i in range(30)]}
    role = {'role_id': 'r1', 'title': 'Data engineer', 'people_needed': 2, 'candidates': people}
    with sessions() as db:
        card = talent_chat.role_card(db, db.get(Employee, RAHUL), view, role, limit=talent_chat.MOST)
    assert '50 more' in words(card) and len(json.dumps(card).encode()) < 32_000
    give(sessions, PRIYA, *[(f'Geospatial skill number {i}', 3) for i in range(70)])
    card = say(chat[0], 'rahul', f'rating of {name_of(sessions, PRIYA)}')
    assert 'more are on the profile page' in words(card) and len(json.dumps(card).encode()) < 32_000


# ---- Matching ---------------------------------------------------------------------------------------------------

def start(c, who='rahul'):
    return say(c, who, 'match project: ' + DOCUMENT)


def test_the_whole_flow_from_a_document_to_an_approved_person(chat, reader, upload):
    c, sessions, _ = chat
    join(c, 'nitish', 'rahul', 'ananya')
    give(sessions, PRIYA, ('Python', 5), ('SQL', 4))
    give(sessions, ANANYA, ('Python', 5))
    # 1. The file becomes a list of needs, and is not offered to a commitment.
    needs = say(c, 'rahul', 'find people for this project', FILE)
    assert 'Harbour Forecast' in words(needs) and 'Data engineer' in words(needs) and 'harbour.txt' in words(needs)
    with sessions() as db:
        assert not db.scalar(select(CheckIn).where(CheckIn.kind == 'file'))
    typed = next(w['textInput']['value'] for w in widgets(needs) if 'textInput' in w)
    assert typed.splitlines()[0] == 'Data engineer x2: python 4, sql 3 optional'
    # 2. Everyone is scored; one card per role.
    first = press(c, 'rahul', button(needs, 'Find people'), {'needs': typed})
    assert first['cardsV2'][0]['card']['header']['title'] == 'Data engineer'
    assert [card['cardsV2'][0]['card']['header']['title'] for card in dm(sessions, RAHUL)] == ['Tester']
    rows = {w['decoratedText']['switchControl']['name']: w['decoratedText'] for w in widgets(first) if 'switchControl' in w.get('decoratedText', {})}
    assert 'Needs approval' not in rows[f'pick_{PRIYA}'].get('bottomLabel', '')
    # Ananya is outside Rahul's line: a fit and her availability, without reasons or skills.
    assert 'Fit ' in rows[f'pick_{ANANYA}']['text']
    assert rows[f'pick_{ANANYA}']['bottomLabel'] == f'Needs approval by {name_of(sessions, NITISH)}'
    assert talent_chat.PLACEHOLDER in words(first)
    # 3. Nobody ticked, then two people.
    pick = button(first, 'Add selected people')
    assert 'Tick at least one person' in press(c, 'rahul', pick)['text']
    ask = press(c, 'rahul', pick, {f'pick_{PRIYA}': str(PRIYA), f'pick_{ANANYA}': str(ANANYA)})
    assert 'Needs approval first' in words(ask) and 'A new project' in words(ask)
    # 4. A new project: Priya joins, Ananya waits.
    done = press(c, 'rahul', button(ask, 'Add to project'), {'project': 'new', 'project_name': 'Harbour Forecast'})
    assert 'On the project now' in words(done) and 'Waiting for approval' in words(done)
    with sessions() as db:
        project_id = db.scalar(select(Project.id).where(Project.name == 'Harbour Forecast'))
        assert db.get(ProjectMember, (project_id, PRIYA)) and not db.get(ProjectMember, (project_id, ANANYA))
        [request] = db.scalars(select(StaffingRequest))
        assert (request.employee_id, request.approver_id, request.status, request.role_title) == (ANANYA, NITISH, 'Pending', 'Data engineer')
    # 5. Her manager gets one card. A click by anyone else, or after the decision, changes nothing.
    [asked] = [card for card in dm(sessions, NITISH) if 'Approve' in words(card)]
    assert 'Harbour Forecast' in words(asked) and 'Data engineer' in words(asked) and f'{name_of(sessions, ANANYA)} now' in words(asked)
    assert 'nothing for you to decide' in words(press(c, 'karan', button(asked, 'Approve')))
    outcome = press(c, 'nitish', button(asked, 'Approve'), {'note': 'Fine by me'})
    assert 'is on the project' in words(outcome) and 'Fine by me' in words(outcome) and not buttons(outcome)
    late = press(c, 'nitish', button(asked, 'Decline'))
    assert 'Approved' in words(late) and late['actionResponse']['type'] == 'UPDATE_MESSAGE'
    with sessions() as db:
        assert db.get(ProjectMember, (project_id, ANANYA))
        assert any('approved your request' in m.text for m in db.scalars(select(OutboxMessage).where(OutboxMessage.employee_id == RAHUL)))


def test_needs_can_be_corrected_in_the_card_or_by_typing(chat, reader):
    c, sessions, _ = chat
    needs = start(c)
    changed = press(c, 'rahul', button(needs, 'Check my changes'), {'needs': 'GIS analyst (3): gis level 4, python?'})
    assert 'GIS analyst</b>, 3 people' in words(changed) and 'Good to have python 3' in words(changed) and 'Tester' not in words(changed)
    typed = say(c, 'rahul', 'needs: 2 testers: testing 5; Designer: figma')
    assert 'testers</b>, 2 people' in words(typed) and 'Needs figma 3' in words(typed)
    with sessions() as db:
        [match] = db.scalars(select(ProjectMatch))
        assert [r['title'] for r in json.loads(match.roles_json)] == ['testers', 'Designer']
    assert 'one role per line' in press(c, 'rahul', button(needs, 'Check my changes'), {'needs': ' ; '})['text']
    # Without a project waiting for its correction, "needs:" is an ordinary message.
    with sessions() as db:
        priya = db.get(Employee, PRIYA)
        assert talent_chat.exact(db, priya, 'Needs: sign-off from Rahul') is None
        assert asyncio.run(talent_chat.handle(db, priya, 'Needs: sign-off from Rahul', 'Needs: sign-off from Rahul')) is None
        assert 'no new project to correct' in asyncio.run(talent_chat.handle(db, priya, 'needs', 'needs: testing'))['note']


@pytest.mark.parametrize('text,role', [
    ('Data engineer x2: python 4, sql 3 optional', ('Data engineer', 2, [('python', 4, 'required'), ('sql', 3, 'preferred')])),
    ('- 2 data engineers: Python level 4, SQL L3 (nice to have)', ('data engineers', 2, [('python', 4, 'required'), ('sql', 3, 'preferred')])),
    ('Analyst, 3 people: Spatial  SQL 5/5', ('Analyst', 3, [('spatial sql', 5, 'required')])),
    ('python 4, c++', ('Team member', 1, [('python', 4, 'required'), ('c++', 3, 'required')])),
    ('Project manager', ('Project manager', 1, [])),
    ('Dev: .net 4, c# 3, node.js 5', ('Dev', 1, [('.net', 4, 'required'), ('c#', 3, 'required'), ('node.js', 5, 'required')])),
    ('Web: html5, aws s3, ec2 4', ('Web', 1, [('html5', 3, 'required'), ('aws s3', 3, 'required'), ('ec2', 4, 'required')])),
    ('Dev: python 3.11 4, sql (2)', ('Dev', 1, [('python 3.11', 4, 'required'), ('sql', 2, 'required')])),
    ('Team of 2 people x1: gis 3', ('Team of 2 people', 1, [('gis', 3, 'required')])),
    ('1. Java 8 developer: java 4', ('Java 8 developer', 1, [('java', 4, 'required')])),
    ('needs: Data engineer x2 python 4, html5', ('Data engineer', 2, [('python', 4, 'required'), ('html5', 3, 'required')])),
    ('python: 4, sql: 3', ('Team member', 1, [('python', 4, 'required'), ('sql', 3, 'required')])),
])
def test_the_typed_format_is_forgiving(text, role):
    [parsed] = talent_chat.parse_needs(text).roles
    assert (parsed.title, parsed.people_needed, [(s.skill, s.min_level, s.importance) for s in parsed.skills]) == role


@pytest.mark.parametrize('text', ['Dev: python 7', 'Dev: python 4-5', 'Dev: sql 3.5', 'Dev: sql 4/10', 'Dev: Python 4 years', 'Dev: python level four',
                                  '2 data engineers python 4, sql 3', 'Data engineer (3) gis 4', 'Dev x60: python 3'])
def test_a_number_that_is_not_a_level_or_an_unclear_line_is_refused(text):
    with pytest.raises(talent_chat.HTTPException) as refused:
        talent_chat.parse_needs(text)
    assert refused.value.status_code == 422 and talent_chat.NEEDS_EXAMPLE in refused.value.detail


def test_the_list_in_the_card_reads_back_the_same():
    needs = talent_chat.ProjectNeeds.model_validate({'summary': 's', 'roles': [
        {'role_id': 'r1', 'title': 'Lead: data; platform', 'people_needed': 1, 'skills': [{'skill': 'python 3', 'min_level': 2, 'importance': 'preferred'}]},
        {'role_id': 'r2', 'title': 'Tester', 'people_needed': 4, 'skills': []}]})
    text = talent_chat.needs_text(needs)
    again = talent_chat.parse_needs(text, 's')
    assert talent_chat.needs_text(again) == text and again.roles[0].skills == needs.roles[0].skills and again.roles[1].people_needed == 4


def test_filters_keep_the_choice_and_a_factor_covers_only_the_managers_people(chat, reader):
    c, sessions, _ = chat
    give(sessions, PRIYA, ('Python', 5))
    give(sessions, ANANYA, ('Python', 5))
    first = press(c, 'rahul', button(start(c), 'Find people'))
    assert 'Ananya' in words(first)
    apply = button(first, 'Apply filters')
    strong = press(c, 'rahul', apply, {'factor': 'python', f'pick_{PRIYA}': str(PRIYA)})
    ticks = {w['decoratedText']['switchControl']['value']: w['decoratedText']['switchControl']['selected'] for w in widgets(strong)
             if 'switchControl' in w.get('decoratedText', {})}
    assert ticks[str(PRIYA)] and not any(on for person, on in ticks.items() if person != str(PRIYA))
    assert 'Priya' in words(strong) and 'Ananya' not in words(strong) and strong['actionResponse']['type'] == 'UPDATE_MESSAGE'
    assert 'Everyone else is left out' in words(strong)
    items = next(w['selectionInput']['items'] for w in widgets(strong) if w.get('selectionInput', {}).get('name') == 'factor')
    assert [i['value'] for i in items if i['selected']] == ['python']
    with sessions() as db:
        team = db.get(Employee, SARA).team_id
        outside = [p.name for p in db.scalars(select(Employee).where(Employee.team_id != team))]
    by_team = [w['decoratedText']['text'] for w in widgets(press(c, 'rahul', apply, {'team': str(team)})) if 'switchControl' in w.get('decoratedText', {})]
    assert by_team and not any(name in text for name in outside for text in by_team)
    assert 'Nobody matches these filters' in words(press(c, 'rahul', apply, {'min_score': '90', 'team': '99999'}))
    # A name from the card that is not a real choice is refused by the service.
    assert 'not part of this match' in press(c, 'rahul', apply, {'factor': 'salary'})['text']


def test_matching_is_for_managers_and_a_match_belongs_to_its_maker(chat, reader):
    c, _, _ = chat
    assert 'for managers' in start(c, 'priya')['text'] and not reader
    needs = start(c)
    assert 'cardsV2' not in press(c, 'priya', button(needs, 'Find people'))
    first = press(c, 'rahul', button(needs, 'Find people'))
    ask = press(c, 'rahul', button(first, 'Add selected people'), {f'pick_{PRIYA}': str(PRIYA)})
    add = button(ask, 'Add to project')
    next(p for p in add['onClick']['action']['parameters'] if p['key'] == 'picks')['value'] = '424242'
    assert 'from the results of this match' in press(c, 'rahul', add, {'project': 'new', 'project_name': 'Forged'})['text']


def test_files_that_cannot_be_read_are_explained(chat, reader, upload):
    c, sessions, _ = chat
    drive = {'contentName': 'plan', 'contentType': 'application/vnd.google-apps.document', 'source': 'DRIVE_FILE', 'driveDataRef': {'driveFileId': 'abc12345'}}
    assert 'Google Drive' in say(c, 'rahul', 'match project', drive)['text']
    assert 'Word file' in say(c, 'rahul', 'match project', FILE | {'contentName': 'plan.xlsx', 'contentType': 'application/vnd.ms-excel'})['text']
    upload['data'] = b'x' * (talent_chat.documents.MAX_BYTES + 1)
    assert 'larger than 10 MB' in say(c, 'rahul', 'match project', FILE)['text']
    assert 'PDF or Word file' in say(c, 'rahul', 'match project')['text']
    with sessions() as db:
        assert not db.scalar(select(ProjectMatch))


def test_a_file_for_a_commitment_or_a_check_in_keeps_its_old_meaning(chat, reader, upload, monkeypatch):
    c, sessions, _ = chat
    join(c, 'rahul')
    say(c, 'rahul', 'here is the signed scope', FILE)
    seen = []

    async def answered(db, employee, check_in, text, **kwargs):
        seen.append(text)
        return {'reply': 'Noted.', 'actions': [], 'auto_applied': False, 'mode': 'offline'}
    monkeypatch.setattr(proactive.checkin_reply, 'handle', answered)
    with sessions() as db:
        assert not db.scalar(select(ProjectMatch))
        check_in = CheckIn(employee_id=RAHUL, kind='daily', period='2026-12-23', status='Open', expires_at=now() + timedelta(hours=5))
        db.add(check_in)
        db.flush()
        db.add(OutboxMessage(channel='google_chat', employee_id=RAHUL, check_in_id=check_in.id, text='How is it going?', status='Sent',
                             chat_message_name='spaces/rahul/messages/bot99'))
        db.commit()
    assert 'Noted' in say(c, 'rahul', 'match project', FILE, quote='spaces/rahul/messages/bot99')['text'] and seen == ['match project']
    with sessions() as db:
        assert not db.scalar(select(ProjectMatch))


def test_a_slow_model_answers_a_click_late_in_the_dm(chat, reader, monkeypatch):
    import anyio
    from backend.app.services.talent import matching
    c, _, sent = chat
    join(c, 'rahul')
    needs = start(c)
    real = matching.run_match

    def slow(*args):
        time.sleep(1.5)
        return real(*args)
    monkeypatch.setattr(matching, 'run_match', slow)
    monkeypatch.setattr(integrations, 'REPLY_SECONDS', 0.3)
    with anyio.from_thread.start_blocking_portal() as portal:
        c.portal = portal
        try:
            assert press(c, 'rahul', button(needs, 'Find people'), addon=True) == integrations._reply(integrations.STILL_WORKING, True)
            for _ in range(200):
                if any('Data engineer' in text for _, text in sent):
                    break
                time.sleep(0.05)
        finally:
            c.portal = None
    assert any(space == 'spaces/rahul' and '"title": "Data engineer"' in text for space, text in sent)


def test_an_old_confirm_button_does_not_confirm_a_newer_level(chat):
    c, sessions, _ = chat
    say(c, 'priya', 'add skill Kubernetes 2 1 years')
    ask = f'rating of {name_of(sessions, PRIYA)}'
    confirm = lambda card: next(w['decoratedText']['button'] for w in widgets(card) if 'Kubernetes' in w.get('decoratedText', {}).get('text', ''))
    old = confirm(say(c, 'rahul', ask))
    say(c, 'priya', 'add skill Kubernetes 5 9 years')
    refreshed = press(c, 'rahul', old)
    held = select(EmployeeSkill).join(Skill).where(Skill.key == 'kubernetes')
    with sessions() as db:
        assert not db.scalar(held).manager_confirmed
    assert widgets(refreshed)[0].get('textParagraph') and 'level 5, 9 years' in words(refreshed)  # says why, and shows the new level
    assert refreshed['actionResponse']['type'] == 'UPDATE_MESSAGE'
    press(c, 'rahul', confirm(refreshed))
    with sessions() as db:
        saved = db.scalar(held)
        assert saved.manager_confirmed and (saved.level, saved.years) == (5, 9)


def test_an_old_role_card_never_acts_on_another_role(chat, reader):
    c, sessions, _ = chat
    first = press(c, 'rahul', button(start(c), 'Find people'))
    tick = {f'pick_{PRIYA}': str(PRIYA)}
    ask = press(c, 'rahul', button(first, 'Add selected people'), tick)
    fixed = say(c, 'rahul', 'needs: Tester: testing 3; Data engineer x2: python 4')
    old = [(button(first, 'Apply filters'), {}), (button(first, 'Add selected people'), tick), (button(ask, 'Add to project'), {'project_name': 'Harbour'})]
    for pressed, form in old:  # changed, and not matched again yet
        assert press(c, 'rahul', pressed, form)['text'] == talent_chat.NEEDS_CHANGED
    again = press(c, 'rahul', button(fixed, 'Find people'))
    for pressed, form in old:  # matched again: r1 is now the tester
        assert press(c, 'rahul', pressed, form)['text'] == talent_chat.NEEDS_CHANGED
    assert 'Which project?' in words(press(c, 'rahul', button(again, 'Add selected people'), tick))
    with sessions() as db:
        assert not db.scalar(select(Project.id).where(Project.name == 'Harbour'))


def test_a_staffed_project_is_not_overwritten_by_an_ordinary_message(chat, reader):
    c, sessions, _ = chat
    needs = start(c)
    say(c, 'rahul', 'needs: a review by Priya before Friday')  # a sentence is no correction, even while the project is open
    first = press(c, 'rahul', button(needs, 'Find people'))
    ask = press(c, 'rahul', button(first, 'Add selected people'), {f'pick_{PRIYA}': str(PRIYA)})
    press(c, 'rahul', button(ask, 'Add to project'), {'project': 'new', 'project_name': 'Harbour'})
    press(c, 'rahul', button(needs, 'Find people'))  # looking for more people on an old card
    say(c, 'rahul', 'needs: Legal: contracts 3')
    with sessions() as db:
        [match] = db.scalars(select(ProjectMatch))
        assert match.project_id and [r['title'] for r in json.loads(match.roles_json)] == ['Data engineer', 'Tester']


def test_ticks_survive_a_filter_that_hides_the_person(chat, reader):
    c, sessions, _ = chat
    first = press(c, 'rahul', button(start(c), 'Find people'))
    with sessions() as db:
        other = db.get(Employee, SARA).team_id
    ticked = lambda card: {w['decoratedText']['switchControl']['value'] for w in widgets(card) if w.get('decoratedText', {}).get('switchControl', {}).get('selected')}
    filtered = press(c, 'rahul', button(first, 'Apply filters'), {'team': str(other), f'pick_{PRIYA}': str(PRIYA)})
    assert 'Priya' not in words(filtered) and '1 person you ticked is not in this list' in words(filtered)
    assert ticked(press(c, 'rahul', button(filtered, 'Apply filters'))) == {str(PRIYA)}
    chosen = words(press(c, 'rahul', button(filtered, 'Add selected people'), {f'pick_{SARA}': str(SARA)}))
    assert 'Priya' in chosen and 'Sara' in chosen


def test_without_outbound_chat_each_role_opens_from_a_button(chat, reader, monkeypatch):
    c, _, _ = chat
    monkeypatch.setattr(google_chat, 'outbound_enabled', lambda: False)
    title = lambda card: card['cardsV2'][0]['card']['header']['title']
    first = press(c, 'rahul', button(start(c), 'Find people'))
    assert len(first['cardsV2']) == 1 and title(first) == 'Data engineer'
    filtered = press(c, 'rahul', button(first, 'Apply filters'), {'available': 'yes'})
    tester = press(c, 'rahul', button(filtered, 'Open'))
    assert title(tester) == 'Tester' and tester['actionResponse']['type'] == 'NEW_MESSAGE'
    assert title(press(c, 'rahul', button(tester, 'Open'))) == 'Data engineer'


def test_names_in_a_section_header_are_escaped(chat, reader):
    c, sessions, _ = chat
    evil = '<a href="//evil.test">sql</a>'
    give(sessions, PRIYA, (evil, 5))
    first = press(c, 'rahul', button(start(c), 'Find people'), {'needs': f'Dev: {evil} 4'})
    headers = [s.get('header', '') for s in press(c, 'rahul', button(first, 'Apply filters'), {'factor': evil})['cardsV2'][0]['card']['sections']]
    assert any('&lt;a' in h for h in headers) and not any('<a' in h for h in headers)


def test_your_own_fit_is_explained_and_a_request_can_move(chat, reader):
    c, sessions, _ = chat
    join(c, 'nitish', 'rahul', 'ananya')
    with sessions() as db:
        db.get(Employee, SARA).manager_id = ANANYA
        db.commit()
    first = press(c, 'rahul', button(start(c), 'Find people'))
    own = next(w['decoratedText']['text'] for w in widgets(first) if w.get('decoratedText', {}).get('switchControl', {}).get('value') == str(RAHUL))
    assert 'Your own score is not shown to you' in own and 'not rated' not in own
    ask = press(c, 'rahul', button(first, 'Add selected people'), {f'pick_{SARA}': str(SARA)})
    press(c, 'rahul', button(ask, 'Add to project'), {'project': 'new', 'project_name': 'Harbour'})
    [card] = [x for x in dm(sessions, ANANYA) if 'Approve' in words(x)]
    with sessions() as db:
        db.get(Employee, SARA).manager_id = NITISH
        db.commit()
    moved = press(c, 'ananya', button(card, 'Approve'))
    assert 'moved to someone else' in words(moved) and moved['actionResponse']['type'] == 'UPDATE_MESSAGE'
    with sessions() as db:
        [request] = db.scalars(select(StaffingRequest))
        assert (request.status, request.approver_id) == ('Pending', NITISH)
    [asked] = [x for x in dm(sessions, NITISH) if 'Approve' in words(x)]
    press(c, 'nitish', button(asked, 'Decline'))
    assert 'moved to someone else' in words(press(c, 'ananya', button(card, 'Approve')))


def test_an_approval_that_cannot_be_carried_out_says_why(chat, reader):
    c, sessions, _ = chat
    join(c, 'nitish', 'rahul')
    first = press(c, 'rahul', button(start(c), 'Find people'))
    ask = press(c, 'rahul', button(first, 'Add selected people'), {f'pick_{ANANYA}': str(ANANYA)})
    press(c, 'rahul', button(ask, 'Add to project'), {'project': 'new', 'project_name': 'Harbour'})
    with sessions() as db:
        db.scalar(select(Project).where(Project.name == 'Harbour')).archived = True
        db.commit()
    [asked] = [x for x in dm(sessions, NITISH) if 'Approve' in words(x)]
    outcome = words(press(c, 'nitish', button(asked, 'Approve')))
    assert 'Cancelled' in outcome and 'archived' in outcome and 'is on the project' not in outcome


def test_the_placeholder_notice_follows_the_saved_scores(chat, reader, monkeypatch):
    from backend.app.services.talent import model, ratings
    c, sessions, _ = chat
    monkeypatch.setitem(ratings._failed, 'at', None)  # put back afterwards: other tests need the model
    give(sessions, PRIYA, ('Python', 4))
    say(c, 'rahul', 'talent pool')  # rated by the placeholder
    first = press(c, 'rahul', button(start(c), 'Find people'))
    monkeypatch.setattr(model, 'is_placeholder', lambda: False)  # the real model is connected, and does not answer yet
    monkeypatch.setattr(model, 'current_version', lambda: None)
    monkeypatch.setattr(model, 'rate', lambda request: (_ for _ in ()).throw(model.ModelUnavailable('Not now.')))
    for card in (say(c, 'rahul', 'talent pool'), say(c, 'priya', 'my skills'), press(c, 'rahul', button(first, 'Apply filters'))):
        assert talent_chat.PLACEHOLDER in words(card)


# ---- Privacy --------------------------------------------------------------------------------------------------------

def test_history_receipts_and_traces_hold_no_scores_or_documents(chat, reader, upload):
    _, sessions, _ = chat
    rec = Recorder()
    with sessions() as db, tracing_context(enabled=True, client=rec, project_name='test'):
        rahul = db.get(Employee, RAHUL)
        for text, files in ((f'match project: {DOCUMENT}', None), ('find people for this project', [FILE]), ('needs: Harbour pilot x2: python 4', None),
                            (f'rating of {name_of(sessions, PRIYA)}', None), ('talent pool', None)):
            result = asyncio.run(proactive.handle_inbound(db, rahul, text, 'google_chat', chat_attachments=files))
            assert result['chat_message']['cardsV2'], text
    with sessions() as db:
        history = ' '.join(m.message for m in db.scalars(select(Conversation)))
        receipts = ' '.join(m.response_json for m in db.scalars(select(MessageReceipt)))
    traces = json.dumps(rec.recorded, default=str)
    assert 'rating of Priya' in traces  # tracing was on, and the question itself is not secret
    for kept in (history, receipts, traces):
        for secret in ('Mundra', 'container', 'harbour.txt', 'Harbour pilot', 'Overall', 'Capability', 'Fit '):
            assert secret not in kept, secret


@pytest.mark.parametrize('text,routed', [
    ('match project: ' + DOCUMENT, 0), ('Match project\n\n' + DOCUMENT, 0), ('needs: Harbour pilot x2: python 4, Mundra 3', 0),
    ('Who are the right people for this one?\n' + DOCUMENT, 1), (DOCUMENT + '\nCan you suggest people for it?', 1)])
def test_a_pasted_document_reaches_neither_the_router_nor_a_trace(chat, provider, text, routed):
    _, sessions, _ = chat
    provider.routes = ['match project']
    rec = Recorder()
    with sessions() as db, tracing_context(enabled=True, client=rec, project_name='test'):
        db.add(ProjectMatch(created_by=RAHUL, title='Earlier'))
        db.commit()
        result = asyncio.run(proactive.handle_inbound(db, db.get(Employee, RAHUL), text, 'google_chat'))
    assert 'People and skills' in words(result['chat_message'])
    router = [json.loads(sent)[1]['content'] for name, sent in provider if name == 'intent_route']
    # The router may see the first sentence (a command would be there), here the bare title.
    assert len(router) == routed and not any(secret in sent for sent in router for secret in ('Mundra', 'container', 'data engineers'))
    assert not any(secret in json.dumps(rec.recorded, default=str) for secret in ('Mundra', 'container', 'Harbour'))


@pytest.mark.parametrize('text,files', [
    ('I need three engineers for this: Harbour Forecast, a dashboard that predicts container volumes for the port of Mundra, strong Python '
     'required, some SQL would help, and one tester who can automate checks.', None),
    ('Could you get me staff for the following projects? Harbour Forecast is a dashboard that predicts container volumes for the port of '
     'Mundra, with strong Python, some SQL and test automation.', None),
    ('New client work. ' + DOCUMENT + ' Any ideas on staffing?', None),
    ('engineers for this one please', [FILE])])
def test_whatever_the_wording_a_project_is_never_traced(chat, provider, upload, text, files):
    _, sessions, _ = chat
    provider.routes = ['match project']
    rec = Recorder()
    with sessions() as db, tracing_context(enabled=True, client=rec, project_name='test'):
        result = asyncio.run(proactive.handle_inbound(db, db.get(Employee, RAHUL), text, 'google_chat', chat_attachments=files))
    assert 'People and skills' in words(result['chat_message'])
    assert not any(secret in json.dumps(rec.recorded, default=str) for secret in ('Mundra', 'container', 'harbour.txt'))


def test_the_web_chat_points_to_the_pages_instead(chat, reader):
    _, sessions, _ = chat
    with sessions() as db:
        for text in ('talent pool', f'rating of {name_of(sessions, PRIYA)}', f'match project: {DOCUMENT}'):
            result = asyncio.run(proactive.handle_inbound(db, db.get(Employee, RAHUL), text, 'in_app'))
            assert 'Talent pool' in result['reply'] and 'chat_message' not in result
    assert not reader


# ---- Suggestions ----------------------------------------------------------------------------------------------------------

def test_a_suggested_skill_is_asked_in_the_persons_dm_and_counts_once_accepted(chat):
    c, sessions, _ = chat
    join(c, 'priya')
    with sessions() as db:
        skills.suggest_skill(db, PRIYA, 'PostGIS', source_ref='spaces/team/messages/1')
        skills.suggest_skill(db, PRIYA, 'Airflow')
        db.commit()
    first, second = dm(sessions, PRIYA)
    assert 'PostGIS' in words(first) and 'spaces/team' not in words(first)
    assert 'out of date' in press(c, 'rahul', button(first, 'Add'))['text']
    assert 'is in your skills' in words(press(c, 'priya', button(first, 'Add'), {'level': '4'}))
    assert 'was not added' in words(press(c, 'priya', button(second, 'Dismiss')))
    assert 'was not added' in words(press(c, 'priya', button(second, 'Add')))  # a late click shows what was decided
    with sessions() as db:
        assert db.scalar(select(EmployeeSkill).join(Skill).where(Skill.key == 'postgis')).level == 4
        assert not db.scalar(select(EmployeeSkill).join(Skill).where(Skill.key == 'airflow'))
        assert {s.status for s in db.scalars(select(SkillSuggestion))} == {'Accepted', 'Dismissed'}


# ---- Routing ------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('command', ['talent pool', 'talent pool Data Science', 'who is best at c#', 'rating of Priya Sharma', 'my skills',
                                     'add skill Python 4', 'add skill Spatial SQL 4 3 years', 'match project', 'needs'])
def test_the_routers_commands_are_valid_and_answered(command):
    assert intent.valid(command)
    asked = [talent_chat.POOL, talent_chat.BEST, talent_chat.RATING, talent_chat.MINE, talent_chat.ADD, talent_chat.MATCH]
    assert command == 'needs' or any(p.fullmatch(command) for p in asked)


@pytest.mark.parametrize('text', ['needs review from Priya', 'match the colours in the project page', 'status of Priya', 'who is on leave', 'rating', 'skills'])
def test_ordinary_messages_are_left_alone(text):
    assert asyncio.run(talent_chat.handle(None, None, text, text)) is None


def test_a_sentence_that_only_starts_like_the_command_goes_to_the_router(chat, provider, upload):
    c, sessions, _ = chat
    join(c, 'rahul')
    say(c, 'rahul', 'Match the project dates in the tracker with the signed contract and tell me which ones differ, please.')
    say(c, 'rahul', 'Match the project scope in this file with the Atlas review commitment, it is the signed version.', FILE)
    called = [name for name, _ in provider]
    assert called.count('intent_route') == 2 and 'project_needs' not in called
    with sessions() as db:
        assert not db.scalar(select(ProjectMatch))
        rahul = db.get(Employee, RAHUL)
        for text in ('match project', 'Find people for this project.', 'match project: ' + DOCUMENT, 'Can you find people for this project?\n' + DOCUMENT):
            assert talent_chat.exact(db, rahul, text) == 'match project', text
        for text in ('match projects', 'match project colours: blue', 'match project dates\nwith the contract'):
            assert talent_chat.exact(db, rahul, text) is None, text


def test_the_router_still_reads_the_command_of_a_long_message():
    ping = ('Ping Karan Shah: please send the signed scope for Atlas today, because the client call was moved to tomorrow morning '
            'and legal still has open questions. We need the whole team there.')
    assert talent_chat.for_router(ping) == ping
    assert ping[:60] in talent_chat.for_router(ping + ' More background follows here.' * 30)
    pasted = talent_chat.for_router('Who fits this project best?\n' + DOCUMENT)
    assert pasted.startswith('Who fits this project best?') and 'Mundra' not in pasted
    assert talent_chat.for_router('who fits this project?') == 'who fits this project?'


@pytest.mark.parametrize('text', ['Rating of the vendors is 80% done, 4 hours left', 'Talent pool page is 60% done', 'Talent pool page needs a filter',
                                  'Add skill filters is done', 'Match project colours with the brand guide is done'])
def test_without_a_model_a_progress_report_is_not_a_command(chat, text):
    _, sessions, _ = chat
    with sessions() as db:
        assert asyncio.run(talent_chat.handle(db, db.get(Employee, RAHUL), text, text, offline=True)) is None


def test_offline_the_turn_says_so_to_the_talent_commands(chat, monkeypatch):
    c, _, _ = chat
    answered = say(c, 'rahul', 'Rating of the vendors is 80% done, 4 hours left')
    assert 'I don’t know that person' not in words(answered)
    assert 'Priya' in words(say(c, 'rahul', 'talent pool Engineering'))


def test_the_models_choice_decides_what_a_file_is_for(chat, provider, upload):
    c, sessions, _ = chat
    provider.routes = ['match project', 'overdue']
    assert 'Data engineer' in words(say(c, 'rahul', 'who would suit this?', FILE))
    say(c, 'rahul', 'evidence for the audit project', FILE)  # any other command does not run on a file
    assert [name for name, _ in provider][:3] == ['intent_route', 'project_needs', 'intent_route']
    with sessions() as db:
        assert len(list(db.scalars(select(ProjectMatch)))) == 1
