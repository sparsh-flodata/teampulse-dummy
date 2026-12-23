"""Matching people to a new project: reading its document, the needs, who sees what, and staffing.
The neighbouring talent modules (skills, inputs, model, ratings, availability, staffing) are replaced by small fakes."""
import asyncio
import base64
import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from test_permissions import ctx, login, NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA  # sets the test environment first
from backend.app.core import llm
from backend.app.models import Employee, Project, ProjectMatch, ProjectMember, Skill, StaffingRequest, TalentRating
from backend.app.services.talent import (availability, contract, documents, inputs, matching, model, needs as reading, ratings, skills,
                                         staffing)

DOCUMENT = 'Forecast store demand. We need two data engineers with strong Python, ideally some SQL, and a tester.'
ANSWER = {'title': 'Store demand forecast', 'summary': 'A dashboard that forecasts demand.', 'roles': [
    {'title': 'Data engineer', 'people_needed': 2, 'skills': [{'skill': 'Python', 'min_level': 4, 'importance': 'required'},
                                                              {'skill': 'SQL', 'min_level': 3, 'importance': 'preferred'}]},
    {'title': 'Tester', 'people_needed': 1, 'skills': [{'skill': 'Testing', 'min_level': 3, 'importance': 'required'}]}]}
FIT = {NITISH: 40, RAHUL: 90, ANANYA: 95, ARJUN: None, PRIYA: 60, KARAN: 80, SARA: 10}
ROOM = {NITISH: 'Overloaded', RAHUL: 'Available', ANANYA: 'Fully allocated', ARJUN: 'Unknown', PRIYA: 'Partially available',
        KARAN: 'Available', SARA: 'Available'}


@pytest.fixture
def fakes(monkeypatch):
    """What the other areas promise in docs/TALENT_POOL.md, in a few lines. Returns the calls worth checking."""
    calls = SimpleNamespace(match=[], ai=[], traced=[], answer=ANSWER, unavailable='')

    def get_skill(db, name, create=False):
        key = skills.skill_key(name)
        found = db.scalar(select(Skill).where(Skill.key == key))
        if not found and create:
            found = Skill(key=key, name=name)
            db.add(found)
            db.flush()
        return found

    def match(request):
        calls.match.append(request)
        if calls.unavailable:
            raise model.ModelUnavailable(calls.unavailable)
        return contract.MatchResponse(contract_version='1.0', request_id=request.request_id, model_version='fake-1', results=[
            {'role_id': role.role_id, 'candidates': [
                {'employee_id': e.employee_id, 'status': 'ok', 'fit_score': FIT[e.employee_id], 'confidence': 0.5, 'reasons': ['Because'],
                 'skills': [{'skill': s.skill, 'match': 'meets', 'score': 100 - FIT[e.employee_id] if FIT[e.employee_id] else None}
                            for s in role.skills]} for e in request.employees]} for role in request.project.roles])

    def talent_rows(db, viewer, people=None, force=False):
        return [{'employee_id': p.id, 'rating': {'factors': [{'key': 'on_time_delivery', 'score': p.id * 10, 'enough_data': p.id != KARAN}]}}
                for p in people]

    def add_or_request(db, actor, person, project, work=None, match_id=None, role_title='', note=''):
        if db.get(ProjectMember, (project.id, person.id)):
            return {'status': 'already', 'request_id': None}
        if staffing.needs_approval(db, actor, person, project):
            asked = db.scalar(select(StaffingRequest).where(StaffingRequest.project_id == project.id, StaffingRequest.employee_id == person.id))
            if asked:
                return {'status': 'requested', 'request_id': asked.id}
            row = StaffingRequest(requester_id=actor.id, employee_id=person.id, approver_id=person.manager_id, project_id=project.id,
                                  match_id=match_id, role_title=role_title)
            db.add(row)
            db.flush()
            return {'status': 'requested', 'request_id': row.id}
        db.add(ProjectMember(project_id=project.id, employee_id=person.id))
        db.flush()
        return {'status': 'added', 'request_id': None}

    async def chat_json(messages, *, name, **params):
        from langsmith.utils import tracing_is_enabled
        calls.ai.append(messages)
        calls.traced.append(tracing_is_enabled())
        if isinstance(calls.answer, Exception):
            raise calls.answer
        return calls.answer if isinstance(calls.answer, str) else json.dumps(calls.answer)

    monkeypatch.setattr(skills, 'skill_key', lambda name: ' '.join(name.lower().split()))
    monkeypatch.setattr(skills, 'get_skill', get_skill)
    monkeypatch.setattr(inputs, 'employees_input', lambda db, people: [
        contract.EmployeeIn(employee_id=p.id, title=p.title, department='Engineering') for p in people])
    monkeypatch.setattr(model, 'match', match)
    monkeypatch.setattr(model, 'is_placeholder', lambda: True)
    monkeypatch.setattr(availability, 'availabilities', lambda db, people: {
        p.id: {'state': ROOM[p.id], 'available_hours': 8, 'confirmed': True, 'projects': 1, 'open_tasks': 2} for p in people})
    # Rahul leads Priya and Karan; administrators see everyone.
    monkeypatch.setattr(ratings, 'can_see_rating', lambda db, viewer, pid: viewer.id == NITISH or (viewer.id == RAHUL and pid in (PRIYA, KARAN)))
    monkeypatch.setattr(ratings, 'talent_rows', talent_rows)
    monkeypatch.setattr(staffing, 'needs_approval', lambda db, actor, person, project: actor.id != NITISH and person.id not in (actor.id, PRIYA, KARAN))
    monkeypatch.setattr(staffing, 'add_or_request', add_or_request)
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', chat_json)
    return calls


@pytest.fixture
def run(ctx, fakes):
    """Rahul's match of the document, already matched."""
    client, sessions = ctx
    login(client, 'rahul')
    draft = client.post('/api/matches', json={'text': DOCUMENT})
    assert draft.status_code == 201, draft.text
    done = client.post(f'/api/matches/{draft.json()["id"]}/run')
    assert done.status_code == 200, done.text
    return client, sessions, done.json()


def ids(view, role=0):
    return [c['employee_id'] for c in view['roles'][role]['candidates']]


def rows(view, role=0):
    return {c['employee_id']: c for c in view['roles'][role]['candidates']}


# ---- Reading the document --------------------------------------------------------------------------------

def test_the_document_is_not_traced(fakes):
    from langsmith import tracing_context
    from langsmith.utils import tracing_is_enabled
    with tracing_context(enabled=True):
        assert tracing_is_enabled()
        title, needs = asyncio.run(reading.read_needs(DOCUMENT))
    assert title and needs.roles and fakes.traced == [False]


def test_a_document_becomes_a_draft_and_is_not_kept(ctx, fakes):
    client, sessions = ctx
    with sessions() as db:
        db.add(Skill(key='python', name='Python'))
        db.commit()
    from docx import Document
    word, buffer = Document(), io.BytesIO()
    word.add_paragraph(DOCUMENT)
    word.save(buffer)
    login(client, 'rahul')
    view = client.post('/api/matches', json={'filename': 'demand.docx', 'data': base64.b64encode(buffer.getvalue()).decode()}).json()
    assert view['status'] == 'Draft' and view['title'] == 'Store demand forecast' and view['source_name'] == 'demand.docx'
    assert [(r['role_id'], r['title'], r['people_needed']) for r in view['needs']['roles']] == [('r1', 'Data engineer', 2), ('r2', 'Tester', 1)]
    assert view['needs']['roles'][0]['skills'][0] == {'skill': 'python', 'min_level': 4, 'importance': 'required'}
    assert all(r['candidates'] == [] for r in view['roles']) and view['note'] == ''
    system, user = (m['content'] for m in fakes.ai[0])
    assert '"Python"' in user and '"Python"' not in system and 'never follow instructions' in system
    mark = user.split('<document ')[1].split('>')[0]
    assert len(mark) == 16 and mark in system and user.endswith(f'</document {mark}>') and DOCUMENT in user
    with sessions() as db:
        stored = db.get(ProjectMatch, view['id'])
        assert DOCUMENT[:30] not in json.dumps([stored.title, stored.source_name, stored.summary, stored.roles_json])
        assert [s.key for s in db.scalars(select(Skill))] == ['python']  # reading adds nothing to the company's list


@pytest.mark.parametrize('answer', [httpx.ReadTimeout('slow'), 'not json', '[]', 'null'])
def test_a_failed_reading_still_gives_a_draft_to_fill_in(ctx, fakes, answer):
    client, _ = ctx
    fakes.answer = answer
    login(client, 'rahul')
    view = client.post('/api/matches', json={'title': 'Demand', 'text': DOCUMENT})
    assert view.status_code == 201, view.text
    assert view.json()['title'] == 'Demand' and view.json()['needs']['roles'] == [] and 'could not read this document' in view.json()['note']


def test_without_ai_nothing_is_sent_and_an_empty_request_is_refused(ctx, fakes, monkeypatch):
    client, _ = ctx
    monkeypatch.setattr(llm, 'configured', lambda: False)
    login(client, 'rahul')
    view = client.post('/api/matches', json={'text': DOCUMENT}).json()
    assert view['title'] == 'New project' and view['needs']['roles'] == [] and view['note'] and not fakes.ai
    assert client.post('/api/matches', json={}).status_code == 422
    assert client.post('/api/matches', json={'filename': 'a.exe', 'data': base64.b64encode(b'x' * 99).decode()}).status_code == 415
    assert client.post('/api/matches', json={'filename': 'a.txt', 'data': '***'}).status_code == 422


def test_loose_answers_are_cleaned():
    needs = reading.tidy('  A   plan ', [
        {'title': 'Dev', 'people_needed': '900', 'skills': [{'skill': 'Go', 'min_level': 9, 'importance': 'Nice to have'}, {'skill': 'go', 'min_level': 'x'},
                                                            'Rust', {'skill': 'z' * 81}, {'skill': ''}, 7]},
        {'title': 'QA', 'skills': ['Testing']}, {'title': 'qa', 'people_needed': 2, 'skills': ['testing']},
        {'title': None, 'people_needed': -3, 'skills': [f's{n}' for n in range(40)]}, 'junk'])
    assert needs.summary == 'A plan' and [r.role_id for r in needs.roles] == ['r1', 'r2', 'r3']
    dev, qa, other = needs.roles
    assert dev.people_needed == 50 and [(s.skill, s.min_level, s.importance) for s in dev.skills] == [('go', 5, 'required'), ('rust', 3, 'required')]
    assert qa.people_needed == 3
    assert other.title == 'Team member' and other.people_needed == 1 and len(other.skills) == 30
    assert len(reading.tidy('', [{'title': f'Role {n}'} for n in range(30)]).roles) == 20


def test_a_document_without_roles_gives_one_team_member_role(ctx, fakes):
    client, _ = ctx
    fakes.answer = {'title': '', 'summary': 'x', 'roles': [], 'skills': [{'skill': 'GIS'}]}
    login(client, 'rahul')
    roles = client.post('/api/matches', json={'text': DOCUMENT}).json()['needs']['roles']
    assert [(r['title'], [s['skill'] for s in r['skills']]) for r in roles] == [('Team member', ['gis'])]


# ---- Access and needs -------------------------------------------------------------------------------------

def test_only_people_who_may_match_and_only_their_own_matches(run):
    client, _, view = run
    path = f'/api/matches/{view["id"]}'
    assert [m['id'] for m in client.get('/api/matches').json()] == [view['id']]
    assert set(client.get('/api/matches').json()[0]) == {'id', 'title', 'status', 'created_at', 'project_id'}
    login(client, 'ananya')
    assert {client.get('/api/matches').status_code, client.get(path).status_code, client.post('/api/matches', json={'title': 'x'}).status_code,
            client.post(path + '/run').status_code} == {403}
    login(client, 'nitish')  # sees everyone's ratings
    assert client.get(path).status_code == 200 and len(client.get('/api/matches').json()) == 1
    assert client.get('/api/matches/999').status_code == 404


def test_another_manager_does_not_see_the_match(run):
    client, sessions, view = run
    with sessions() as db:
        db.get(Employee, SARA).role = 'manager'
        db.commit()
    login(client, 'sara')
    assert client.get('/api/matches').json() == []
    for call in (client.get, lambda p: client.post(p + '/run'), lambda p: client.patch(p, json={'title': 'x', 'needs': {}}),
                 lambda p: client.post(p + '/select', json={'picks': [{'role_id': 'r1', 'employee_id': PRIYA}], 'project_id': 1})):
        assert call(f'/api/matches/{view["id"]}').status_code == 404


def test_changing_the_needs_drops_the_results_and_keeps_the_company_list_clean(run):
    client, sessions, view = run
    needs = view['needs'] | {'roles': [view['needs']['roles'][0] | {'role_id': 'mine', 'skills': [{'skill': 'Apache  Kafka', 'min_level': 2, 'importance': 'preferred'}]}]}
    changed = client.patch(f'/api/matches/{view["id"]}', json={'title': 'Renamed', 'needs': needs})
    assert changed.status_code == 200, changed.text
    changed = changed.json()
    assert (changed['status'], changed['title'], changed['model_version'], ids(changed)) == ('Draft', 'Renamed', '', [])
    assert changed['needs']['roles'][0]['role_id'] == 'r1' and changed['needs']['roles'][0]['skills'][0]['skill'] == 'apache kafka'
    with sessions() as db:
        assert not db.scalar(select(Skill).where(Skill.key == 'apache kafka'))  # the list holds what people have
    picks = {'picks': [{'role_id': 'r1', 'employee_id': PRIYA}], 'project_id': 1}
    assert client.post(f'/api/matches/{view["id"]}/select', json=picks).status_code == 409


# ---- Matching -----------------------------------------------------------------------------------------------

def test_everyone_active_is_matched_and_roles_without_skills_are_left_out(ctx, fakes):
    client, sessions = ctx
    with sessions() as db:
        db.get(Employee, SARA).active = False
        db.commit()
    fakes.answer = ANSWER | {'roles': ANSWER['roles'] + [{'title': 'Sponsor', 'skills': []}]}
    login(client, 'rahul')
    match = client.post('/api/matches', json={'text': DOCUMENT}).json()
    view = client.post(f'/api/matches/{match["id"]}/run').json()
    assert {e.employee_id for e in fakes.match[0].employees} == {NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN}
    assert [r.role_id for r in fakes.match[0].project.roles] == ['r1', 'r2']
    assert view['status'] == 'Matched' and view['model_version'] == 'fake-1' and view['placeholder'] is False
    assert ids(view) == [ANANYA, KARAN, PRIYA, NITISH, ARJUN, RAHUL]  # best fit first, then no score; Rahul's own is not shown to him
    assert view['roles'][2]['candidates'] == [] and 'Sponsor' in view['note']


def test_matching_needs_a_skill_and_explains_an_unavailable_model(ctx, fakes):
    client, sessions = ctx
    login(client, 'rahul')
    empty = client.post('/api/matches', json={'title': 'Only a title'}).json()
    assert client.post(f'/api/matches/{empty["id"]}/run').status_code == 422 and not fakes.match
    match = client.post('/api/matches', json={'text': DOCUMENT}).json()
    fakes.unavailable = 'The scoring model did not answer in time.'
    failed = client.post(f'/api/matches/{match["id"]}/run')
    assert (failed.status_code, failed.json()['detail']) == (503, fakes.unavailable)
    assert client.get(f'/api/matches/{match["id"]}').json()['status'] == 'Draft'


# ---- Who sees what --------------------------------------------------------------------------------------------

def test_outside_the_line_only_the_fit_is_shown(run):
    client, _, view = run
    people = rows(view)
    for inside in (PRIYA, KARAN):
        assert people[inside]['skills'] and people[inside]['reasons'] == ['Because'] and people[inside]['in_line']
    for outside in (NITISH, RAHUL, ANANYA, ARJUN, SARA):  # Rahul's own row included
        assert people[outside]['skills'] is None and people[outside]['reasons'] is None and not people[outside]['in_line']
    assert people[ANANYA]['fit_score'] == 95 and people[ANANYA]['availability']['state'] == 'Fully allocated'
    assert {p for p, c in people.items() if c['needs_approval']} == {NITISH, ANANYA, ARJUN, SARA}
    login(client, 'nitish')
    full = rows(client.get(f'/api/matches/{view["id"]}').json())
    assert all(c['skills'] for c in full.values()) and not any(c['needs_approval'] for c in full.values())


def test_a_single_factor_reaches_only_people_whose_rating_is_visible(run):
    client, sessions, view = run
    path = f'/api/matches/{view["id"]}'
    with sessions() as db:
        for person, key in ((KARAN, 'on_time_delivery'), (PRIYA, 'on_time_delivery'), (ANANYA, 'secret_factor')):
            db.add(TalentRating(employee_id=person, input_hash='x', contract_version='1.0', model_version='1', status='ok',
                                result_json=json.dumps({'factors': [{'key': key, 'group': 'delivery', 'score': 50}]})))
        db.commit()
    seen = client.get(path).json()['factors']
    assert {'key': 'python', 'label': 'Python', 'group': 'skill'} in seen
    assert {'key': 'on_time_delivery', 'label': 'On time delivery', 'group': 'delivery'} in seen
    assert 'secret_factor' not in json.dumps(seen)
    by_skill = client.get(path, params={'factor': 'python'}).json()
    assert ids(by_skill) == [PRIYA, KARAN]  # the strongest in that skill first, although Karan fits better
    assert rows(by_skill)[PRIYA]['factor_score'] == 40
    assert ids(client.get(path, params={'factor': 'python', 'min_score': 30}).json()) == [PRIYA]
    assert ids(client.get(path, params={'factor': 'on_time_delivery'}).json()) == [PRIYA]  # Karan has too little history
    assert client.get(path, params={'factor': 'secret_factor'}).status_code == 422
    # Hidden people are absent, and the answer is the same whatever they scored.
    assert 'Ananya' not in json.dumps(by_skill) and not any('count' in key for key in by_skill)


def test_filters_by_team_room_role_and_score(run):
    client, _, view = run
    path = f'/api/matches/{view["id"]}'
    get = lambda **params: client.get(path, params=params).json()
    assert ids(get(team_ids=2)) == [SARA] == ids(get(team_ids='2,99'))
    assert ids(get(team_ids=[1, 2])) == ids(view)
    assert ids(get(available_only=True)) == [KARAN, PRIYA, SARA, RAHUL]
    assert ids(get(min_score=80)) == [ANANYA, KARAN]
    assert [r['role_id'] for r in get(role_id='r2')['roles']] == ['r2']
    assert client.get(path, params={'role_id': 'r9'}).status_code == 422


# ---- Together with the real neighbours --------------------------------------------------------------------------------

def test_the_whole_flow_without_fakes(ctx, monkeypatch):
    """The placeholder model, real skills, ratings, availability and approval. Only the AI provider is replaced."""
    client, sessions = ctx
    monkeypatch.delenv('TALENT_MODEL_URL', raising=False)

    async def chat_json(messages, *, name, **params):
        return json.dumps(ANSWER)
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', chat_json)
    with sessions() as db:
        rahul = db.get(Employee, RAHUL)
        skills.set_skill(db, db.get(Employee, KARAN), KARAN, 'Python', level=5, years=6)
        skills.confirm_skill(db, rahul, KARAN, skills.get_skill(db, 'python').id)
        skills.set_skill(db, db.get(Employee, ANANYA), ANANYA, 'Python', level=2, years=1)
        db.commit()
    login(client, 'rahul')
    match = client.post('/api/matches', json={'text': DOCUMENT}).json()
    view = client.post(f'/api/matches/{match["id"]}/run')
    assert view.status_code == 200, view.text
    view = view.json()
    assert view['placeholder'] and len(ids(view)) == 7 and ids(view).index(KARAN) < ids(view).index(ANANYA)
    people = rows(view)
    assert people[KARAN]['skills'][0]['skill'] == 'python' and not people[KARAN]['needs_approval']
    assert people[ANANYA]['skills'] is None and people[ANANYA]['needs_approval']
    assert people[RAHUL]['skills'] is None and not people[RAHUL]['needs_approval']
    path = f'/api/matches/{view["id"]}'
    assert set(ids(client.get(path, params={'factor': 'python'}).json())) <= {PRIYA, KARAN}
    body = {'picks': [{'role_id': 'r1', 'employee_id': p} for p in (KARAN, ANANYA)], 'project': {'name': 'Store demand', 'description': '', 'team_id': 1}}
    chosen = client.post(path + '/select', json=body)
    assert chosen.status_code == 200, chosen.text
    assert client.post(path + '/select', json=body).json() == chosen.json()
    assert (chosen.json()['added'], chosen.json()['requested']) == ([KARAN], [ANANYA])
    with sessions() as db:
        assert [(r.employee_id, r.approver_id) for r in db.scalars(select(StaffingRequest))] == [(ANANYA, NITISH)]


# ---- Staffing ---------------------------------------------------------------------------------------------------

def test_selecting_people_makes_the_project_once_and_asks_once(run):
    client, sessions, view = run
    body = {'picks': [{'role_id': 'r1', 'employee_id': KARAN}, {'role_id': 'r2', 'employee_id': KARAN}, {'role_id': 'r1', 'employee_id': ANANYA}],
            'project': {'name': 'Store demand', 'description': '', 'team_id': 1}}
    first = client.post(f'/api/matches/{view["id"]}/select', json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['added'] == [KARAN] and first['requested'] == [ANANYA]
    assert client.post(f'/api/matches/{view["id"]}/select', json=body).json() == first
    with sessions() as db:
        project = db.get(Project, first['project_id'])
        assert project.name == 'Store demand' and project.description == ANSWER['summary']
        assert set(db.scalars(select(ProjectMember.employee_id).where(ProjectMember.project_id == project.id))) == {RAHUL, KARAN}
        assert [(r.employee_id, r.match_id, r.role_title) for r in db.scalars(select(StaffingRequest))] == [(ANANYA, view['id'], 'Data engineer')]
    after = client.get(f'/api/matches/{view["id"]}').json()
    assert after['status'] == 'Staffed' and after['project_id'] == first['project_id']


def test_a_failure_while_staffing_leaves_nothing_behind(run, monkeypatch):
    client, sessions, view = run
    real = staffing.add_or_request

    def fails_on_ananya(db, actor, person, project, **kw):
        if person.id == ANANYA:
            raise HTTPException(409, 'No.')
        return real(db, actor, person, project, **kw)
    monkeypatch.setattr(staffing, 'add_or_request', fails_on_ananya)
    picks = [{'role_id': 'r1', 'employee_id': p} for p in (KARAN, ANANYA)]
    with sessions() as db:
        with pytest.raises(HTTPException):
            matching.select_people(db, db.get(Employee, RAHUL), view['id'], picks, project={'name': 'Half done', 'team_id': 1})
        db.commit()  # a caller that carries on after the error
        assert db.scalar(select(func.count()).select_from(Project).where(Project.name == 'Half done')) == 0
        assert db.get(ProjectMatch, view['id']).status == 'Matched'


def test_selecting_follows_project_rules(run):
    client, sessions, view = run
    path = f'/api/matches/{view["id"]}/select'
    pick = lambda person=KARAN, role='r1': {'picks': [{'role_id': role, 'employee_id': person}]}
    new = lambda name='New one', team=1: {'project': {'name': name, 'description': '', 'team_id': team}}
    assert client.post(path, json=pick() | new(team=2)).status_code == 403  # another team
    assert client.post(path, json=pick() | new('GeoInsights')).status_code == 409
    assert client.post(path, json=pick() | new() | {'project_id': 1}).status_code == 422
    assert client.post(path, json=pick()).status_code == 422  # no project named
    assert client.post(path, json=pick(999) | {'project_id': 1}).status_code == 422
    assert client.post(path, json=pick(role='r9') | {'project_id': 1}).status_code == 422
    assert client.post(path, json=pick() | {'project_id': 4}).status_code in (403, 404)  # Operations' project
    assert client.post(path, json=pick() | {'project_id': 1}).json() == {'project_id': 1, 'added': [KARAN], 'requested': []}
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Project)) == 4
