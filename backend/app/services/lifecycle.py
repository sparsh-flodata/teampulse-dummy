"""Joining a workspace: invites, self-registration with approval, accepting, and the status helper.

Account access follows Employee.active: a person invited or awaiting approval is inactive until they accept or are
approved. The lifecycle status itself is written only through the employee database (services/employee_db.set_status).
"""
import hashlib
import secrets
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.core import permissions as perms
from backend.app.core.security import find_employee_by_email, hash_password, require_allowed_email
from backend.app.models import Employee, Team, now
from backend.app.models.onboarding import Invitation

INVITE_DAYS = 7
PERSON_COLORS = ('#5b6f8f', '#4f7a78', '#8a6a3f', '#8f5560', '#6c5b8a', '#4f7a5c')


def set_status(db, employee_id, status, end_date=None) -> bool:
    """Write the lifecycle status through the employee database. False until that module exists (separate work)."""
    try:
        from backend.app.services.employee_db import set_status as write
    except ImportError:
        return False
    if end_date is None:
        write(db, employee_id, status)
    else:
        write(db, employee_id, status, end_date=end_date)
    return True


def manager_changed(db, employee_ids) -> int:
    """Open staffing requests follow a new manager (talent pool: staffing.sync_approvers). Call after a flush.
    Does nothing until that module exists; returns how many people were synced."""
    try:
        from backend.app.services.talent.staffing import sync_approvers
    except ImportError:
        return 0
    for employee_id in employee_ids:
        sync_approvers(db, employee_id)
    return len(employee_ids)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite_link(token: str) -> str:
    from backend.app.core.config import APP_URL
    return f'{APP_URL}/login?invite={token}'


def _unusable_password() -> str:
    return hash_password(secrets.token_urlsafe(32))


def check_new_person(db, actor, team_id, manager_id, role):
    """The rules for adding someone (invite, import, approval): team, manager, and a role within the actor's own."""
    from backend.app.core.access import validate_manager
    if not perms.beyond_own(actor, 'employees', 'create', db):
        raise HTTPException(403, 'You do not have permission to add people.')
    if not db.get(Team, team_id):
        raise HTTPException(422, 'Team not found.')
    if not perms.role_exists(db, role):
        raise HTTPException(422, 'Choose an existing role.')
    if not perms.everyone(actor, 'employees', 'create', db):
        if team_id != actor.team_id or manager_id not in (None, actor.id) or role != default_role(db):
            raise HTTPException(403, 'You can add people to your own team and reporting line, with the default role.')
        manager_id = actor.id
    if not perms.can_assign_role(actor, role, db):
        raise HTTPException(403, 'You can only give roles whose permissions you hold yourself.')
    validate_manager(db, -1, manager_id)
    return manager_id


def default_role(db) -> str:
    from backend.app.models import Role
    role = db.scalar(select(Role.key).where(Role.is_default.is_(True)))
    return role or 'employee'


def _new_token(invitation: Invitation) -> str:
    token = secrets.token_urlsafe(32)
    invitation.token_hash = _hash(token)
    invitation.expires_at = now() + timedelta(days=INVITE_DAYS)
    return token


def _send(db, person, token, inviter) -> tuple[bool, str]:
    from backend.app.services import workspace_settings
    from backend.app.services.mailer import send_mail
    company = workspace_settings.get(db, 'company_name') or 'TeamPulse'
    text = (f'Hello {person.name},\n\n{inviter.name} invited you to {company} on TeamPulse.\n'
            f'Open this link to set your password and sign in. It works for {INVITE_DAYS} days.\n\n{invite_link(token)}\n')
    return send_mail(db, person.email, f'Your invitation to {company}', text)


def invite(db, actor, *, name, email, title, team_id, manager_id, role, template_id=None, send=True) -> dict:
    """Create the person (inactive), an invite link, and their onboarding checklist. Does not commit."""
    from backend.app.models.onboarding import ChecklistTemplate
    from backend.app.services import checklists
    from backend.app.services.work import audit
    email = email.strip().lower()
    require_allowed_email(email, db)
    if find_employee_by_email(db, email):
        raise HTTPException(409, 'An account with this email already exists.')
    manager_id = check_new_person(db, actor, team_id, manager_id, role)
    template = db.get(ChecklistTemplate, template_id) if template_id else None
    if template_id and (not template or template.archived):
        raise HTTPException(422, 'Choose an existing checklist template.')
    count = db.scalar(select(Employee.id).order_by(Employee.id.desc())) or 0
    person = Employee(name=name.strip(), email=email, password_hash=_unusable_password(), role=role, title=title.strip() or 'Team member',
                      team_id=team_id, manager_id=manager_id, active=False, color=PERSON_COLORS[count % len(PERSON_COLORS)])
    db.add(person)
    db.flush()
    invitation = Invitation(employee_id=person.id, kind='invite', created_by=actor.id, template_id=template.id if template else None)
    db.add(invitation)
    token = _new_token(invitation)
    if template:
        checklists.create_checklist(db, person, template)
    set_status(db, person.id, 'Invited')
    audit(db, actor, f'Invited {person.name} ({person.email}) as {perms.role_name(db, role)}.')
    db.info.pop('organization_people', None)
    return _delivered(db, actor, person, invitation, token, send)


def _delivered(db, actor, person, invitation, token, send) -> dict:
    emailed, error = (_send(db, person, token, actor) if send else (False, ''))
    invitation.emailed_at = now() if emailed else invitation.emailed_at
    invitation.email_error = error
    db.flush()
    return {'employee_id': person.id, 'invite_url': invite_link(token), 'emailed': emailed, 'email_error': error,
            'expires_at': invitation.expires_at.isoformat() + 'Z'}


def _pending_invite(db, employee_id) -> Invitation:
    invitation = db.scalar(select(Invitation).where(Invitation.employee_id == employee_id, Invitation.kind == 'invite',
                                                    Invitation.status == 'Pending'))
    if not invitation:
        raise HTTPException(404, 'This person has no open invitation.')
    return invitation


def _check_manages(db, actor, person):
    """Admins manage every invitation; a manager, the ones for their own reports."""
    if not (perms.everyone(actor, 'employees', 'create', db)
            or (person.manager_id == actor.id and perms.beyond_own(actor, 'employees', 'create', db))):
        raise HTTPException(403, 'You can only manage invitations for your own team.')


def resend(db, actor, employee_id, send=True) -> dict:
    """A fresh link (the old one stops working), emailed again when asked."""
    from backend.app.services.work import audit
    person = db.get(Employee, employee_id)
    invitation = _pending_invite(db, employee_id)
    _check_manages(db, actor, person)
    token = _new_token(invitation)
    audit(db, actor, f'Renewed the invitation of {person.name}.')
    return _delivered(db, actor, person, invitation, token, send)


def revoke(db, actor, employee_id):
    """Withdraw an invitation. The person never had an account, so it stays inactive (kept for the record)."""
    from backend.app.services.work import audit
    person = db.get(Employee, employee_id)
    invitation = _pending_invite(db, employee_id)
    _check_manages(db, actor, person)
    invitation.status, invitation.token_hash = 'Revoked', None
    set_status(db, person.id, 'Left')
    audit(db, actor, f'Withdrew the invitation of {person.name}.')
    db.flush()


def find_invite(db, token: str) -> tuple[Invitation, Employee]:
    invitation = db.scalar(select(Invitation).where(Invitation.token_hash == _hash(token), Invitation.kind == 'invite'))
    if not invitation or invitation.status != 'Pending':
        raise HTTPException(404, 'This invitation link is not valid. Ask for a new one.')
    if invitation.expires_at and invitation.expires_at <= now():
        raise HTTPException(410, 'This invitation link has expired. Ask the person who invited you for a new one.')
    return invitation, db.get(Employee, invitation.employee_id)


def checkins_paused(db, person) -> bool:
    """No daily check-ins while someone is onboarding or on leave."""
    from backend.app.services import checklists
    checklist = checklists.open_checklist(db, person.id)
    if checklist and checklist.started_on:
        return True
    try:
        from backend.app.services.employee_db import status_of
    except ImportError:
        return False
    return status_of(db, person.id) in ('Onboarding', 'On leave')


def find_invite_for(db, employee_id) -> Invitation | None:
    """The person's open invitation (for Google sign-in, which needs no link). Expired: 410."""
    invitation = db.scalar(select(Invitation).where(Invitation.employee_id == employee_id, Invitation.kind == 'invite',
                                                    Invitation.status == 'Pending'))
    if invitation and invitation.expires_at and invitation.expires_at <= now():
        raise HTTPException(410, 'Your invitation has expired. Ask the person who invited you for a new one.')
    return invitation


def activate(db, person, invitation: Invitation | None = None):
    """The person can sign in from now on. Their onboarding checklist starts; with none, they are Active."""
    from backend.app.services import checklists
    from backend.app.services.work import audit
    person.active = True
    if invitation:
        invitation.status, invitation.token_hash = 'Accepted', None
    checklist = checklists.open_checklist(db, person.id)
    if checklist:
        checklists.start(db, checklist)
    set_status(db, person.id, 'Onboarding' if checklist else 'Active')
    audit(db, person, f'{person.name} joined the workspace.')
    db.info.pop('organization_people', None)
    db.flush()


def accept(db, token: str, password: str) -> Employee:
    invitation, person = find_invite(db, token)
    person.password_hash = hash_password(password)
    activate(db, person, invitation)
    return person


# ---- Self-registration ------------------------------------------------------------------------------

def register(db, name, email, password=None) -> Employee:
    """Someone on an allowed domain asks to join. They wait, without access, until approved."""
    from backend.app.services import workspace_settings
    if workspace_settings.get(db, 'self_registration') != 'approval':
        raise HTTPException(403, 'This workspace is invite-only. Ask your administrator for an invitation.')
    email = email.strip().lower()
    require_allowed_email(email, db)
    if find_employee_by_email(db, email):
        raise HTTPException(409, 'An account with this email already exists. Sign in instead.')
    from backend.app.core.config import REGISTRATION_TEAM
    team = (db.scalar(select(Team).where(Team.name == REGISTRATION_TEAM, Team.archived.is_(False))) if REGISTRATION_TEAM else None) \
        or db.scalar(select(Team).where(Team.archived.is_(False)).order_by(Team.parent_id.is_not(None), Team.id))
    if not team:
        raise HTTPException(503, 'This workspace is not set up yet. Ask an administrator to create a team first.')
    count = db.scalar(select(Employee.id).order_by(Employee.id.desc())) or 0
    person = Employee(name=name.strip(), email=email, password_hash=hash_password(password) if password else _unusable_password(),
                      role=default_role(db), team_id=team.id, manager_id=None, active=False,
                      color=PERSON_COLORS[count % len(PERSON_COLORS)])
    db.add(person)
    db.flush()
    db.add(Invitation(employee_id=person.id, kind='registration'))
    set_status(db, person.id, 'Awaiting approval')
    for approver in _approvers(db):
        from backend.app.services.work import notify
        notify(db, approver.id, f'registration:{person.id}:{approver.id}', f'{person.name} ({person.email}) asked to join. Approve or decline in Organization.')
    db.flush()
    return person


def _approvers(db):
    return [p for p in db.scalars(select(Employee).where(Employee.active.is_(True))) if perms.everyone(p, 'employees', 'approve', db)][:20]


def pending_registration(db, employee_id) -> Invitation | None:
    return db.scalar(select(Invitation).where(Invitation.employee_id == employee_id, Invitation.kind == 'registration',
                                              Invitation.status == 'Pending'))


def approve(db, actor, employee_id, *, role, team_id, manager_id, template_id=None) -> Employee:
    from backend.app.models.onboarding import ChecklistTemplate
    from backend.app.services import checklists
    from backend.app.services.work import audit
    if not perms.everyone(actor, 'employees', 'approve', db):
        raise HTTPException(403, 'You do not have permission to approve sign-ups.')
    request = pending_registration(db, employee_id)
    if not request:
        raise HTTPException(404, 'This sign-up is not waiting for approval.')
    person = db.get(Employee, employee_id)
    person.manager_id = check_new_person(db, actor, team_id, manager_id, role)
    person.role, person.team_id = role, team_id
    request.status, request.created_by = 'Accepted', actor.id
    if template_id:
        template = db.get(ChecklistTemplate, template_id)
        if not template or template.archived:
            raise HTTPException(422, 'Choose an existing checklist template.')
        checklists.create_checklist(db, person, template)
    audit(db, actor, f'Approved {person.name} ({person.email}) as {perms.role_name(db, role)}.')
    activate(db, person)
    return person


def decline(db, actor, employee_id):
    from backend.app.services.work import audit
    if not perms.everyone(actor, 'employees', 'approve', db):
        raise HTTPException(403, 'You do not have permission to approve sign-ups.')
    request = pending_registration(db, employee_id)
    if not request:
        raise HTTPException(404, 'This sign-up is not waiting for approval.')
    person = db.get(Employee, employee_id)
    request.status = 'Declined'
    set_status(db, person.id, 'Left')
    audit(db, actor, f'Declined the sign-up of {person.name} ({person.email}).')
    db.flush()


def pending(db, actor) -> dict:
    """Open invitations the actor may manage, and sign-ups waiting for approval (approvers only)."""
    people = {p.id: p for p in db.scalars(select(Employee))}
    invites, signups = [], []
    for inv in db.scalars(select(Invitation).where(Invitation.status == 'Pending').order_by(Invitation.id.desc())):
        person = people.get(inv.employee_id)
        if not person:
            continue
        row = {'employee_id': person.id, 'name': person.name, 'email': person.email, 'title': person.title, 'team_id': person.team_id,
               'role': person.role, 'role_name': perms.role_name(db, person.role), 'created_at': inv.created_at.isoformat() + 'Z'}
        if inv.kind == 'invite' and (perms.everyone(actor, 'employees', 'create', db) or person.manager_id == actor.id):
            invites.append(row | {'expires_at': inv.expires_at.isoformat() + 'Z' if inv.expires_at else None,
                                  'expired': bool(inv.expires_at and inv.expires_at <= now()),
                                  'emailed': inv.emailed_at is not None, 'email_error': inv.email_error,
                                  'invited_by': people[inv.created_by].name if inv.created_by in people else ''})
        elif inv.kind == 'registration' and perms.everyone(actor, 'employees', 'approve', db):
            signups.append(row)
    return {'invites': invites, 'signups': signups}
