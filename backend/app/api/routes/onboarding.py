"""Invites, sign-up approval, bulk import, onboarding checklists and offboarding (docs/ACCESS_AND_ONBOARDING.md).

Invites and sign-ups
  GET    /api/invites                                 {invites, signups} the caller may manage
  POST   /api/invites                                 {name, email, title, team_id, manager_id, role, template_id, send}
  POST   /api/invites/{employee_id}/resend            {send}
  DELETE /api/invites/{employee_id}
  GET    /api/invites/accept/{token}                  (public) who and which company
  POST   /api/invites/accept                          (public) {token, password} -> tokens
  POST   /api/signups/{employee_id}/approve           {role, team_id, manager_id, template_id}
  POST   /api/signups/{employee_id}/decline
  GET    /api/checklist-templates/suggest?team_id=&role=
Bulk import
  GET    /api/people-import/template                  CSV text
  POST   /api/people-import/preview                   {filename, data (base64)}
  POST   /api/people-import/apply                     {filename, data, send_invites}
Checklists
  GET    /api/onboarding                              {mine, checklists}
  GET, POST /api/checklist-templates, PATCH, DELETE /api/checklist-templates/{id}
  POST   /api/onboarding/items/{item_id}              {done}
  POST   /api/onboarding/{checklist_id}/finish        ends it early
Offboarding
  GET    /api/employees/{id}/offboarding              what must move
  POST   /api/employees/{id}/offboard                 {end_date, reason, work_owner_id, work_owners, reports_manager_id}
"""
import base64
import binascii
from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.app.api.routes.auth import throttle
from backend.app.core import permissions as perms
from backend.app.core.security import current_user, issue_tokens
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.models.onboarding import ChecklistTemplate
from backend.app.schemas import Input
from backend.app.services import checklists, lifecycle, offboarding, people_import, workspace_settings
from backend.app.services.work import audit, serialize_person

router = APIRouter(prefix='/api')
MAX_FILE = 5 * 1024 * 1024


class InviteInput(Input):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    title: str = Field(default='Team member', max_length=120)
    team_id: int
    manager_id: int | None = None
    role: str = Field(default='', max_length=20)
    template_id: int | None = None
    send: bool = True


class Resend(Input):
    send: bool = True


class AcceptInput(Input):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class ApproveInput(Input):
    role: str = Field(default='', max_length=20)
    team_id: int
    manager_id: int | None = None
    template_id: int | None = None


class ImportFile(Input):
    filename: str = Field(min_length=1, max_length=255)
    data: str = Field(min_length=1, max_length=8_000_000)  # base64
    send_invites: bool = False


class TemplateItem(Input):
    title: str = Field(min_length=2, max_length=200)
    owner_kind: Literal['new_hire', 'manager', 'person', 'role'] = 'new_hire'
    owner_ref: str = Field(default='', max_length=40)
    due_offset_days: int = Field(default=0, ge=0, le=120)


class TemplateInput(Input):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default='', max_length=1000)
    team_ids: list[int] = Field(default_factory=list, max_length=100)
    role_keys: list[str] = Field(default_factory=list, max_length=50)
    items: list[TemplateItem] = Field(min_length=1, max_length=100)


class TickInput(Input):
    done: bool


class OffboardInput(Input):
    end_date: date
    reason: str = Field(default='', max_length=300)
    work_owner_id: int | None = None
    work_owners: dict[int, int] = Field(default_factory=dict)
    reports_manager_id: int | None = None


# ---- Invites and sign-ups -----------------------------------------------------------------------------------

@router.get('/invites')
def list_invites(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    if not perms.beyond_own(user, 'employees', 'create', db) and not perms.everyone(user, 'employees', 'approve', db):
        raise HTTPException(403, 'You do not have permission to add people.')
    return lifecycle.pending(db, user)


@router.post('/invites', status_code=201)
def create_invite(body: InviteInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    result = lifecycle.invite(db, user, name=body.name, email=body.email, title=body.title, team_id=body.team_id,
                              manager_id=body.manager_id, role=body.role or lifecycle.default_role(db),
                              template_id=body.template_id, send=body.send)
    db.commit()
    return result


@router.post('/invites/{employee_id}/resend')
def resend_invite(employee_id: int, body: Resend, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    result = lifecycle.resend(db, user, employee_id, send=body.send)
    db.commit()
    return result


@router.delete('/invites/{employee_id}')
def revoke_invite(employee_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    lifecycle.revoke(db, user, employee_id)
    db.commit()
    return {'ok': True}


@router.get('/invites/accept/{token}')
def invite_details(token: str, request: Request, db: Session = Depends(get_db)):
    throttle(request, limit=20)
    _, person = lifecycle.find_invite(db, token)
    return {'name': person.name, 'email': person.email, 'company_name': workspace_settings.get(db, 'company_name'),
            'google_client_id': workspace_settings.get(db, 'google_client_id') if workspace_settings.get(db, 'google_signin') == 'on' else None}


@router.post('/invites/accept')
def accept_invite(body: AcceptInput, request: Request, db: Session = Depends(get_db)):
    throttle(request)
    person = lifecycle.accept(db, body.token, body.password)
    tokens = issue_tokens(db, person)
    db.commit()
    return tokens | {'user': serialize_person(db, person)}


@router.post('/signups/{employee_id}/approve')
def approve_signup(employee_id: int, body: ApproveInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    person = lifecycle.approve(db, user, employee_id, role=body.role or lifecycle.default_role(db), team_id=body.team_id,
                               manager_id=body.manager_id, template_id=body.template_id)
    db.commit()
    return serialize_person(db, person)


@router.post('/signups/{employee_id}/decline')
def decline_signup(employee_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    lifecycle.decline(db, user, employee_id)
    db.commit()
    return {'ok': True}


# ---- Bulk import ------------------------------------------------------------------------------------------------

def _rows(body: ImportFile):
    try:
        data = base64.b64decode(body.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, 'The file could not be read. Try again.')
    if len(data) > MAX_FILE:
        raise HTTPException(413, 'The file is larger than 5 MB.')
    return people_import.read_rows(body.filename, data)


@router.get('/people-import/template')
def import_template(user: Employee = Depends(current_user)):
    return PlainTextResponse(people_import.TEMPLATE, media_type='text/csv',
                             headers={'Content-Disposition': 'attachment; filename="teampulse-people.csv"'})


@router.post('/people-import/preview')
def import_preview(body: ImportFile, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    entries = people_import.plan(db, user, _rows(body))
    return {'rows': entries, 'counts': {a: sum(e['action'] == a for e in entries) for a in ('create', 'update', 'unchanged', 'reject')}}


@router.post('/people-import/apply')
def import_apply(body: ImportFile, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    result = people_import.apply(db, user, _rows(body), body.send_invites)
    db.commit()
    return result


# ---- Checklists ---------------------------------------------------------------------------------------------------

def _templates(db):
    return [checklists.serialize_template(db, t) for t in db.scalars(select(ChecklistTemplate).order_by(ChecklistTemplate.archived, ChecklistTemplate.name))]


@router.get('/onboarding')
def onboarding_overview(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return checklists.overview(db, user) | {
        'can_manage_templates': perms.everyone(user, 'onboarding', 'create', db),
        'templates': _templates(db) if perms.beyond_own(user, 'employees', 'create', db) or perms.allows(db, user, 'onboarding', 'create') else []}


@router.get('/checklist-templates')
def list_templates(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    if not (perms.allows(db, user, 'onboarding', 'create') or perms.beyond_own(user, 'employees', 'create', db)):
        raise HTTPException(403, 'You do not have permission to see checklist templates.')
    return _templates(db)


@router.get('/checklist-templates/suggest')
def suggest(team_id: int, role: str = '', user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    template = checklists.suggest_template(db, team_id, role or lifecycle.default_role(db))
    return {'template_id': template.id if template else None}


def _require_templates(db, user, action):
    if not perms.everyone(user, 'onboarding', action, db):
        raise HTTPException(403, 'You do not have permission to manage checklist templates.')


@router.post('/checklist-templates', status_code=201)
def create_template(body: TemplateInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require_templates(db, user, 'create')
    template = checklists.save_template(db, None, body.name.strip(), body.description.strip(), body.team_ids, body.role_keys,
                                        [i.model_dump() for i in body.items])
    audit(db, user, f'Created checklist template “{template.name}”.')
    db.commit()
    return checklists.serialize_template(db, template)


@router.patch('/checklist-templates/{template_id}')
def edit_template(template_id: int, body: TemplateInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require_templates(db, user, 'edit')
    template = db.get(ChecklistTemplate, template_id)
    if not template:
        raise HTTPException(404, 'Checklist template not found.')
    checklists.save_template(db, template, body.name.strip(), body.description.strip(), body.team_ids, body.role_keys,
                             [i.model_dump() for i in body.items])
    audit(db, user, f'Updated checklist template “{template.name}” (onboardings already started keep their items).')
    db.commit()
    return checklists.serialize_template(db, template)


@router.delete('/checklist-templates/{template_id}')
def archive_template(template_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require_templates(db, user, 'delete')
    template = db.get(ChecklistTemplate, template_id)
    if not template:
        raise HTTPException(404, 'Checklist template not found.')
    template.archived = True
    audit(db, user, f'Archived checklist template “{template.name}”.')
    db.commit()
    return {'ok': True}


@router.post('/onboarding/items/{item_id}')
def tick_item(item_id: int, body: TickInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    checklist = checklists.tick(db, user, item_id, body.done)
    db.commit()
    return checklists.serialize(db, user, checklist)


@router.post('/onboarding/{checklist_id}/finish')
def finish_checklist(checklist_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    from backend.app.models.onboarding import Checklist
    checklist = db.get(Checklist, checklist_id)
    if not checklist:
        raise HTTPException(404, 'Checklist not found.')
    checklists.finish(db, user, checklist, early=True)
    db.commit()
    return checklists.serialize(db, user, checklist)


# ---- Offboarding ----------------------------------------------------------------------------------------------------

@router.get('/employees/{employee_id}/offboarding')
def offboarding_preview(employee_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return offboarding.preview(db, user, employee_id)


@router.post('/employees/{employee_id}/offboard')
def offboard(employee_id: int, body: OffboardInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    result = offboarding.offboard(db, user, employee_id, end_date=body.end_date, reason=body.reason, work_owner_id=body.work_owner_id,
                                  work_owners=body.work_owners, reports_manager_id=body.reports_manager_id)
    db.commit()
    return result
