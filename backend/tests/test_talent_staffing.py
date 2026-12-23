"""Approval for people outside the requester's reporting line (docs/TALENT_POOL.md, decision 11)."""
import pytest
from sqlalchemy import select
from test_permissions import ctx, login, NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA  # sets the test environment first
from test_workflows import work_body
from backend.app.models import Employee, Notification, PermissionOverride, Project, ProjectMember, ProjectMatch, StaffingRequest, WorkItem
from backend.app.services.talent import staffing
from backend.app.services.work import assign_work

AUTOMATION = 3  # Engineering's project; Sara (Operations) is not on it
TASK = 9  # unassigned, in AUTOMATION


@pytest.fixture
def cards(monkeypatch):
    sent = []
    monkeypatch.setattr('backend.app.services.talent.chat.queue_approval', lambda db, request: sent.append(request.id))
    return sent


@pytest.fixture
def org(ctx, cards):
    """Nitish leads Rahul and Ananya, both managers. Rahul leads Priya and Karan; Ananya leads Sara. Arjun is Nitish's."""
    client, sessions = ctx
    with sessions() as db:
        db.get(Employee, ANANYA).role = 'manager'
        db.get(Employee, SARA).manager_id = ANANYA
        db.commit()
    return client, sessions


def change(sessions, model, key, **fields):
    with sessions() as db:
        row = db.get(model, key)
        for name, value in fields.items():
            setattr(row, name, value)
        db.commit()


def notices(sessions, person_id, prefix):
    with sessions() as db:
        return [n.message for n in db.scalars(select(Notification).where(Notification.recipient_id == person_id).order_by(Notification.id)) if n.key.startswith(prefix)]


def on_project(sessions, person_id, project_id=AUTOMATION):
    with sessions() as db:
        return db.get(ProjectMember, (project_id, person_id)) is not None


def owner(sessions, work_id=TASK):
    with sessions() as db:
        return db.get(WorkItem, work_id).owner_id


def ask(client, name='rahul', work_id=TASK, employee_id=SARA):
    login(client, name)
    response = client.post(f'/api/work/{work_id}/assign', json={'employee_id': employee_id})
    assert response.status_code == 200, response.text
    return response.json()['staffing_request']


def decide(client, name, request_id, approve=True, note=''):
    login(client, name)
    return client.post(f'/api/staffing-requests/{request_id}/decide', json={'approve': approve, 'note': note})


def test_who_needs_approval(org):
    _, sessions = org
    with sessions() as db:
        person = {i: db.get(Employee, i) for i in range(1, 8)}
        project = db.get(Project, AUTOMATION)
        needs = lambda actor, target, where=project: staffing.needs_approval(db, person[actor], person[target], where)
        assert needs(RAHUL, SARA) and needs(RAHUL, SARA, None)  # another line; also before the project exists
        assert not needs(RAHUL, RAHUL, None) and not needs(RAHUL, KARAN, None)  # yourself, a direct report
        assert not needs(NITISH, SARA, None)  # an administrator
        assert not needs(RAHUL, ANANYA)  # already on the project
        assert needs(RAHUL, NITISH, None)  # your own manager is not below you
    # A manager under Rahul leads Sara now: anywhere below him is enough.
    change(sessions, Employee, SARA, manager_id=PRIYA)
    with sessions() as db:
        assert not staffing.needs_approval(db, db.get(Employee, RAHUL), db.get(Employee, SARA), None)


def test_administrator_means_editing_every_project(org):
    _, sessions = org
    with sessions() as db:
        db.add(PermissionOverride(employee_id=RAHUL, resource='projects', action='edit', effect='allow', reach='everyone'))
        db.commit()
    with sessions() as db:
        assert not staffing.needs_approval(db, db.get(Employee, RAHUL), db.get(Employee, SARA), None)


def test_the_approver_is_the_next_active_manager(org):
    _, sessions = org
    with sessions() as db:
        sara = db.get(Employee, SARA)
        assert staffing.approver_for(db, sara).id == ANANYA
        db.get(Employee, ANANYA).active = False
        assert staffing.approver_for(db, sara).id == NITISH
        sara.manager_id = None
        assert staffing.approver_for(db, sara) is None


def test_an_assigned_task_waits_for_approval(org, cards):
    c, sessions = org
    login(c, 'rahul')
    response = c.post(f'/api/work/{TASK}/assign', json={'employee_id': SARA}).json()
    waiting = response['staffing_request']
    assert response['owner_id'] is None and waiting['status'] == 'Pending' and waiting['approver_name'] == 'Ananya Rao'
    assert not on_project(sessions, SARA) and cards == [waiting['id']]
    assert len(notices(sessions, ANANYA, 'staffing-request:')) == 1 and not notices(sessions, SARA, 'assigned:')
    mine = c.get('/api/staffing-requests').json()
    assert mine['to_decide'] == [] and [r['id'] for r in mine['mine']] == [waiting['id']] and mine['mine'][0]['can_cancel']
    login(c, 'ananya')
    row = c.get('/api/staffing-requests').json()['to_decide'][0]
    assert row.keys() == {'id', 'status', 'requester_id', 'requester_name', 'employee_id', 'employee_name', 'approver_id', 'approver_name', 'project_id',
                          'project_name', 'work_item_id', 'work_title', 'role_title', 'note', 'decision_note', 'created_at', 'decided_at', 'can_decide', 'can_cancel'}
    assert row['can_decide'] and not row['can_cancel'] and row['work_title'] == 'Workflow analytics dashboard'

    done = decide(c, 'ananya', waiting['id'], note='From Monday')
    assert done.status_code == 200 and done.json()['status'] == 'Approved' and done.json()['decision_note'] == 'From Monday'
    assert owner(sessions) == SARA and on_project(sessions, SARA)
    assert notices(sessions, SARA, 'assigned:9:') and 'From Monday' in notices(sessions, RAHUL, 'staffing-result:')[0]
    # On the project now: her next task there needs nobody's approval.
    login(c, 'rahul')
    created = c.post('/api/work', json=work_body(owner=SARA, project_id=AUTOMATION, title='Second task')).json()
    assert created['owner_id'] == SARA and created['staffing_request'] is None


def test_a_decline_changes_nothing_and_tells_only_the_requester(org):
    c, sessions = org
    waiting = ask(c)
    assert decide(c, 'ananya', waiting['id'], approve=False, note='Busy until March').json()['status'] == 'Declined'
    assert owner(sessions) is None and not on_project(sessions, SARA)
    assert 'Busy until March' in notices(sessions, RAHUL, 'staffing-result:')[0]
    assert not notices(sessions, SARA, 'staffing') and not notices(sessions, SARA, 'assigned:')
    assert ask(c)['id'] != waiting['id']  # he may ask again later


def test_only_the_approver_or_an_administrator_decides_and_only_once(org):
    c, sessions = org
    waiting = ask(c)
    assert decide(c, 'rahul', waiting['id']).status_code == 403  # the requester
    assert decide(c, 'karan', waiting['id']).status_code == 404  # not involved
    assert decide(c, 'sara', waiting['id']).status_code == 404
    assert decide(c, 'nitish', waiting['id']).status_code == 200  # an administrator
    again = decide(c, 'ananya', waiting['id'], approve=False)
    assert again.status_code == 409 and 'already approved' in again.json()['detail']
    assert owner(sessions) == SARA


def test_a_second_click_that_read_the_request_earlier_loses(org):
    c, sessions = org
    waiting = ask(c)
    with sessions() as db:
        stale = db.get(StaffingRequest, waiting['id'])
        assert staffing._claim(db, stale, 'Declined') and not staffing._claim(db, stale, 'Approved')
        assert stale.status == 'Declined'


def test_with_no_manager_every_administrator_is_asked(org, cards):
    c, sessions = org
    change(sessions, Employee, SARA, manager_id=None)
    waiting = ask(c)
    assert waiting['approver_name'] is None and cards == [waiting['id']] and notices(sessions, NITISH, 'staffing-request:')
    assert decide(c, 'ananya', waiting['id']).status_code == 404  # no longer her person
    login(c, 'nitish')
    assert c.get('/api/staffing-requests').json()['to_decide'][0]['id'] == waiting['id']
    assert decide(c, 'nitish', waiting['id']).json()['status'] == 'Approved'


def test_creating_work_for_someone_else_s_report(org):
    c, sessions = org
    login(c, 'rahul')
    created = c.post('/api/work', json=work_body(owner=SARA, project_id=AUTOMATION, title='Cross-team review'))
    assert created.status_code == 201, created.text
    body = created.json()
    assert body['owner_id'] is None and body['staffing_request']['approver_name'] == 'Ananya Rao' and not on_project(sessions, SARA)
    decide(c, 'ananya', body['staffing_request']['id'])
    assert owner(sessions, body['id']) == SARA


def test_adding_a_member(org):
    c, sessions = org
    login(c, 'rahul')
    page = c.post(f'/api/projects/{AUTOMATION}/members', json={'employee_id': SARA})
    assert page.status_code == 201, page.text
    waiting = page.json()['staffing_request']
    assert waiting['status'] == 'Pending' and SARA not in {m['id'] for m in page.json()['members']}
    assert c.post(f'/api/projects/{AUTOMATION}/members', json={'employee_id': KARAN}).status_code == 409  # already on it
    assert c.post(f'/api/projects/{AUTOMATION}/members', json={'employee_id': 999}).status_code == 422
    decide(c, 'ananya', waiting['id'])
    assert on_project(sessions, SARA) and notices(sessions, SARA, 'project-added:')
    # An administrator adds people at once.
    login(c, 'nitish')
    added = c.post('/api/projects/4/members', json={'employee_id': ARJUN}).json()
    assert added['staffing_request'] is None and ARJUN in {m['id'] for m in added['members']}


def test_one_decision_settles_every_request_for_that_person_and_project(org, cards):
    c, sessions = org
    login(c, 'rahul')
    member = c.post(f'/api/projects/{AUTOMATION}/members', json={'employee_id': SARA}).json()['staffing_request']
    assert ask(c)['id'] == member['id']  # the open request takes the task on
    assert ask(c)['id'] == member['id']  # asking twice changes nothing
    login(c, 'rahul')
    second = c.post('/api/work', json=work_body(owner=SARA, project_id=AUTOMATION, title='Second task')).json()
    assert second['staffing_request']['id'] != member['id'] and cards == [member['id']]  # no second card
    assert len(notices(sessions, ANANYA, 'staffing-request:')) == 3
    decide(c, 'ananya', member['id'])
    assert owner(sessions) == SARA and owner(sessions, second['id']) == SARA
    assert len(notices(sessions, RAHUL, 'staffing-result:')) == 2
    login(c, 'ananya')
    assert c.get('/api/staffing-requests').json()['to_decide'] == []


def test_a_request_for_a_task_that_went_to_someone_else_is_closed(org):
    c, sessions = org
    waiting = ask(c)
    login(c, 'rahul')
    assert c.post(f'/api/work/{TASK}/assign', json={'employee_id': KARAN}).json()['owner_id'] == KARAN
    late = decide(c, 'ananya', waiting['id'])
    assert late.status_code == 409 and 'already cancelled' in late.json()['detail']
    assert owner(sessions) == KARAN and not on_project(sessions, SARA)
    assert 'Karan Shah' in notices(sessions, RAHUL, 'staffing-result:')[0]


def test_asking_for_someone_else_replaces_the_earlier_choice(org):
    c, sessions = org
    with sessions() as db:
        db.delete(db.get(ProjectMember, (AUTOMATION, ARJUN)))
        db.commit()
    first, second = ask(c), ask(c, employee_id=ARJUN)
    with sessions() as db:
        assert db.get(StaffingRequest, first['id']).status == 'Cancelled' and db.get(StaffingRequest, second['id']).status == 'Pending'


@pytest.mark.parametrize('model, key, fields, reason', [
    (Employee, SARA, {'active': False}, 'active account'),
    (Employee, RAHUL, {'active': False}, 'active account'),
    (Employee, RAHUL, {'role': 'employee'}, 'no longer assign'),
    (Project, AUTOMATION, {'archived': True}, 'archived'),
    (WorkItem, TASK, {'status': 'Completed'}, 'already completed'),
])
def test_an_approval_that_can_no_longer_be_carried_out(org, model, key, fields, reason):
    c, sessions = org
    waiting = ask(c)
    change(sessions, model, key, **fields)
    late = decide(c, 'ananya', waiting['id'])
    assert late.status_code == 200, late.text
    assert late.json()['status'] == 'Cancelled' and reason in late.json()['decision_note']
    assert owner(sessions) is None and not on_project(sessions, SARA) and notices(sessions, RAHUL, 'staffing-result:')


def test_someone_picked_in_matching_joins_even_when_the_task_is_gone(org):
    c, sessions = org
    with sessions() as db:
        match = ProjectMatch(created_by=RAHUL, title='New project')
        db.add(match)
        db.flush()
        rahul, sara, project = db.get(Employee, RAHUL), db.get(Employee, SARA), db.get(Project, AUTOMATION)
        asked = staffing.add_or_request(db, rahul, sara, project, match_id=match.id, role_title='Analyst')
        assert asked['status'] == 'requested'
        assert staffing.add_or_request(db, rahul, db.get(Employee, KARAN), project, match_id=match.id) == {'status': 'already', 'request_id': None}
        assert staffing.add_or_request(db, rahul, db.get(Employee, KARAN), db.get(Project, 4), match_id=match.id) == {'status': 'added', 'request_id': None}
        db.commit()
    assert ask(c)['id'] == asked['request_id']
    change(sessions, WorkItem, TASK, status='Completed')
    assert decide(c, 'ananya', asked['request_id']).json()['status'] == 'Approved'
    assert on_project(sessions, SARA) and owner(sessions) is None


def test_only_the_requester_cancels_and_only_while_it_waits(org):
    c, sessions = org
    waiting = ask(c)
    login(c, 'ananya')
    assert c.post(f'/api/staffing-requests/{waiting["id"]}/cancel').status_code == 403
    login(c, 'rahul')
    assert c.post(f'/api/staffing-requests/{waiting["id"]}/cancel').json()['status'] == 'Cancelled'
    assert c.post(f'/api/staffing-requests/{waiting["id"]}/cancel').status_code == 409
    assert decide(c, 'ananya', waiting['id']).status_code == 409 and not on_project(sessions, SARA)
    assert notices(sessions, ANANYA, 'staffing-cancelled:')


def test_an_employee_still_cannot_assign_others(org, cards):
    c, sessions = org
    login(c, 'karan')
    assert c.post(f'/api/work/{TASK}/assign', json={'employee_id': SARA}).status_code == 403
    with sessions() as db:
        taken = assign_work(db, db.get(Employee, KARAN), db.get(WorkItem, TASK), KARAN)  # taking open work for yourself
        assert taken.owner_id == KARAN and cards == []
