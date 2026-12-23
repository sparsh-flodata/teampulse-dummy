"""Ratings, availability, the model adapter and the model service (docs/TALENT_POOL.md, area B)."""
import importlib.util
import json
import sys
import types
from datetime import date, datetime, timedelta
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from test_permissions import ctx, login, NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA  # sets the test environment first
from backend.app.models import (
    Commitment, Dependency, Employee, EmployeeRecord, EmployeeSkill, PermissionOverride, Project, ProjectMember, Skill, TalentRating, WorkItem, now,
)
from backend.app.services.talent import availability, contract, inputs, model, placeholder, ratings
from backend.app.services.work import capacity, today


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No model service, and no memory of an earlier test."""
    for name in ('TALENT_MODEL_URL', 'TALENT_MODEL_TOKEN', 'TALENT_MODEL_TIMEOUT'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model, '_version', {'checked': None, 'health': None, 'answered': None})
    monkeypatch.setattr(ratings, '_failed', {'at': None})


def add_skill(db, employee_id, key, level=None, years=None, confirmed=False):
    skill = db.scalar(select(Skill).where(Skill.key == key)) or Skill(key=key, name=key.title())
    db.add(skill)
    db.flush()
    db.add(EmployeeSkill(employee_id=employee_id, skill_id=skill.id, level=level, years=years, manager_confirmed=confirmed))
    db.commit()


def finish(db, owner, days_ago=10, late=0, moved=0, skill='Python'):
    """A completed task: `late` days after its last agreed date, which had moved by `moved` days."""
    done = datetime.combine(today() - timedelta(days=days_ago), datetime.min.time()) + timedelta(hours=6)
    final = done.date() - timedelta(days=late)
    work = WorkItem(title='Finished', project_id=1, owner_id=owner, status='Completed', required_skills=skill, completed_at=done, created_at=done - timedelta(days=30))
    db.add(work)
    db.flush()
    db.add(Commitment(work_item_id=work.id, revision=1, start_date=final - timedelta(days=20), due_date=final - timedelta(days=moved), effort_hours=8))
    if moved:
        db.add(Commitment(work_item_id=work.id, revision=2, start_date=final - timedelta(days=20), due_date=final, effort_hours=12))
    db.commit()
    return work


def wait(db, work, start, end, owner=RAHUL, status='Verified'):
    """A dependency open from `start` to `end` days before the task was completed."""
    dep = Dependency(work_item_id=work.id, requester_id=work.owner_id, owner_id=owner, deliverable='Input', due_date=today(),
                     status=status, created_at=work.completed_at - timedelta(days=start))
    dep.resolved_at = None if end is None else work.completed_at - timedelta(days=end)
    db.add(dep)
    db.commit()


# ---- What the model is told ---------------------------------------------------------------------------

def test_input_carries_dates_skills_and_experience_but_nobody_s_name(ctx):
    _, sessions = ctx
    with sessions() as db:
        add_skill(db, PRIYA, 'python', 4, 3, True)
        db.add(EmployeeRecord(employee_id=PRIYA, total_experience_years=6))
        old, recent = finish(db, PRIYA, days_ago=400, skill='Testing'), finish(db, PRIYA, moved=5, skill='Python, SQL')
        priya = db.get(Employee, PRIYA)
        entry = inputs.employees_input(db, [priya])[0]
        assert [t.task_id for t in entry.completed_tasks] == [recent.id]  # the older one is outside the 12 months
        task = entry.completed_tasks[0]
        assert (task.final_due_date - task.first_due_date).days == 5 and task.completed_on == task.final_due_date
        assert task.estimated_hours == 12 and task.skills == ['python', 'sql'] and task.days_blocked_by_others == 0
        assert entry.total_experience_years == 6 and entry.department == 'Engineering'
        assert entry.skills[0].model_dump() == {'skill': 'python', 'level': 4, 'years': 3, 'last_used': task.completed_on, 'manager_confirmed': True}
        text = entry.model_dump_json()
        assert 'Priya' not in text and '@' not in text and old.id not in [t.task_id for t in entry.completed_tasks]


def test_a_task_without_an_agreed_date_is_left_out(ctx):
    _, sessions = ctx
    with sessions() as db:
        work = finish(db, PRIYA)
        db.delete(db.scalar(select(Commitment).where(Commitment.work_item_id == work.id)))
        db.commit()
        assert inputs.employees_input(db, [db.get(Employee, PRIYA)])[0].completed_tasks == []


def test_blocked_days_merge_overlaps_and_ignore_the_persons_own_work(ctx):
    _, sessions = ctx
    with sessions() as db:
        def days(work):
            return next(t for t in inputs.employees_input(db, [db.get(Employee, PRIYA)])[0].completed_tasks if t.task_id == work.id).days_blocked_by_others
        work = finish(db, PRIYA)
        wait(db, work, 10, 6)
        wait(db, work, 8, 5)       # overlaps: 10..5
        wait(db, work, 3, 2)       # apart: one more day
        wait(db, work, 1, -4)      # resolved after completion: counts up to completion
        wait(db, work, 20, 11, owner=PRIYA)
        assert days(work) == 7
        wait(db, work, 4, 3)
        dep = db.scalar(select(Dependency).order_by(Dependency.id.desc()).limit(1))
        dep.resolved_at = None     # resolved before the date was recorded
        db.commit()
        assert days(work) is None


def test_the_number_of_queries_does_not_grow_with_people(ctx):
    # A page of the whole company must not send a set of queries per person.
    _, sessions = ctx
    with sessions() as db:
        for person in (PRIYA, KARAN, ANANYA):
            finish(db, person)
        def count(people):
            seen = []
            listen = lambda *a: seen.append(1)
            event.listen(db.get_bind(), 'before_cursor_execute', listen)
            ratings.talent_rows(db, viewer, people)
            event.remove(db.get_bind(), 'before_cursor_execute', listen)
            return len(seen)
        viewer, everyone = db.get(Employee, NITISH), list(db.scalars(select(Employee)))
        ratings.talent_rows(db, viewer, everyone)
        assert count(everyone) == count([db.get(Employee, PRIYA)])


# ---- The placeholder ------------------------------------------------------------------------------------

def employee(i=1, skills=(), tasks=(), total=None):
    return contract.EmployeeIn(employee_id=i, title='Analyst', department='Data', total_experience_years=total, skills=list(skills), completed_tasks=list(tasks))


def task(i, late=0, blocked=0, moved=0):
    due = date(2026, 12, 1)
    return contract.TaskIn(task_id=i, project_id=1, skills=['python'], priority='High', estimated_hours=8, first_due_date=due - timedelta(days=moved),
                           final_due_date=due, completed_on=due + timedelta(days=late), days_blocked_by_others=blocked)


def rate_one(person):
    request = contract.RateRequest(request_id='r', as_of=date(2026, 12, 23), employees=[person])
    return placeholder.rate(request).results[0]


def test_the_placeholder_does_not_punish_waiting_for_others():
    on_time = lambda *tasks: next(f for f in rate_one(employee(tasks=tasks)).factors if f.key == 'on_time_delivery').score
    assert on_time(task(1), task(2, late=3, blocked=3)) == 100
    assert on_time(task(1), task(2, late=3, blocked=1)) == 50
    assert on_time(task(1), task(2, late=3, blocked=None)) == 100  # waiting time unknown: left out
    assert on_time(task(1, late=3, blocked=None)) is None


def test_the_placeholder_says_unknown_instead_of_zero():
    nothing = rate_one(employee())
    assert nothing.status == 'insufficient_data' and nothing.overall.score is None and all(f.score is None for f in nothing.factors)
    unstated = rate_one(employee(skills=[contract.SkillIn(skill='python')]))
    assert unstated.skills[0].score is None and unstated.status == 'insufficient_data'
    used = rate_one(employee(skills=[contract.SkillIn(skill='python')], tasks=[task(n) for n in range(9)]))
    assert 0 < used.skills[0].score <= 60
    levels = [rate_one(employee(skills=[contract.SkillIn(skill='python', level=n)])).skills[0].score for n in range(1, 6)]
    assert levels == sorted(levels) and len(set(levels)) == 5


def test_the_placeholder_ranks_fit_by_the_needed_skills():
    needs = contract.ProjectNeeds(roles=[contract.RoleNeed(role_id='r1', title='Engineer', skills=[
        contract.SkillNeed(skill='python', min_level=4), contract.SkillNeed(skill='sql', min_level=3, importance='preferred')])])
    skill = lambda key, level: contract.SkillIn(skill=key, level=level)
    people = [employee(1, [skill('python', 5), skill('sql', 4)]), employee(2, [skill('python', 4)]), employee(3, [skill('python', 2), skill('sql', 3)]),
              employee(4, [skill('excel', 5)]), employee(5)]
    answer = model.match(contract.MatchRequest(request_id='m', as_of=date(2026, 12, 23), employees=people, project=needs))
    fit = {c.employee_id: c for c in answer.results[0].candidates}
    assert fit[1].fit_score > fit[2].fit_score > fit[3].fit_score > fit[4].fit_score == 0
    assert fit[5].status == 'insufficient_data' and fit[5].fit_score is None
    assert [s.match for s in fit[3].skills] == ['below', 'meets'] and fit[2].skills[1].match == 'missing'


# ---- Who sees what --------------------------------------------------------------------------------------

def names_seen(client, name):
    login(client, name)
    body = client.get('/api/talent').json()
    return body, {p['employee_id']: p for p in body['people']}


def test_people_see_their_own_skill_scores_and_nothing_else(ctx):
    client, sessions = ctx
    with sessions() as db:
        add_skill(db, ANANYA, 'react', 4, 5, True)
        for _ in range(6):
            finish(db, ANANYA, late=2, skill='React')
    body, people = names_seen(client, 'ananya')
    assert set(people) == {ANANYA} and body['factors'] == [] and body['model']['version'] == ''
    assert people[ANANYA]['rating'] is None and people[ANANYA]['skills'][0]['score'] > 70
    own = client.get(f'/api/people/{ANANYA}/talent')
    assert own.json()['rating'] is None
    for word in ('delivery', 'overall', 'limited', 'factor', 'confidence', 'on_time'):
        assert word not in own.text
    assert client.get(f'/api/people/{PRIYA}/talent').status_code == 403
    assert client.get('/api/people/999/talent').status_code == 404


def test_managers_see_their_line_but_not_their_own_rating(ctx):
    client, sessions = ctx
    with sessions() as db:
        add_skill(db, PRIYA, 'python', 3)
        add_skill(db, RAHUL, 'python', 5)
    _, people = names_seen(client, 'rahul')
    assert set(people) == {RAHUL, PRIYA, KARAN}
    assert people[PRIYA]['rating']['overall'] is not None and people[RAHUL]['rating'] is None
    assert client.get(f'/api/people/{RAHUL}/talent').json()['rating'] is None
    assert client.get(f'/api/people/{ANANYA}/talent').status_code == 403
    _, people = names_seen(client, 'nitish')
    assert set(people) == {NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA} and people[NITISH]['rating'] is not None


def test_a_company_can_let_people_see_their_own_rating(ctx):
    client, sessions = ctx
    with sessions() as db:
        db.add(PermissionOverride(employee_id=ANANYA, resource='ratings', action='view', effect='allow', reach='own'))
        add_skill(db, ANANYA, 'react', 4)
    _, people = names_seen(client, 'ananya')
    assert set(people) == {ANANYA} and people[ANANYA]['rating']['overall'] is not None


def test_delivery_needs_five_completed_tasks(ctx):
    client, sessions = ctx
    with sessions() as db:
        add_skill(db, PRIYA, 'python', 3)
        for _ in range(4):
            finish(db, PRIYA)
    login(client, 'rahul')
    def rating():
        r = client.get(f'/api/people/{PRIYA}/talent').json()['rating']
        return r, {f['key']: f for f in r['factors']}
    r, factors = rating()
    assert r['limited'] and r['completed_tasks'] == 4
    assert factors['on_time_delivery'] == {'key': 'on_time_delivery', 'label': 'On time delivery', 'group': 'delivery', 'score': None,
                                           'confidence': None, 'reasons': ['Not enough data'], 'enough_data': False}
    assert factors['technical_skill']['score'] is not None and factors['technical_skill']['enough_data']
    with sessions() as db:
        finish(db, PRIYA)
    r, factors = rating()
    assert not r['limited'] and factors['on_time_delivery']['score'] == 100 and factors['on_time_delivery']['enough_data']


def test_the_list_filters_by_team_state_and_words(ctx):
    client, sessions = ctx
    with sessions() as db:
        add_skill(db, KARAN, 'gis mapping', 4)
    login(client, 'nitish')
    ids = lambda query: {p['employee_id'] for p in client.get('/api/talent?' + query).json()['people']}
    assert ids('team_ids=2') == {SARA} and ids('team_ids=1,2') == ids('team_ids=1&team_ids=2') == set(range(1, 8))
    assert ids('state=Unknown') == {PRIYA, SARA} and ids('q=mapping') == {KARAN} and ids('q=react+engineer') == {NITISH, ANANYA, KARAN}
    assert client.get('/api/talent?team_ids=x').status_code == 422


# ---- When it is calculated --------------------------------------------------------------------------------

@pytest.fixture
def service(monkeypatch):
    """A stand-in for the model service: answers with the placeholder's numbers under its own version."""
    monkeypatch.setenv('TALENT_MODEL_URL', 'http://talent-model:9000/')
    state = types.SimpleNamespace(calls=[], version='2.3.0', health=None, change=None, fail=None)

    def post(url, content, headers, timeout):
        request = json.loads(content)
        state.calls.append((url, request, headers))
        if state.fail:
            raise state.fail
        kind, scorer = (contract.MatchRequest, placeholder.match) if url.endswith('/match') else (contract.RateRequest, placeholder.rate)
        body = scorer(kind.model_validate(request)).model_dump(mode='json') | {'model_version': state.version}
        if state.change:
            body = state.change(body) or body
        return httpx.Response(200, content=body if isinstance(body, bytes) else json.dumps(body), request=httpx.Request('POST', url))

    def get(url, headers, timeout):
        return httpx.Response(200 if state.health else 404, json={'model_version': state.health}, request=httpx.Request('GET', url))
    monkeypatch.setattr(model.httpx, 'post', post)
    monkeypatch.setattr(model.httpx, 'get', get)
    return state


def rows_for(sessions, viewer=RAHUL, people=(PRIYA,), force=False):
    with sessions() as db:
        return ratings.talent_rows(db, db.get(Employee, viewer), [db.get(Employee, i) for i in people], force=force)


def test_a_rating_is_reused_until_its_input_changes(ctx, service):
    _, sessions = ctx
    with sessions() as db:
        add_skill(db, PRIYA, 'python', 3)
    first = rows_for(sessions)[0]['rating']
    assert first['model_version'] == '2.3.0' and not first['outdated']
    assert rows_for(sessions)[0]['rating'] == first and len(service.calls) == 1
    with sessions() as db:
        db.scalar(select(EmployeeSkill).order_by(EmployeeSkill.id)).level = 5
        db.commit()
    rows = rows_for(sessions, people=(PRIYA, KARAN))
    assert rows[0]['rating']['overall'] > first['overall'] and len(service.calls) == 2
    rows_for(sessions, people=(PRIYA, KARAN), force=True)
    assert len(service.calls) == 3
    with sessions() as db:
        assert db.scalar(select(func.count(TalentRating.id)).where(TalentRating.employee_id == PRIYA)) == 3
    url, request, headers = service.calls[0]
    assert url == 'http://talent-model:9000/rate' and 'Authorization' not in headers and [e['employee_id'] for e in request['employees']] == [PRIYA]


def test_a_new_model_version_scores_people_again(ctx, service, monkeypatch):
    _, sessions = ctx
    service.health = '2.3.0'
    rows_for(sessions)
    rows_for(sessions)
    assert len(service.calls) == 1
    service.health = service.version = '3.0.0'
    rows_for(sessions)
    assert len(service.calls) == 1  # /health is read at most every five minutes
    model._version['checked'] -= model.HEALTH_EVERY + 1
    assert rows_for(sessions)[0]['rating']['model_version'] == '3.0.0' and len(service.calls) == 2
    # A service whose /health and answers disagree must not be asked on every visit.
    model._version['checked'] -= model.HEALTH_EVERY + 1
    service.version = '3.0.0-gpu'
    rows_for(sessions, force=True)
    model._version['checked'] -= model.HEALTH_EVERY + 1
    rows_for(sessions)
    assert len(service.calls) == 3


def test_connecting_the_model_replaces_placeholder_ratings(ctx, monkeypatch, request):
    _, sessions = ctx
    assert rows_for(sessions)[0]['rating']['model_version'] == 'placeholder-1'
    request.getfixturevalue('service')
    assert rows_for(sessions)[0]['rating']['model_version'] == '2.3.0'


def test_a_failing_model_leaves_the_last_rating_and_everything_else(ctx, service):
    client, sessions = ctx
    with sessions() as db:
        add_skill(db, PRIYA, 'python', 3)
    before = rows_for(sessions)[0]['rating']
    service.fail = httpx.ConnectError('refused')
    with sessions() as db:
        db.scalar(select(EmployeeSkill).order_by(EmployeeSkill.id)).level = 5
        db.commit()
    _, people = names_seen(client, 'rahul')
    assert people[PRIYA]['rating'] == before | {'outdated': True}
    assert people[KARAN]['rating'] is None and people[KARAN]['availability']['state'] == 'Available'  # never rated
    calls = len(service.calls)
    rows_for(sessions)
    assert len(service.calls) == calls  # not asked again for a minute
    service.fail = None
    assert not rows_for(sessions, force=True)[0]['rating']['outdated']


def test_an_error_for_one_person_keeps_their_last_rating(ctx, service):
    _, sessions = ctx
    before = rows_for(sessions)[0]['rating']
    service.change = lambda body: body['results'][0].update(status='error', overall={'score': None, 'confidence': None})
    after = rows_for(sessions, people=(PRIYA, KARAN), force=True)
    assert after[0]['rating'] == before | {'outdated': True} and after[1]['rating'] is not None


# ---- The adapter ----------------------------------------------------------------------------------------------

def broken(**changes):
    return lambda body: body | changes


@pytest.mark.parametrize('change', [
    broken(request_id='another'),
    broken(contract_version='2.0'),
    broken(error={'code': 'invalid_input', 'message': 'secret detail'}),
    broken(results=[]),
    lambda body: body['results'].append(body['results'][0]),
    lambda body: body['results'][0].update(employee_id=999),
    lambda body: body['results'][0]['overall'].update(score=140),
    lambda body: body['results'][0]['overall'].update(score=float('nan')),
    lambda body: body['results'][0].update(status='great'),
    lambda body: b'<html>Bad gateway</html>',
], ids=['request', 'contract', 'error', 'missing', 'twice', 'unknown', 'range', 'nan', 'status', 'html'])
def test_an_answer_that_breaks_the_contract_is_not_used(service, caplog, change):
    service.change = change
    request = contract.RateRequest(request_id='r', as_of=today(), employees=[employee(1, [contract.SkillIn(skill='python', level=3)])])
    with pytest.raises(model.ModelUnavailable) as error:
        model.rate(request)
    assert str(error.value).endswith('.') and 'secret' not in str(error.value) + caplog.text and '140' not in caplog.text


@pytest.mark.parametrize('failure', [httpx.ReadTimeout('slow'), httpx.ConnectError('refused'), httpx.InvalidURL('bad')])
def test_network_failures_become_one_kind_of_error(service, failure):
    service.fail = failure
    with pytest.raises(model.ModelUnavailable):
        model.rate(contract.RateRequest(request_id='r', as_of=today(), employees=[]))


def test_a_match_must_cover_every_role_and_person(service, monkeypatch):
    monkeypatch.setenv('TALENT_MODEL_TOKEN', 'shared')
    needs = contract.ProjectNeeds(roles=[contract.RoleNeed(role_id=r, title=r, skills=[contract.SkillNeed(skill='python')]) for r in ('r1', 'r2')])
    request = contract.MatchRequest(request_id='m', as_of=today(), employees=[employee(1), employee(2)], project=needs)
    assert len(model.match(request).results) == 2 and service.calls[0][2]['Authorization'] == 'Bearer shared'
    for change in (lambda b: b['results'].pop(), lambda b: b['results'][1]['candidates'].pop(), lambda b: b['results'][1].update(role_id='r9')):
        service.change = lambda body, change=change: change(body) and None
        with pytest.raises(model.ModelUnavailable):
            model.match(request)


# ---- Availability ------------------------------------------------------------------------------------------------

def test_availability_counts_live_projects_and_open_tasks(ctx):
    _, sessions = ctx
    with sessions() as db:
        ananya = db.get(Employee, ANANYA)  # member of projects 1-3, two open tasks in 2
        found = availability.availability(db, ananya)
        room = capacity(db, ananya)
        assert found == {'state': room['state'], 'available_hours': room['available'], 'confirmed': True, 'projects': 3, 'open_tasks': 2}
        db.get(Project, 2).archived = True
        db.delete(db.get(ProjectMember, (3, ANANYA)))
        db.commit()
        assert availability.availability(db, ananya) | {'available_hours': 0} == {
            'state': 'Available', 'available_hours': 0, 'confirmed': True, 'projects': 1, 'open_tasks': 0}
        priya = availability.availability(db, db.get(Employee, PRIYA))
        assert priya['state'] == 'Unknown' and priya['available_hours'] is None and not priya['confirmed']
        assert not any(key in db.info for key in availability._CACHES)


# ---- The model service ----------------------------------------------------------------------------------------------

class NumpyNumber:
    """Like numpy.float64 to json: not serializable, but item() gives the plain number."""
    def item(self):
        return 78.5


def test_the_service_wraps_a_package(monkeypatch):
    package = types.ModuleType('their_package')
    package.rate_employees = lambda r: {'contract_version': '1.0', 'request_id': r['request_id'], 'model_version': '2.3.0', 'results': r['employees'],
                                        'score': NumpyNumber()}
    package.match_project = lambda r: {'score': float('nan')}
    monkeypatch.setitem(sys.modules, 'their_package', package)
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)  # leave nothing in talent_model/
    monkeypatch.setenv('TALENT_MODEL_PACKAGE', 'their_package')
    monkeypatch.setenv('TALENT_MODEL_TOKEN', 'shared')
    spec = importlib.util.spec_from_file_location('talent_model_app', Path(__file__).parents[2] / 'talent_model/app.py')
    service_app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service_app)
    client = TestClient(service_app.app, raise_server_exceptions=False)
    assert client.get('/health').json() == {'status': 'ok', 'model_version': '2.3.0'}
    body = {'request_id': 'r', 'employees': [{'employee_id': 1}]}
    assert client.post('/rate', json=body).status_code == 401
    client.headers['Authorization'] = 'Bearer shared'
    answer = client.post('/rate', json=body).json()
    assert answer['results'] == body['employees'] and answer['score'] == 78.5
    failed = client.post('/match', json=body)
    assert failed.status_code == 500 and 'nan' not in failed.text.lower()
