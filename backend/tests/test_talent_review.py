"""Defects found by an independent review of the talent pool; each test failed before its fix."""
import io
import re
import zipfile
from datetime import timedelta
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from test_permissions import ctx, login, ANANYA, ARJUN, NITISH, PRIYA, RAHUL, SARA
from backend.app.core import permissions as perms
from backend.app.db.migrations import migrate
from backend.app.models import (Commitment, Employee, PermissionOverride, Project, ProjectMember, Role, RolePermission, StaffingRequest,
                                Team, WorkItem, now)
from backend.app.services.talent import contract, documents, inputs, matching, model, skills, staffing
from backend.app.services.work import today


def allow(db, person, resource, action, reach='everyone', effect='allow'):
    db.add(PermissionOverride(employee_id=person, resource=resource, action=action, effect=effect, reach=reach if effect == 'allow' else None))


def ask_for_sara(sessions):
    """Rahul wants Sara, who reports to Ananya, on a project he is on. Returns (request id, project id)."""
    with sessions() as db:
        for pid in (ANANYA, ARJUN):
            db.get(Employee, pid).role = 'manager'
        db.get(Employee, SARA).manager_id = ANANYA
        db.flush()
        project = Project(name='Approval test', team_id=db.get(Employee, RAHUL).team_id)
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, employee_id=RAHUL))
        db.flush()
        asked = staffing.add_or_request(db, db.get(Employee, RAHUL), db.get(Employee, SARA), project)
        assert asked['status'] == 'requested' and db.get(StaffingRequest, asked['request_id']).approver_id == ANANYA
        db.commit()
        return asked['request_id'], project.id


def on_project(sessions, project_id, person):
    with sessions() as db:
        return db.get(ProjectMember, (project_id, person)) is not None


def test_an_open_request_moves_to_the_persons_new_manager(ctx):
    client, sessions = ctx
    request_id, project_id = ask_for_sara(sessions)
    login(client, 'nitish')
    assert client.patch(f'/api/employees/{SARA}', json={'manager_id': ARJUN}).status_code == 200
    login(client, 'ananya')
    assert client.post(f'/api/staffing-requests/{request_id}/decide', json={'approve': True}).status_code == 404
    assert not on_project(sessions, project_id, SARA)
    login(client, 'arjun')
    assert [r['id'] for r in client.get('/api/staffing-requests').json()['to_decide']] == [request_id]
    assert client.post(f'/api/staffing-requests/{request_id}/decide', json={'approve': True}).json()['status'] == 'Approved'
    assert on_project(sessions, project_id, SARA)


def test_approval_does_nothing_once_the_requester_may_not_add_people(ctx):
    client, sessions = ctx
    request_id, project_id = ask_for_sara(sessions)
    with sessions() as db:
        db.get(Employee, RAHUL).role = 'employee'
        db.commit()
    login(client, 'ananya')
    decided = client.post(f'/api/staffing-requests/{request_id}/decide', json={'approve': True}).json()
    assert decided['status'] == 'Cancelled' and 'can no longer add people' in decided['decision_note']
    assert not on_project(sessions, project_id, SARA)


def test_creating_a_project_asks_for_people_outside_the_line(ctx):
    client, sessions = ctx
    with sessions() as db:
        allow(db, RAHUL, 'profiles', 'view')
        team = db.get(Employee, RAHUL).team_id
        db.commit()
    login(client, 'rahul')
    made = client.post('/api/projects', json={'name': 'Side door', 'description': '', 'team_id': team, 'member_ids': [PRIYA, SARA]})
    assert made.status_code == 201 and made.json()['requested'] == [SARA], made.text
    assert on_project(sessions, made.json()['id'], PRIYA) and not on_project(sessions, made.json()['id'], SARA)


def a_match(db, skill='gis'):
    user = db.get(Employee, NITISH)
    match = matching.ProjectMatch(created_by=user.id, title='Review')
    db.add(match)
    db.flush()
    matching.update_needs(db, user, match.id, 'Review', contract.ProjectNeeds(roles=[{'role_id': 'r1', 'title': 'Analyst', 'skills': [{'skill': skill}]}]))
    return user, match


def test_matching_sees_skills_that_were_only_typed_as_text(ctx):
    _, sessions = ctx
    with sessions() as db:
        db.get(Employee, SARA).skills = 'Beekeeping'
        user, match = a_match(db, 'beekeeping')
        matching.run_match(db, user, match.id)
        sara = next(c for c in matching.match_view(db, user, match.id)['roles'][0]['candidates'] if c['employee_id'] == SARA)
        assert [s['match'] for s in sara['skills']] != ['missing']


def test_results_for_old_needs_are_not_saved_on_new_ones(ctx, monkeypatch):
    _, sessions = ctx
    with sessions() as db:
        user, match = a_match(db)
        db.commit()
        real = model.match

        def slow(request):
            with sessions() as other:  # the manager corrects the needs while the model works
                matching.update_needs(other, other.get(Employee, NITISH), match.id, 'Review',
                                      contract.ProjectNeeds(roles=[{'role_id': 'r1', 'title': 'Cook', 'skills': [{'skill': 'cooking'}]}]))
                other.commit()
            return real(request)
        monkeypatch.setattr(model, 'match', slow)
        with pytest.raises(matching.HTTPException) as refused:
            matching.run_match(db, user, match.id)
        assert refused.value.status_code == 409
        db.rollback()
        db.refresh(match)
        assert match.status == 'Draft' and match.results_json == '[]'


def test_outsiders_show_no_confidence_and_nobody_sees_their_own_fit(ctx):
    client, sessions = ctx
    login(client, 'rahul')
    made = client.post('/api/matches', json={'title': 'Mine'}).json()['id']
    client.patch(f'/api/matches/{made}', json={'title': 'Mine', 'needs': {'summary': '', 'roles': [{'role_id': 'r1', 'title': 'Dev', 'skills': [{'skill': 'python'}]}]}})
    rows = {c['employee_id']: c for c in client.post(f'/api/matches/{made}/run').json()['roles'][0]['candidates']}
    assert rows[SARA]['confidence'] is None and rows[SARA]['fit_score'] is not None
    assert rows[RAHUL]['fit_score'] is None and rows[RAHUL]['confidence'] is None
    assert rows[PRIYA]['confidence'] is not None


def finished(db, *dates, due=0, **work):
    """A task Priya completed today. `dates`: (due in days, confirmed by) per revision."""
    task = WorkItem(title='Report', project_id=db.scalar(select(Project.id)), owner_id=PRIYA, status='Completed', completed_at=now(), **work)
    db.add(task)
    db.flush()
    for n, (days, confirmed) in enumerate(dates, 1):
        db.add(Commitment(work_item_id=task.id, revision=n, start_date=today(), due_date=today() + timedelta(days=days), effort_hours=4, confirmed_by=confirmed))
    db.flush()
    return task, lambda: next(t for t in inputs.employees_input(db, [db.get(Employee, PRIYA)])[0].completed_tasks if t.task_id == task.id)


def test_a_date_the_person_never_agreed_to_is_not_their_first_date(ctx):
    _, sessions = ctx
    with sessions() as db:
        _, sent = finished(db, (-3, None), (1, PRIYA), (2, PRIYA))
        assert (sent().first_due_date, sent().final_due_date) == (today() + timedelta(days=1), today() + timedelta(days=2))


def test_waiting_for_a_reviewer_is_not_late(ctx):
    _, sessions = ctx
    with sessions() as db:
        task, sent = finished(db, (-6, PRIYA))
        task.status = 'Awaiting Verification'
        task.ready_at = now() - timedelta(days=6)
        task.status = 'Completed'
        db.flush()
        assert sent().completed_on == today() - timedelta(days=6)
        task.status = 'In Progress'  # sent back: the next hand-in counts
        assert task.ready_at is None


def test_the_upgrade_knows_past_handovers_and_keeps_skills_visible_for_company_roles():
    engine = create_engine('sqlite://')
    migrate(engine)
    with Session(engine) as db:
        perms.ensure_default_roles(db)
        role = Role(key='role_x', name='Coach')
        db.add_all([role, Team(id=1, name='T')])
        db.flush()
        db.add_all([RolePermission(role_id=role.id, resource='profiles', action='view', reach='team'),
                    Employee(id=1, name='A', email='a@x.y', password_hash='', team_id=1), Project(id=1, name='P', team_id=1),
                    WorkItem(id=1, title='Moved', project_id=1, owner_id=1), WorkItem(id=2, title='Kept', project_id=1, owner_id=1)])
        db.commit()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO audit_events(actor_id, work_item_id, message, created_at) VALUES"
                          "(1, 1, 'Handed “Moved” over from B to A; awaiting their confirmation.', '2026-11-02 09:00:00.000000'),"
                          "(1, 2, 'Updated “Kept” · In Progress · 40%.', '2026-11-02 09:00:00.000000')"))
        conn.execute(text('DELETE FROM schema_migrations WHERE version = 11'))
    migrate(engine)
    with Session(engine) as db:
        assert db.get(WorkItem, 1).owner_since.isoformat() == '2026-11-02T09:00:00' and db.get(WorkItem, 2).owner_since is None
        assert perms.role_permissions(db, 'role_x') == {('profiles', 'view'): 'team', ('skills', 'view'): 'team', ('skills', 'edit'): 'own'}
    engine.dispose()


def test_denying_skills_hides_them(ctx):
    client, sessions = ctx
    with sessions() as db:
        allow(db, RAHUL, 'skills', 'view', effect='deny')
        db.commit()
    login(client, 'rahul')
    assert client.get(f'/api/people/{PRIYA}/skills').status_code == 403


def test_saved_placeholder_scores_keep_their_warning(ctx, monkeypatch):
    client, _ = ctx
    login(client, 'rahul')
    assert client.get('/api/talent').json()['model']['placeholder'] is True
    monkeypatch.setenv('TALENT_MODEL_URL', 'http://127.0.0.1:9')  # connected, but nothing answers
    assert client.get('/api/talent').json()['model'] == {'version': 'placeholder-1', 'placeholder': True}


def test_a_merged_cell_cannot_tie_up_the_server():
    from docx import Document
    word = Document()
    word.add_paragraph('We need a data engineer who knows Python and SQL well.')
    word.add_table(rows=1, cols=1).rows[0].cells[0].text = 'Level 4'
    plain, wide = io.BytesIO(), io.BytesIO()
    word.save(plain)
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(wide, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in source.namelist():
            data = source.read(item)
            if item == 'word/document.xml':
                data, changed = re.subn(rb'<w:tcPr>', rb'<w:tcPr><w:gridSpan w:val="2000000000"/>', data)
                assert changed == 1
            target.writestr(item, data)
    assert documents.extract_text('needs.docx', '', wide.getvalue()).endswith('Level 4')


def test_a_skill_changed_since_it_was_shown_is_not_confirmed(ctx):
    client, sessions = ctx
    login(client, 'priya')
    page = client.post(f'/api/people/{PRIYA}/skills', json={'name': 'Kubernetes', 'level': 2, 'years': 1}).json()
    skill_id = next(s['skill_id'] for s in page['skills'] if s['key'] == 'kubernetes')
    client.patch(f'/api/people/{PRIYA}/skills/{skill_id}', json={'level': 5, 'years': 9})
    login(client, 'rahul')
    path = f'/api/people/{PRIYA}/skills/{skill_id}/confirm'
    stale = client.post(path, json={'seen_level': 2, 'seen_years': 1})
    assert stale.status_code == 409 and 'changed' in stale.json()['detail']
    fresh = client.post(path, json={'level': 4, 'years': 9, 'seen_level': 5, 'seen_years': 9}).json()
    assert next((s['level'], s['manager_confirmed']) for s in fresh['skills'] if s['key'] == 'kubernetes') == (4, True)


def test_a_model_that_refuses_temperature_is_asked_again_without_it(monkeypatch):
    import asyncio
    import httpx
    from backend.app.core import llm
    for key, value in (('AI_BASE_URL', 'https://llm.example.test/v1'), ('AI_MODEL', 'picky'), ('AI_API_KEY', 'k')):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(llm, '_default_temperature_only', set())
    sent = []

    async def provider(messages, params=None, **_):
        sent.append(params)
        if 'temperature' in params:
            answer = httpx.Response(400, json={'error': {'param': 'temperature'}}, request=httpx.Request('POST', 'https://llm.example.test'))
            raise httpx.HTTPStatusError('refused', request=answer.request, response=answer)
        return {'choices': [{'message': {'content': '{}'}}]}
    monkeypatch.setattr(llm, '_chat_completion', provider)
    ask = lambda: asyncio.run(llm.chat_json([], name='x', temperature=0))
    assert ask() == '{}' and [('temperature' in p) for p in sent] == [True, False]
    assert ask() == '{}' and len(sent) == 3  # remembered: one call from now on


def test_a_document_the_provider_could_not_read_says_so(ctx, monkeypatch):
    import httpx
    from backend.app.core import llm

    async def broken(*_, **__):
        raise httpx.ConnectError('down')
    monkeypatch.setattr(llm, 'configured', lambda: True)
    monkeypatch.setattr(llm, 'chat_json', broken)
    client, _ = ctx
    login(client, 'rahul')
    made = client.post('/api/matches', json={'text': 'We need two Python developers for a new dashboard.'}).json()
    assert 'could not read' in made['note'] and 'could not read' in client.get(f'/api/matches/{made["id"]}').json()['note']
    needs = {'summary': '', 'roles': [{'role_id': 'r1', 'title': 'Dev', 'skills': [{'skill': 'python'}]}]}
    assert client.patch(f'/api/matches/{made["id"]}', json={'title': '', 'needs': needs}).json()['note'] == ''
