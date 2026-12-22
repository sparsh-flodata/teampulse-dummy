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
