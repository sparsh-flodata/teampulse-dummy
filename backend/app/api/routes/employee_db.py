"""Employee records and custom fields (docs/ACCESS_AND_ONBOARDING.md)."""
from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends
from pydantic import Field, field_validator
from sqlalchemy.orm import Session
from backend.app.core.access import require_permission
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.schemas import Input
from backend.app.services import employee_db

router = APIRouter(prefix='/api')

Value = str | float | None


class CustomValue(Input):
    field_id: int
    value: Value = None


class RecordPatch(Input):
    phone: str | None = Field(default=None, max_length=40)
    location: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    employee_code: str | None = Field(default=None, max_length=40)
    employment_type: Literal['', 'full_time', 'contract', 'intern'] | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: str = Field(default='Active', max_length=20)
    total_experience_years: float | None = Field(default=None, ge=0, le=60)
    custom: list[CustomValue] | dict[int, Value] = Field(default_factory=list, max_length=200)

    @field_validator('start_date', 'end_date', 'total_experience_years', mode='before')
    @classmethod
    def _blank(cls, value):
        return None if value == '' else value  # an emptied form input


class FieldCreate(Input):
    label: str = Field(min_length=1, max_length=80)
    kind: Literal['text', 'number', 'date', 'choice']
    options: list[str] = Field(default_factory=list, max_length=50)
    tier: Literal['profile', 'hr'] = 'hr'


class FieldPatch(Input):
    label: str | None = Field(default=None, min_length=1, max_length=80)
    options: list[str] | None = Field(default=None, max_length=50)
    archived: bool | None = None


@router.get('/people/{person_id}/record')
def record(person_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return employee_db.record_view(db, user, person_id)


@router.patch('/people/{person_id}/record')
def edit_record(person_id: int, body: RecordPatch, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    changes = {name: getattr(body, name) for name in employee_db.FIELDS if name in body.model_fields_set}
    custom = body.custom if isinstance(body.custom, dict) else {c.field_id: c.value for c in body.custom}
    employee_db.update_record(db, user, person_id, changes, custom)
    db.commit()
    return employee_db.record_view(db, user, person_id)


@router.get('/custom-fields')
def custom_fields(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    require_permission(db, user, 'settings', 'view', 'Only someone who can see the settings can list custom fields.')
    return employee_db.list_fields(db)


@router.post('/custom-fields', status_code=201)
def add_field(body: FieldCreate, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    employee_db.create_field(db, user, body.label, body.kind, body.options, body.tier)
    db.commit()
    return employee_db.list_fields(db)


@router.patch('/custom-fields/{field_id}')
def edit_field(field_id: int, body: FieldPatch, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    employee_db.update_field(db, user, field_id, body.label, body.options, body.archived)
    db.commit()
    return employee_db.list_fields(db)
