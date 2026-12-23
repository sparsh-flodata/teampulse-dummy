"""First-run setup: the first super-admin, unlocked by a one-time code printed in the server log.

While no active super-admin exists (a new install), every start prints a new code. Whoever opens the site needs it, so
a stranger who finds the address first cannot take over the install.
"""
import hashlib
import hmac
import logging
import secrets
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.core import permissions as perms
from backend.app.models import Employee, Team
from backend.app.services import workspace_settings as settings

log = logging.getLogger('teampulse.setup')


def needed(db) -> bool:
    if settings.get(db, 'setup_complete') == '1':
        return False
    return not db.scalar(select(Employee.id).where(Employee.role == perms.SUPER_ADMIN, Employee.active.is_(True)).limit(1))


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().replace(' ', '').replace('-', '').encode()).hexdigest()


def issue_code(db) -> str | None:
    """At startup: a fresh one-time code when setup is still needed (logged, stored hashed). Commits nothing."""
    if not needed(db):
        return None
    raw = secrets.token_hex(4).upper()
    code = f'{raw[:4]}-{raw[4:]}'
    settings.put(db, 'setup_code_hash', _hash(code))
    log.warning('TeamPulse is not set up yet. Open the site and enter this one-time setup code: %s', code)
    return code


def complete(db, *, code, company_name, allowed_domains, team_name, name, email, title, password) -> Employee:
    """Create the company settings, the first team and the first super-admin. Does not commit."""
    from backend.app.core.security import hash_password
    from backend.app.services.work import audit
    if not needed(db):
        raise HTTPException(409, 'This workspace is already set up. Sign in instead.')
    stored = settings.get(db, 'setup_code_hash')
    if not stored or not hmac.compare_digest(stored, _hash(code)):
        raise HTTPException(403, 'The setup code is not right. Find the latest code in the server log.')
    domains = [d.strip().lower().lstrip('@') for d in allowed_domains if d.strip()]
    email = email.strip().lower()
    if domains and email.rpartition('@')[2] not in domains:
        raise HTTPException(422, 'Your own email must use one of the allowed domains.')
    perms.ensure_default_roles(db)
    team = db.scalar(select(Team).where(Team.archived.is_(False)).order_by(Team.id))
    if not team:
        team = Team(name=team_name.strip() or 'Management')
        db.add(team)
        db.flush()
    existing = db.scalar(select(Employee).where(Employee.email == email))
    person = existing or Employee(name=name.strip(), email=email, team_id=team.id, password_hash='')
    person.name, person.title, person.role, person.active = name.strip(), title.strip() or 'Administrator', perms.SUPER_ADMIN, True
    person.password_hash = hash_password(password)
    if not existing:
        db.add(person)
    db.flush()
    settings.put(db, 'company_name', company_name.strip())
    settings.put(db, 'allowed_domains', ','.join(domains))
    settings.put(db, 'self_registration', 'off')
    settings.put(db, 'setup_complete', '1')
    settings.put(db, 'setup_code_hash', '')
    from backend.app.services.lifecycle import set_status
    set_status(db, person.id, 'Active')
    audit(db, person, f'Set up {company_name.strip()} on TeamPulse.')
    perms.forget(db)
    return person
