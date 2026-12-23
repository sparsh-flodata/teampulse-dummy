"""First-run setup, sign-in options, Google sign-in and workspace settings.

GET   /api/setup                      {needed, company_name}                                     (public)
POST  /api/setup                      {code, company_name, allowed_domains, team_name, name, email, title, password}
GET   /api/auth/options               {company_name, self_registration, google_client_id, setup_needed}   (public)
POST  /api/auth/google                {credential} -> tokens, or 202 {pending: true}
GET   /api/workspace-settings         settings.view
PATCH /api/workspace-settings         settings.edit
POST  /api/workspace-settings/test-email {to}
"""
from typing import Literal
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy.orm import Session
from backend.app.api.routes.auth import throttle
from backend.app.core.access import require_permission
from backend.app.core.security import current_user, email_allowed, find_employee_by_email, issue_tokens
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.schemas import Input
from backend.app.services import lifecycle, setup as setup_service, workspace_settings as settings
from backend.app.services.work import audit, serialize_person

router = APIRouter(prefix='/api')
GOOGLE_CERTS = 'https://www.googleapis.com/oauth2/v3/certs'
GOOGLE_ISSUERS = ('accounts.google.com', 'https://accounts.google.com')


class SetupInput(Input):
    code: str = Field(min_length=4, max_length=20)
    company_name: str = Field(min_length=2, max_length=120)
    allowed_domains: list[str] = Field(default_factory=list, max_length=20)
    team_name: str = Field(default='Management', max_length=120)
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    title: str = Field(default='Administrator', max_length=120)
    password: str = Field(min_length=12, max_length=256)


class SettingsPatch(Input):
    company_name: str | None = Field(default=None, max_length=120)
    allowed_domains: list[str] | None = Field(default=None, max_length=20)
    self_registration: Literal['off', 'approval'] | None = None
    google_signin: Literal['off', 'on'] | None = None
    google_client_id: str | None = Field(default=None, max_length=200)
    smtp_host: str | None = Field(default=None, max_length=200)
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_user: str | None = Field(default=None, max_length=200)
    smtp_password: str | None = Field(default=None, max_length=500)  # empty string clears it; omit to keep
    smtp_from: str | None = Field(default=None, max_length=200)
    smtp_security: Literal['starttls', 'ssl', 'none'] | None = None


class TestEmail(Input):
    to: str = Field(min_length=3, max_length=254)


class GoogleInput(Input):
    credential: str = Field(min_length=20, max_length=8000)


# ---- Setup ----------------------------------------------------------------------------------------------

@router.get('/setup')
def setup_state(db: Session = Depends(get_db)):
    return {'needed': setup_service.needed(db), 'company_name': settings.get(db, 'company_name')}


@router.post('/setup')
def run_setup(body: SetupInput, request: Request, db: Session = Depends(get_db)):
    throttle(request, limit=5)
    person = setup_service.complete(db, code=body.code, company_name=body.company_name, allowed_domains=body.allowed_domains,
                                    team_name=body.team_name, name=body.name, email=body.email, title=body.title, password=body.password)
    tokens = issue_tokens(db, person)
    db.commit()
    return tokens | {'user': serialize_person(db, person)}


@router.get('/auth/options')
def auth_options(db: Session = Depends(get_db)):
    google = settings.get(db, 'google_signin') == 'on' and settings.get(db, 'google_client_id')
    return {'company_name': settings.get(db, 'company_name'), 'self_registration': settings.get(db, 'self_registration'),
            'google_client_id': settings.get(db, 'google_client_id') if google else None,
            'setup_needed': setup_service.needed(db)}


# ---- Google sign-in -------------------------------------------------------------------------------------

def verify_google(credential: str, client_id: str) -> dict:
    """The claims of a Google ID token, checked against Google's keys. Tests replace this function."""
    try:
        key = jwt.PyJWKClient(GOOGLE_CERTS, cache_keys=True).get_signing_key_from_jwt(credential)
        return jwt.decode(credential, key.key, algorithms=['RS256'], audience=client_id, issuer=GOOGLE_ISSUERS)
    except jwt.PyJWTError:
        raise HTTPException(401, 'Google could not confirm this sign-in. Try again.')


@router.post('/auth/google')
def google_sign_in(body: GoogleInput, request: Request, db: Session = Depends(get_db)):
    throttle(request)
    client_id = settings.get(db, 'google_client_id')
    if settings.get(db, 'google_signin') != 'on' or not client_id:
        raise HTTPException(403, 'Sign in with Google is not turned on for this workspace.')
    claims = verify_google(body.credential, client_id)
    email = str(claims.get('email', '')).lower()
    if not email or not claims.get('email_verified'):
        raise HTTPException(401, 'Your Google account has no verified email address.')
    if not email_allowed(email, db):
        raise HTTPException(403, 'This Google account is not on one of the workspace email domains.')
    person = find_employee_by_email(db, email)
    if person is None:
        lifecycle.register(db, str(claims.get('name') or email.split('@')[0]), email)
        db.commit()
        return JSONResponse({'pending': True, 'message': 'Thanks. An administrator will approve your account; you can sign in then.'}, 202)
    if not person.active:
        invitation = lifecycle.find_invite_for(db, person.id)
        if not invitation:
            if lifecycle.pending_registration(db, person.id):
                raise HTTPException(403, 'Your account is waiting for approval.')
            raise HTTPException(403, 'This account is inactive. Please contact your workspace administrator.')
        lifecycle.activate(db, person, invitation)
    tokens = issue_tokens(db, person)
    db.commit()
    return tokens | {'user': serialize_person(db, person)}


# ---- Workspace settings ----------------------------------------------------------------------------------

@router.get('/workspace-settings')
def get_settings(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    require_permission(db, user, 'settings', 'view', 'You do not have permission to see workspace settings.')
    return settings.public_view(db)


@router.patch('/workspace-settings')
def edit_settings(body: SettingsPatch, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    require_permission(db, user, 'settings', 'edit', 'You do not have permission to change workspace settings.')
    fields = body.model_dump(exclude_unset=True)
    if 'allowed_domains' in fields:
        domains = [d.strip().lower().lstrip('@') for d in body.allowed_domains or [] if d.strip()]
        if domains and user.email.rpartition('@')[2] not in domains:
            raise HTTPException(422, 'Keep your own email domain in the list, or you could not sign in again.')
        fields['allowed_domains'] = ','.join(domains)
    if fields.get('google_signin') == 'on' and not (fields.get('google_client_id') or settings.get(db, 'google_client_id')):
        raise HTTPException(422, 'Enter the Google OAuth client ID first.')
    for key, value in fields.items():
        settings.put(db, key, '' if value is None else str(value))
    shown = [k.replace('_', ' ') for k in fields if k != 'smtp_password'] + (['SMTP password'] if 'smtp_password' in fields else [])
    audit(db, user, 'Changed workspace settings: ' + ', '.join(shown) + '.')
    db.commit()
    return settings.public_view(db)


@router.post('/workspace-settings/test-email')
def test_email(body: TestEmail, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    require_permission(db, user, 'settings', 'edit', 'You do not have permission to change workspace settings.')
    from backend.app.services.mailer import send_mail
    sent, error = send_mail(db, body.to, 'TeamPulse test email', 'Email from TeamPulse works.')
    if not sent:
        raise HTTPException(422, error)
    return {'sent': True}
