"""Setup wizard, invites, sign-up approval, Google sign-in, bulk import, checklists and offboarding
(docs/ACCESS_AND_ONBOARDING.md, slices 4-7). No AI provider is used."""
import os
os.environ['DATABASE_URL'] = 'sqlite://'
os.environ['SEED_DEMO'] = 'true'
os.environ['DEMO_PASSWORD'] = 'test-password-2026!'
os.environ['AI_BASE_URL'] = ''
import base64
import io
import sys
import types
import zipfile
from datetime import date
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import backend.app.core.security as security
from backend.app.db.session import Base, get_db
from backend.app.main import app
from backend.app.api.routes.auth import attempts
from backend.app.core import permissions as perms
from backend.app.models import Employee, RefreshToken, Team, WorkItem
from backend.app.models.onboarding import Checklist, ChecklistItem, Invitation, OffboardingRecord
from backend.app.seed.pilot import seed
from backend.app.services import mailer, setup as setup_service, workspace_settings

HEADERS = {'X-TeamPulse-Request': '1'}
PASSWORD = 'test-password-2026!'
NITISH, RAHUL, ANANYA, ARJUN, PRIYA, KARAN, SARA = range(1, 8)


@pytest.fixture
def status_log(monkeypatch):
    """Stands in for the employee database's set_status / status_of (built separately)."""
    calls, current = [], {}
    module = types.ModuleType('backend.app.services.employee_db')

    def set_status(db, employee_id, status, end_date=None):
        calls.append((employee_id, status, end_date))
        current[employee_id] = status
    module.set_status = set_status
    module.status_of = lambda db, employee_id: current.get(employee_id, 'Active')
    monkeypatch.setitem(sys.modules, 'backend.app.services.employee_db', module)
    return calls


def _client(seeded=True):
    attempts.clear()
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    if seeded:
        with sessions() as db:
            seed(db)
            perms.ensure_default_roles(db)
            db.commit()

    def override():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = override
    return TestClient(app, headers=HEADERS), sessions, engine


@pytest.fixture
def ctx(monkeypatch, status_log):
    monkeypatch.setattr(security, 'ALLOWED_EMAIL_DOMAINS', ('teampulse.local', 'example.com'))
    client, sessions, engine = _client()
    yield client, sessions
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, 'deliver', lambda config, message: sent.append(message))
    return sent


def login(client, name, password=PASSWORD, domain='teampulse.local'):
    client.headers.pop('Authorization', None)
    response = client.post('/api/auth/login', json={'email': f'{name}@{domain}', 'password': password})
    assert response.status_code == 200, response.text
    client.headers['Authorization'] = 'Bearer ' + response.json()['access_token']
    return response.json()['user']


def token_of(url):
    return url.split('invite=', 1)[1]


def configure_email(client):
    response = client.patch('/api/workspace-settings', json={'smtp_host': 'smtp.example.com', 'smtp_from': 'teampulse@example.com'})
    assert response.status_code == 200, response.text


# ---- Slice 4: setup wizard ----------------------------------------------------------------------------

def test_setup_wizard_needs_the_logged_code_once(monkeypatch, status_log):
    client, sessions, engine = _client(seeded=False)
    try:
        assert client.get('/api/setup').json()['needed'] is True
        with sessions() as db:
            code = setup_service.issue_code(db)
            db.commit()
        body = {'code': 'WRONG-CODE', 'company_name': 'Acme', 'allowed_domains': ['acme.test'], 'team_name': 'Leadership',
                'name': 'Ada Admin', 'email': 'ada@acme.test', 'password': 'long-password-2026'}
        assert client.post('/api/setup', json=body).status_code == 403
        assert client.post('/api/setup', json=body | {'code': code, 'email': 'ada@other.test'}).status_code == 422
        done = client.post('/api/setup', json=body | {'code': code.lower()})
        assert done.status_code == 200, done.text
        assert done.json()['user']['role'] == 'super_admin'
        assert client.get('/api/setup').json() == {'needed': False, 'company_name': 'Acme'}
        assert client.post('/api/setup', json=body | {'code': code}).status_code == 409
        options = client.get('/api/auth/options').json()
        assert options['self_registration'] == 'off' and options['setup_needed'] is False
        with sessions() as db:
            assert workspace_settings.allowed_domains(db) == ('acme.test',)
            assert db.scalar(select(Team.name)) == 'Leadership'
            assert setup_service.issue_code(db) is None  # set up: no more codes
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_workspace_settings_hide_secrets_and_protect_your_own_domain(ctx):
    client, _ = ctx
    login(client, 'ananya')
    assert client.get('/api/workspace-settings').status_code == 403
    login(client, 'nitish')
    saved = client.patch('/api/workspace-settings', json={'company_name': 'Pilot', 'smtp_host': 'smtp.example.com',
                                                          'smtp_password': 'secret', 'smtp_from': 'a@example.com'}).json()
    assert saved['company_name'] == 'Pilot' and saved['smtp_password_set'] and 'smtp_password' not in saved
    assert saved['email_configured'] is True
    assert client.patch('/api/workspace-settings', json={'allowed_domains': ['example.com']}).status_code == 422
    assert client.patch('/api/workspace-settings', json={'google_signin': 'on'}).status_code == 422


# ---- Slice 4: invites ------------------------------------------------------------------------------------

def test_an_invite_becomes_an_account_only_when_accepted(ctx, mail, status_log):
    client, sessions = ctx
    login(client, 'nitish')
    no_email = client.post('/api/invites', json={'name': 'Nia New', 'email': 'nia@example.com', 'team_id': 1, 'manager_id': RAHUL})
    assert no_email.status_code == 201, no_email.text
    assert no_email.json()['emailed'] is False and 'not set up' in no_email.json()['email_error']
    configure_email(client)
    invited = client.post('/api/invites', json={'name': 'Omar Odd', 'email': 'omar@example.com', 'team_id': 1, 'role': 'manager'}).json()
    assert invited['emailed'] is True and len(mail) == 1 and invited['invite_url'] in mail[0].get_content()
    assert client.post('/api/invites', json={'name': 'Omar Again', 'email': 'omar@example.com', 'team_id': 1}).status_code == 409
    assert client.post('/api/invites', json={'name': 'Out Side', 'email': 'x@gmail.com', 'team_id': 1}).status_code == 422
    pending = client.get('/api/invites').json()['invites']
    assert {p['email'] for p in pending} == {'nia@example.com', 'omar@example.com'}
    nia_id = no_email.json()['employee_id']
    # Not an account yet.
    client.headers.pop('Authorization')
    with sessions() as db:
        assert not db.get(Employee, nia_id).active
    token = token_of(no_email.json()['invite_url'])
    assert client.get(f'/api/invites/accept/{token}').json()['email'] == 'nia@example.com'
    assert client.post('/api/invites/accept', json={'token': token, 'password': 'short'}).status_code == 422
    accepted = client.post('/api/invites/accept', json={'token': token, 'password': 'nia-password-2026'})
    assert accepted.status_code == 200, accepted.text
    assert client.post('/api/invites/accept', json={'token': token, 'password': 'nia-password-2026'}).status_code == 404
    login(client, 'nia', 'nia-password-2026', 'example.com')
    assert (nia_id, 'Invited', None) in status_log and (nia_id, 'Active', None) in status_log


def test_invites_expire_can_be_renewed_and_withdrawn(ctx, status_log):
    client, sessions = ctx
    login(client, 'nitish')
    first = client.post('/api/invites', json={'name': 'Lee Late', 'email': 'lee@example.com', 'team_id': 1}).json()
    renewed = client.post(f'/api/invites/{first["employee_id"]}/resend', json={'send': False}).json()
    assert client.get(f'/api/invites/accept/{token_of(first["invite_url"])}').status_code == 404  # the old link stops
    from datetime import timedelta
    from backend.app.models import now
    with sessions() as db:
        inv = db.scalar(select(Invitation).where(Invitation.employee_id == first['employee_id']))
        inv.expires_at = now() - timedelta(minutes=1)
        db.commit()
    assert client.get(f'/api/invites/accept/{token_of(renewed["invite_url"])}').status_code == 410
    assert client.delete(f'/api/invites/{first["employee_id"]}').status_code == 200
    assert client.get('/api/invites').json()['invites'] == []
    assert (first['employee_id'], 'Left', None) in status_log


def test_managers_invite_only_into_their_own_line_and_with_the_default_role(ctx):
    client, _ = ctx
    login(client, 'rahul')
    assert client.post('/api/invites', json={'name': 'Team Mate', 'email': 'mate@example.com', 'team_id': 2}).status_code == 403
    assert client.post('/api/invites', json={'name': 'Team Mate', 'email': 'mate@example.com', 'team_id': 1, 'role': 'manager'}).status_code == 403
    ok = client.post('/api/invites', json={'name': 'Team Mate', 'email': 'mate@example.com', 'team_id': 1})
    assert ok.status_code == 201, ok.text
    login(client, 'ananya')
    assert client.post('/api/invites', json={'name': 'Nope Person', 'email': 'nope@example.com', 'team_id': 1}).status_code == 403


def test_only_super_admins_invite_super_admins_and_invited_ones_do_not_count(ctx):
    client, sessions = ctx
    login(client, 'nitish')
    invited = client.post('/api/invites', json={'name': 'Sue Super', 'email': 'sue@example.com', 'team_id': 1, 'role': 'super_admin'}).json()
    with sessions() as db:
        assert perms.activated_super_admin_ids(db) == {NITISH}  # Sue has not accepted
        db.get(Employee, RAHUL).role = 'admin'
        db.commit()
    login(client, 'rahul')
    assert client.post('/api/invites', json={'name': 'Bob Boss', 'email': 'bob@example.com', 'team_id': 1, 'role': 'super_admin'}).status_code == 403
    client.headers.pop('Authorization')
    client.post('/api/invites/accept', json={'token': token_of(invited['invite_url']), 'password': 'sue-password-2026'})
    with sessions() as db:
        assert perms.activated_super_admin_ids(db) == {NITISH, invited['employee_id']}


# ---- Slice 4: self-registration and Google sign-in -------------------------------------------------------

def test_sign_ups_wait_for_approval(ctx, status_log):
    client, sessions = ctx
    body = {'name': 'Sam Signup', 'email': 'sam@example.com', 'password': 'sam-password-2026'}
    assert client.post('/api/auth/register', json=body).status_code == 403  # invite-only by default
    login(client, 'nitish')
    client.patch('/api/workspace-settings', json={'self_registration': 'approval'})
    client.headers.pop('Authorization')
    assert client.post('/api/auth/register', json=body).status_code == 202
    blocked = client.post('/api/auth/login', json={'email': 'sam@example.com', 'password': body['password']})
    assert blocked.status_code == 403 and 'approval' in blocked.json()['detail']
    login(client, 'rahul')
    assert client.get('/api/invites').json()['signups'] == []  # managers do not approve sign-ups
    login(client, 'nitish')
    signups = client.get('/api/invites').json()['signups']
    assert [s['email'] for s in signups] == ['sam@example.com']
    sam = signups[0]['employee_id']
    assert client.post(f'/api/signups/{sam}/approve', json={'team_id': 2, 'manager_id': SARA}).status_code == 422  # Sara cannot lead
    assert client.post(f'/api/signups/{sam}/approve', json={'team_id': 2, 'manager_id': NITISH}).status_code == 200
    login(client, 'sam', 'sam-password-2026', 'example.com')
    assert (sam, 'Awaiting approval', None) in status_log
    # A declined sign-up never gets in.
    client.headers.pop('Authorization')
    client.post('/api/auth/register', json=body | {'email': 'dee@example.com', 'name': 'Dee Decline'})
    login(client, 'nitish')
    dee = client.get('/api/invites').json()['signups'][0]['employee_id']
    assert client.post(f'/api/signups/{dee}/decline').status_code == 200
    assert client.post('/api/auth/login', json={'email': 'dee@example.com', 'password': body['password']}).status_code == 401


def test_google_sign_in(ctx, monkeypatch):
    import backend.app.api.routes.setup as setup_route
    client, sessions = ctx
    claims = {'email': 'ananya@teampulse.local', 'email_verified': True, 'name': 'Ananya Rao'}
    monkeypatch.setattr(setup_route, 'verify_google', lambda credential, client_id: dict(claims))
    credential = {'credential': 'x' * 40}
    assert client.post('/api/auth/google', json=credential).status_code == 403  # off
    login(client, 'nitish')
    assert client.patch('/api/workspace-settings', json={'google_signin': 'on', 'google_client_id': 'id.apps.googleusercontent.com'}).status_code == 200
    invited = client.post('/api/invites', json={'name': 'Gia Google', 'email': 'gia@example.com', 'team_id': 1}).json()
    client.headers.pop('Authorization')
    assert client.get('/api/auth/options').json()['google_client_id'] == 'id.apps.googleusercontent.com'
    assert client.post('/api/auth/google', json=credential).json()['user']['id'] == ANANYA
    claims['email'] = 'gia@example.com'
    assert client.post('/api/auth/google', json=credential).status_code == 200  # accepting the invite by Google
    with sessions() as db:
        assert db.get(Employee, invited['employee_id']).active
    claims['email'] = 'stranger@example.com'
    assert client.post('/api/auth/google', json=credential).status_code == 403  # invite-only
    with sessions() as db:
        workspace_settings.put(db, 'self_registration', 'approval')
        db.commit()
    assert client.post('/api/auth/google', json=credential).status_code == 202
    claims['email'] = 'someone@gmail.com'
    assert client.post('/api/auth/google', json=credential).status_code == 403
    claims.update(email='x@example.com', email_verified=False)
    assert client.post('/api/auth/google', json=credential).status_code == 401


# ---- Slice 6: onboarding checklists ---------------------------------------------------------------------

TEMPLATE = {'name': 'Engineering onboarding', 'team_ids': [1], 'items': [
    {'title': 'Set up your laptop', 'owner_kind': 'new_hire', 'due_offset_days': 0},
    {'title': 'Intro meeting with the team', 'owner_kind': 'manager', 'due_offset_days': 2},
    {'title': 'Create accounts', 'owner_kind': 'role', 'owner_ref': 'super_admin', 'due_offset_days': 1}]}


def test_checklists_from_invite_to_active(ctx, status_log):
    client, sessions = ctx
    login(client, 'ananya')
    assert client.post('/api/checklist-templates', json=TEMPLATE).status_code == 403
    login(client, 'nitish')
    template = client.post('/api/checklist-templates', json=TEMPLATE)
    assert template.status_code == 201, template.text
    general = client.post('/api/checklist-templates', json=TEMPLATE | {'name': 'Everyone', 'team_ids': []}).json()
    assert client.get('/api/checklist-templates/suggest', params={'team_id': 1}).json()['template_id'] == template.json()['id']
    assert client.get('/api/checklist-templates/suggest', params={'team_id': 2}).json()['template_id'] == general['id']
    invited = client.post('/api/invites', json={'name': 'Hana Hire', 'email': 'hana@example.com', 'team_id': 1, 'manager_id': RAHUL,
                                                'template_id': template.json()['id']}).json()
    client.headers.pop('Authorization')
    client.post('/api/invites/accept', json={'token': token_of(invited['invite_url']), 'password': 'hana-password-2026'})
    hana = invited['employee_id']
    assert (hana, 'Onboarding', None) in status_log
    with sessions() as db:
        from backend.app.services.lifecycle import checkins_paused
        assert checkins_paused(db, db.get(Employee, hana))  # no daily check-ins while onboarding
    login(client, 'hana', 'hana-password-2026', 'example.com')
    mine = client.get('/api/onboarding').json()
    assert [i['title'] for i in mine['mine']] == ['Set up your laptop']
    checklist = mine['checklists'][0]
    laptop, intro, accounts = (i['id'] for i in checklist['items'])
    assert client.post(f'/api/onboarding/items/{intro}', json={'done': True}).status_code == 403  # the manager's item
    assert client.post(f'/api/onboarding/items/{laptop}', json={'done': True}).json()['done'] == 1
    assert client.post(f'/api/onboarding/{checklist["id"]}/finish').status_code == 403
    login(client, 'rahul')
    rahul_view = client.get('/api/onboarding').json()
    assert [i['title'] for i in rahul_view['mine']] == ['Intro meeting with the team']
    assert client.post(f'/api/onboarding/items/{intro}', json={'done': True}).status_code == 200
    login(client, 'nitish')
    finished = client.post(f'/api/onboarding/items/{accounts}', json={'done': True}).json()
    assert finished['completed_at'] and not finished['ended_early']
    assert (hana, 'Active', None) in status_log
    with sessions() as db:
        assert not checkins_paused(db, db.get(Employee, hana))


def test_an_onboarding_can_end_early_and_templates_archive(ctx, status_log):
    client, sessions = ctx
    login(client, 'nitish')
    template = client.post('/api/checklist-templates', json=TEMPLATE).json()
    invited = client.post('/api/invites', json={'name': 'Ivo Early', 'email': 'ivo@example.com', 'team_id': 1,
                                                'template_id': template['id']}).json()
    client.headers.pop('Authorization')
    client.post('/api/invites/accept', json={'token': token_of(invited['invite_url']), 'password': 'ivo-password-2026'})
    login(client, 'nitish')
    checklist = client.get('/api/onboarding').json()['checklists'][0]
    ended = client.post(f'/api/onboarding/{checklist["id"]}/finish').json()
    assert ended['ended_early'] and ended['completed_at']
    assert client.delete(f'/api/checklist-templates/{template["id"]}').status_code == 200
    assert client.post('/api/invites', json={'name': 'Too Late', 'email': 'late@example.com', 'team_id': 1,
                                             'template_id': template['id']}).status_code == 422


def test_status_writes_are_skipped_until_the_employee_database_exists(ctx, monkeypatch):
    monkeypatch.delitem(sys.modules, 'backend.app.services.employee_db')
    monkeypatch.setitem(sys.modules, 'backend.app.services.employee_db', None)  # import fails
    from backend.app.services.lifecycle import set_status
    assert set_status(None, 1, 'Active') is False


# ---- Slice 5: bulk import -------------------------------------------------------------------------------

def _file(text, name='people.csv'):
    return {'filename': name, 'data': base64.b64encode(text.encode()).decode()}


def test_import_previews_then_applies_and_reimports_as_updates(ctx, mail):
    client, sessions = ctx
    csv_text = ('Full name,Work email,Job title,Department,Manager email,Role\n'
                'Ola One,ola@example.com,Analyst,Engineering,rahul@teampulse.local,\n'
                'Pia Two,pia@example.com,Lead,New Team,,manager\n'
                'Quinn Three,quinn@example.com,Analyst,New Team,pia@example.com,employee\n'
                'Bad Domain,bad@gmail.com,Analyst,Engineering,,\n'
                'Ghost Manager,ghost@example.com,Analyst,Engineering,nobody@example.com,\n'
                'Rahul Sharma,rahul@teampulse.local,Engineering Manager,,,\n')
    login(client, 'rahul')
    assert client.post('/api/people-import/preview', json=_file(csv_text)).status_code == 403
    login(client, 'nitish')
    preview = client.post('/api/people-import/preview', json=_file(csv_text)).json()
    assert preview['counts'] == {'create': 3, 'update': 1, 'unchanged': 0, 'reject': 2}
    by_email = {r['email']: r for r in preview['rows']}
    assert by_email['pia@example.com']['new_team'] == 'New Team'
    assert by_email['rahul@teampulse.local']['changes'] == {'title': 'Engineering Manager'}
    assert 'allowed domains' in by_email['bad@gmail.com']['reasons'][0]
    with sessions() as db:
        assert db.scalar(select(Employee.id).where(Employee.email == 'ola@example.com')) is None  # preview saves nothing
    configure_email(client)
    applied = client.post('/api/people-import/apply', json=_file(csv_text) | {'send_invites': True}).json()
    assert applied['created'] == 3 and applied['updated'] == 1 and len(applied['rejected']) == 2
    assert applied['emails_sent'] == 3 and len(mail) == 3
    with sessions() as db:
        quinn = db.scalar(select(Employee).where(Employee.email == 'quinn@example.com'))
        pia = db.scalar(select(Employee).where(Employee.email == 'pia@example.com'))
        assert quinn.manager_id == pia.id and not quinn.active and pia.role == 'manager'
        assert db.get(Employee, RAHUL).title == 'Engineering Manager'
    again = client.post('/api/people-import/preview', json=_file(csv_text)).json()
    assert again['counts']['create'] == 0 and again['counts']['unchanged'] == 4


def test_import_reads_xlsx_and_refuses_manager_loops(ctx):
    client, _ = ctx
    login(client, 'nitish')
    rows = [['name', 'email', 'team', 'manager_email', 'role'],
            ['Al Loop', 'al@example.com', 'Engineering', 'bo@example.com', 'manager'],
            ['Bo Loop', 'bo@example.com', 'Engineering', 'al@example.com', 'manager'],
            ['Cy Fine', 'cy@example.com', 'Engineering', '', '']]
    strings = sorted({v for r in rows for v in r if v})
    index = {s: i for i, s in enumerate(strings)}
    cells = ''.join('<row r="%d">%s</row>' % (n + 1, ''.join(
        f'<c r="{chr(65 + i)}{n + 1}" t="s"><v>{index[v]}</v></c>' for i, v in enumerate(r) if v)) for n, r in enumerate(rows))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as book:
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        book.writestr('xl/sharedStrings.xml', f'<sst {ns}>' + ''.join(f'<si><t>{s}</t></si>' for s in strings) + '</sst>')
        book.writestr('xl/worksheets/sheet1.xml', f'<worksheet {ns}><sheetData>{cells}</sheetData></worksheet>')
    upload = {'filename': 'people.xlsx', 'data': base64.b64encode(buffer.getvalue()).decode()}
    preview = client.post('/api/people-import/preview', json=upload).json()
    actions = {r['email']: r['action'] for r in preview['rows']}
    assert actions == {'al@example.com': 'reject', 'bo@example.com': 'reject', 'cy@example.com': 'create'}
    assert any('loop' in reason for r in preview['rows'] for reason in r['reasons'])
    assert client.post('/api/people-import/preview', json={'filename': 'x.xlsx', 'data': base64.b64encode(b'nope').decode()}).status_code == 422
    assert 'email' in client.get('/api/people-import/template').text


# ---- Slice 7: offboarding --------------------------------------------------------------------------------

def test_offboarding_moves_work_and_reports_before_someone_leaves(ctx, status_log):
    client, sessions = ctx
    login(client, 'rahul')
    assert client.get(f'/api/employees/{PRIYA}/offboarding').status_code == 403  # managers do not offboard
    login(client, 'nitish')
    preview = client.get(f'/api/employees/{RAHUL}/offboarding').json()
    assert {r['id'] for r in preview['direct_reports']} == {PRIYA, KARAN} and preview['suggested_owner_id'] == NITISH
    open_work = [w['id'] for w in preview['open_work']]
    assert open_work
    assert client.post(f'/api/employees/{RAHUL}/offboard', json={'end_date': '2026-12-31'}).status_code == 422
    assert client.post(f'/api/employees/{NITISH}/offboard', json={'end_date': '2026-12-31'}).status_code == 409  # yourself
    done = client.post(f'/api/employees/{RAHUL}/offboard', json={'end_date': '2026-12-31', 'reason': 'Moved on',
                                                                  'work_owner_id': ANANYA, 'reports_manager_id': NITISH})
    assert done.status_code == 200, done.text
    with sessions() as db:
        rahul = db.get(Employee, RAHUL)
        assert not rahul.active
        assert {db.get(WorkItem, w).owner_id for w in open_work} == {ANANYA}
        assert db.get(WorkItem, open_work[0]).confirmed_at is None  # Ananya confirms it again
        assert db.get(Employee, PRIYA).manager_id == NITISH and db.get(Employee, KARAN).manager_id == NITISH
        assert db.scalar(select(RefreshToken.token_hash).where(RefreshToken.employee_id == RAHUL, RefreshToken.revoked_at.is_(None))) is None
        record = db.scalar(select(OffboardingRecord))
        assert record.end_date == date(2026, 12, 31) and 'direct report' in record.summary
    assert (RAHUL, 'Left', date(2026, 12, 31)) in status_log
    assert client.post('/api/auth/login', json={'email': 'rahul@teampulse.local', 'password': PASSWORD}).status_code == 401
    assert client.post(f'/api/employees/{RAHUL}/offboard', json={'end_date': '2026-12-31', 'work_owner_id': ANANYA}).status_code == 409


def test_the_last_super_admin_cannot_be_offboarded(ctx):
    client, sessions = ctx
    with sessions() as db:
        db.get(Employee, RAHUL).role = 'super_admin'
        db.commit()
    login(client, 'rahul')
    response = client.post(f'/api/employees/{NITISH}/offboard', json={'end_date': '2026-12-31', 'work_owner_id': RAHUL, 'reports_manager_id': RAHUL})
    assert response.status_code == 200, response.text  # two super-admins: fine
    with sessions() as db:
        assert perms.activated_super_admin_ids(db) == {RAHUL}
        with pytest.raises(Exception):
            perms.ensure_not_last_super_admin(db, db.get(Employee, RAHUL))


def test_onboarding_items_of_a_leaver_go_to_their_manager(ctx):
    client, sessions = ctx
    login(client, 'nitish')
    template = client.post('/api/checklist-templates', json={'name': 'Buddy', 'items': [
        {'title': 'Buddy lunch', 'owner_kind': 'person', 'owner_ref': str(ANANYA)}]}).json()
    invited = client.post('/api/invites', json={'name': 'Bea Buddy', 'email': 'bea@example.com', 'team_id': 1,
                                                'template_id': template['id']}).json()
    client.headers.pop('Authorization')
    client.post('/api/invites/accept', json={'token': token_of(invited['invite_url']), 'password': 'bea-password-2026'})
    login(client, 'nitish')
    assert client.post(f'/api/employees/{ANANYA}/offboard', json={'end_date': '2026-12-31', 'work_owner_id': ARJUN}).status_code == 200
    with sessions() as db:
        item = db.scalar(select(ChecklistItem))
        assert item.owner_id == NITISH  # Ananya's manager
        assert db.scalar(select(Checklist)).completed_at is None


def test_staffing_requests_follow_a_new_manager(ctx, monkeypatch):
    synced = []
    staffing = types.ModuleType('backend.app.services.talent.staffing')
    staffing.sync_approvers = lambda db, employee_id: synced.append(employee_id)
    talent = types.ModuleType('backend.app.services.talent')
    talent.staffing = staffing
    monkeypatch.setitem(sys.modules, 'backend.app.services.talent', talent)
    monkeypatch.setitem(sys.modules, 'backend.app.services.talent.staffing', staffing)
    client, _ = ctx
    login(client, 'nitish')
    moved = client.post(f'/api/employees/{RAHUL}/offboard', json={'end_date': '2026-12-31', 'work_owner_id': ANANYA,
                                                                   'reports_manager_id': NITISH})
    assert moved.status_code == 200, moved.text
    assert sorted(synced) == [PRIYA, KARAN]
    synced.clear()
    csv_text = 'name,email,manager_email\nArjun Mehta,arjun@teampulse.local,nitish@teampulse.local\nKaran Shah,karan@teampulse.local,ananya@teampulse.local\n'
    with ctx[1]() as db:
        db.get(Employee, ANANYA).role = 'manager'
        db.commit()
    applied = client.post('/api/people-import/apply', json=_file(csv_text)).json()
    assert applied['updated'] == 1 and synced == [KARAN]  # Arjun already reports to Nitish


def test_statuses_reach_the_real_employee_database(monkeypatch):
    """No stand-in: invites, checklists and offboarding write EmployeeRecord.status through employee_db.set_status."""
    from backend.app.services import employee_db
    monkeypatch.setattr(security, 'ALLOWED_EMAIL_DOMAINS', ('teampulse.local', 'example.com'))
    client, sessions, engine = _client()
    try:
        login(client, 'nitish')
        template = client.post('/api/checklist-templates', json={'name': 'Real', 'items': [{'title': 'Say hello', 'owner_kind': 'new_hire'}]}).json()
        invited = client.post('/api/invites', json={'name': 'Rae Real', 'email': 'rae@example.com', 'team_id': 1,
                                                    'template_id': template['id']}).json()
        rae = invited['employee_id']
        with sessions() as db:
            assert employee_db.status_of(db, rae) == 'Invited'
        client.headers.pop('Authorization')
        client.post('/api/invites/accept', json={'token': token_of(invited['invite_url']), 'password': 'rae-password-2026'})
        with sessions() as db:
            assert employee_db.status_of(db, rae) == 'Onboarding'
        login(client, 'rae', 'rae-password-2026', 'example.com')
        item = client.get('/api/onboarding').json()['mine'][0]['item_id']
        client.post(f'/api/onboarding/items/{item}', json={'done': True})
        with sessions() as db:
            assert employee_db.status_of(db, rae) == 'Active'
        login(client, 'nitish')
        assert client.post(f'/api/employees/{rae}/offboard', json={'end_date': '2027-01-15'}).status_code == 200
        with sessions() as db:
            assert employee_db.status_of(db, rae) == 'Left'
            from backend.app.models import EmployeeRecord
            assert db.get(EmployeeRecord, rae).end_date == date(2027, 1, 15)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
