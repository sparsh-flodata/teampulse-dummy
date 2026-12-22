"""Roles, permissions, overrides and the super-admin rules (docs/ACCESS_AND_ONBOARDING.md)."""
import os
os.environ['DATABASE_URL'] = 'sqlite://'
os.environ['SEED_DEMO'] = 'true'
os.environ['DEMO_PASSWORD'] = 'test-password-2026!'
os.environ['AI_BASE_URL'] = ''
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from backend.app.db.session import Base, get_db
from backend.app.main import app
from backend.app.api.routes.auth import attempts
from backend.app.core import permissions as perms
from backend.app.models import Employee, Role, RolePermission, PermissionOverride
from backend.app.seed.pilot import seed

HEADERS = {'X-TeamPulse-Request': '1'}
NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA = range(1, 8)


@pytest.fixture
def ctx():
    attempts.clear()
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        seed(db)
        perms.ensure_default_roles(db)
        db.commit()
    def override():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = override
    client = TestClient(app, headers=HEADERS)
    yield client, sessions
    app.dependency_overrides.clear()
    engine.dispose()


def login(client, name):
    client.headers.pop('Authorization', None)
    response = client.post('/api/auth/login', json={'email': name + '@teampulse.local', 'password': 'test-password-2026!'})
    assert response.status_code == 200, response.text
    client.headers['Authorization'] = 'Bearer ' + response.json()['access_token']
    return response.json()['user']


def person(sessions, pid):
    with sessions() as db:
        return db.get(Employee, pid).role


def test_seeding_stores_roles_and_makes_the_admin_a_super_admin(ctx):
    _, sessions = ctx
    with sessions() as db:
        assert {r.key for r in db.scalars(select(Role))} == {'super_admin', 'admin', 'manager', 'employee'}
        assert db.scalar(select(Role).where(Role.is_default.is_(True))).key == 'employee'
        assert db.get(Employee, NITISH).role == 'super_admin'
        assert perms.effective(db.get(Employee, NITISH), db)['roles.edit'] == 'everyone'
        # Running it again changes nothing.
        perms.ensure_default_roles(db)
        assert db.scalar(select(RolePermission.id).where(RolePermission.role_id == db.scalar(select(Role.id).where(Role.key == 'super_admin')))) is None


def test_seeded_roles_keep_todays_reach(ctx):
    _, sessions = ctx
    with sessions() as db:
        rahul, ananya = db.get(Employee, RAHUL), db.get(Employee, ANANYA)
        assert perms.reach_ids(db, rahul, 'tasks', 'edit') == {RAHUL, PRIYA, KARAN}
        assert perms.manages(db, rahul, 'tasks', 'edit', PRIYA) and not perms.manages(db, rahul, 'tasks', 'edit', RAHUL)
        assert not perms.manages(db, rahul, 'tasks', 'edit', ANANYA)
        assert perms.reach_ids(db, ananya, 'profiles', 'view') == {ANANYA}
        assert perms.leads(rahul, db) and not perms.leads(ananya, db)


def test_a_role_edit_changes_access(ctx):
    _, sessions = ctx
    with sessions() as db:
        manager = db.scalar(select(Role).where(Role.key == 'manager'))
        row = db.scalar(select(RolePermission).where(RolePermission.role_id == manager.id, RolePermission.resource == 'profiles', RolePermission.action == 'view'))
        row.reach = 'everyone'
        db.commit()
    client, _ = ctx
    login(client, 'rahul')
    assert client.get(f'/api/people/{SARA}/profile').status_code == 200


def test_a_person_override_beats_the_role(ctx):
    client, sessions = ctx
    with sessions() as db:
        db.add(PermissionOverride(employee_id=RAHUL, resource='profiles', action='view', effect='deny'))
        db.add(PermissionOverride(employee_id=ANANYA, resource='profiles', action='view', effect='allow', reach='everyone'))
        db.commit()
    login(client, 'rahul')
    assert client.get(f'/api/people/{PRIYA}/profile').status_code == 403
    login(client, 'ananya')
    assert client.get(f'/api/people/{SARA}/profile').status_code == 200


def test_super_admins_ignore_overrides(ctx):
    _, sessions = ctx
    with sessions() as db:
        db.add(PermissionOverride(employee_id=NITISH, resource='roles', action='edit', effect='deny'))
        db.commit()
        assert perms.everyone(db.get(Employee, NITISH), 'roles', 'edit', db)


def test_the_last_super_admin_cannot_leave(ctx):
    client, sessions = ctx
    with sessions() as db:
        db.get(Employee, RAHUL).role = 'admin'
        db.commit()
    login(client, 'rahul')
    # Admins cannot touch a super-admin account, nor give the role.
    assert client.patch(f'/api/employees/{NITISH}', json={'role': 'admin'}).status_code == 403
    assert client.patch(f'/api/employees/{NITISH}', json={'active': False}).status_code == 403
    assert client.patch(f'/api/employees/{ANANYA}', json={'role': 'super_admin'}).status_code == 403
    login(client, 'nitish')
    # Nobody changes their own role or deactivates themselves.
    assert client.patch(f'/api/employees/{NITISH}', json={'role': 'admin'}).status_code == 409
    assert client.patch(f'/api/employees/{NITISH}', json={'active': False}).status_code == 409
    # Appoint a second super-admin; then the first can step down through them.
    assert client.patch(f'/api/employees/{ANANYA}', json={'role': 'super_admin'}).status_code == 200
    login(client, 'ananya')
    assert client.patch(f'/api/employees/{NITISH}', json={'role': 'admin'}).status_code == 200
    assert person(sessions, NITISH) == 'admin'
    with sessions() as db:
        assert perms.activated_super_admin_ids(db) == {ANANYA}
        with pytest.raises(Exception) as refused:
            perms.ensure_not_last_super_admin(db, db.get(Employee, ANANYA))
        assert refused.value.status_code == 409
        # A deactivated super-admin does not count.
        db.get(Employee, NITISH).role = 'super_admin'
        db.get(Employee, NITISH).active = False
        db.flush()
        with pytest.raises(Exception):
            perms.ensure_not_last_super_admin(db, db.get(Employee, ANANYA))


def test_unknown_roles_are_refused(ctx):
    client, _ = ctx
    login(client, 'nitish')
    assert client.patch(f'/api/employees/{ANANYA}', json={'role': 'wizard'}).status_code == 422


def test_roles_are_given_only_within_your_own(ctx):
    _, sessions = ctx
    with sessions() as db:
        rahul, admin = db.get(Employee, RAHUL), db.get(Employee, NITISH)
        admin.role = 'admin'
        assert perms.can_assign_role(rahul, 'employee', db)
        assert not perms.can_assign_role(rahul, 'admin', db)
        assert perms.can_assign_role(admin, 'manager', db)
        assert not perms.can_assign_role(admin, 'super_admin', db)
        assert perms.covers('reports', 'direct') and not perms.covers('team', 'reports') and perms.covers('team', 'own')


def test_the_workspace_reports_effective_permissions(ctx):
    client, _ = ctx
    login(client, 'ananya')
    state = client.get('/api/state').json()
    assert state['permissions']['tasks.edit'] == 'own' and 'roles.edit' not in state['permissions']
    rahul = next(p for p in state['directory'] if p['id'] == RAHUL)
    assert rahul['can_lead'] and not next(p for p in state['directory'] if p['id'] == ANANYA)['can_lead']


# ---- Slice 2: role editor and per-person overrides -----------------------------------------------------

def test_super_admin_builds_a_role_and_assigns_it(ctx):
    client, sessions = ctx
    login(client, 'nitish')
    catalogue = client.get('/api/roles').json()
    assert {r['key'] for r in catalogue['roles']} >= {'super_admin', 'admin', 'manager', 'employee'}
    assert any(c['resource'] == 'roles' and c['organisation_wide'] for c in catalogue['catalogue'])
    created = client.post('/api/roles', json={'name': 'HR', 'permissions': {'hr_fields.view': 'everyone', 'profiles.view': 'everyone'}})
    assert created.status_code == 201, created.text
    key = created.json()['key']
    assert client.patch(f'/api/employees/{SARA}', json={'role': key}).status_code == 200
    login(client, 'sara')
    assert client.get(f'/api/people/{PRIYA}/profile').status_code == 200
    assert client.get('/api/state').json()['user']['role_name'] == 'HR'


def test_organisation_wide_permissions_only_reach_everyone(ctx):
    client, _ = ctx
    login(client, 'nitish')
    assert client.post('/api/roles', json={'name': 'Odd', 'permissions': {'settings.edit': 'team'}}).status_code == 422
    assert client.post('/api/roles', json={'name': 'Odd', 'permissions': {'nothing.view': 'own'}}).status_code == 422


def test_the_super_admin_role_and_your_own_role_are_locked(ctx):
    client, sessions = ctx
    login(client, 'nitish')
    assert client.patch('/api/roles/super_admin', json={'name': 'Boss'}).status_code == 409
    assert client.delete('/api/roles/super_admin').status_code == 409
    with sessions() as db:
        db.get(Employee, RAHUL).role = 'admin'
        db.add(PermissionOverride(employee_id=RAHUL, resource='roles', action='edit', effect='allow', reach='everyone'))
        db.add(PermissionOverride(employee_id=RAHUL, resource='roles', action='view', effect='allow', reach='everyone'))
        db.commit()
    login(client, 'rahul')
    # Rahul can edit roles, but not his own, and not beyond what he holds.
    assert client.patch('/api/roles/admin', json={'name': 'Big admin'}).status_code == 409
    assert client.patch('/api/roles/employee', json={'permissions': {'roles.create': 'everyone'}}).status_code == 403
    ok = client.patch('/api/roles/employee', json={'permissions': {'tasks.view': 'team'}})
    assert ok.status_code == 200, ok.text
    assert ok.json()['permissions'] == {'tasks.view': 'team'}
    # Nor his own exceptions, nor a super-admin's.
    assert client.post(f'/api/employees/{RAHUL}/permissions', json={'overrides': {}}).status_code == 409
    assert client.post(f'/api/employees/{NITISH}/permissions', json={'overrides': {}}).status_code == 409


def test_a_held_role_cannot_be_deleted_and_the_default_moves(ctx):
    client, _ = ctx
    login(client, 'nitish')
    assert client.delete('/api/roles/manager').status_code == 409
    assert client.delete('/api/roles/employee').status_code == 409  # default, and held
    key = client.post('/api/roles', json={'name': 'Contractor', 'permissions': {'tasks.view': 'own'}}).json()['key']
    assert client.patch(f'/api/roles/{key}', json={'is_default': True}).status_code == 200
    roles = {r['key']: r for r in client.get('/api/roles').json()['roles']}
    assert roles[key]['is_default'] and not roles['employee']['is_default']
    assert client.delete(f'/api/roles/{key}').status_code == 409  # the default
    assert client.patch('/api/roles/employee', json={'is_default': True}).status_code == 200
    assert client.delete(f'/api/roles/{key}').status_code == 200


def test_person_exceptions_are_set_and_audited(ctx):
    client, sessions = ctx
    login(client, 'nitish')
    response = client.post(f'/api/employees/{ANANYA}/permissions', json={'overrides': {
        'profiles.view': {'effect': 'allow', 'reach': 'everyone'}, 'tasks.create': {'effect': 'deny'}}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['effective']['profiles.view'] == 'everyone' and 'tasks.create' not in body['effective']
    assert client.post(f'/api/employees/{ANANYA}/permissions', json={'overrides': {'tasks.view': {'effect': 'allow'}}}).status_code == 422
    assert client.post(f'/api/employees/{ANANYA}/permissions', json={'overrides': {}}).json()['overrides'] == {}
    from backend.app.models import AuditEvent
    with sessions() as db:
        assert any('permission exceptions for Ananya' in e.message for e in db.scalars(select(AuditEvent)))


def test_people_without_the_permission_cannot_see_roles(ctx):
    client, _ = ctx
    login(client, 'rahul')
    assert client.get('/api/roles').status_code == 403
    assert client.post('/api/roles', json={'name': 'Mine'}).status_code == 403
