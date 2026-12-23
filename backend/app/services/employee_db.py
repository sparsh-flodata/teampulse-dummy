"""The employee database: contact and HR fields, custom fields and the lifecycle status (docs/ACCESS_AND_ONBOARDING.md).

Two visibility tiers. Profile fields follow the `profiles` permission, HR fields the `hr_fields` permission, and each
custom field sits in one of them. A field outside the viewer's tiers is never returned, not even its label.
Audit lines name the fields that changed, never their values. Nothing here commits.
"""
import json
import math
from datetime import date
from fastapi import HTTPException
from sqlalchemy import func, select
from backend.app.core import permissions as perms
from backend.app.models import CustomField, CustomFieldValue, Employee, EmployeeRecord, now
from backend.app.services.work import audit

STATUSES = ('Awaiting approval', 'Invited', 'Onboarding', 'Active', 'On leave', 'Left')
# What the record form may set. The first two come from invites and approval, Left from offboarding.
EDITABLE_STATUSES = ('Onboarding', 'Active', 'On leave')
EMPLOYMENT_TYPES = ('', 'full_time', 'contract', 'intern')
KINDS = ('text', 'number', 'date', 'choice')
TIERS = {'profile': 'profiles', 'hr': 'hr_fields'}  # tier: the permission it follows
FIELDS = {  # field: (tier, label)
    'phone': ('profile', 'phone'), 'location': ('profile', 'location'), 'department': ('profile', 'department'),
    'employee_code': ('hr', 'employee ID'), 'employment_type': ('hr', 'employment type'), 'start_date': ('hr', 'start date'),
    'end_date': ('hr', 'end date'), 'status': ('hr', 'status'), 'total_experience_years': ('hr', 'total experience'),
}
TEXT_FIELDS = ('phone', 'location', 'department', 'employee_code', 'employment_type')  # '' when empty; the others are None
MAX_TEXT = 500
DATES_REVERSED = 'The end date cannot be before the start date.'


def _person(db, employee_id):
    person = db.get(Employee, employee_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    return person


def _record(db, employee_id, create=False):
    record = db.get(EmployeeRecord, employee_id)
    if record is None and create:
        record = EmployeeRecord(employee_id=employee_id)
        db.add(record)
        db.flush()
    return record


def tiers(db, viewer, employee_id, action='view') -> set[str]:
    """The tiers this person may view or edit for that employee. Editing a tier requires seeing it."""
    return {tier for tier, resource in TIERS.items()
            if all(employee_id in perms.reach_ids(db, viewer, resource, a) for a in {'view', action})}


# ---- Lifecycle status ---------------------------------------------------------------------------------

def set_status(db, employee_id, status, end_date=None):
    """The only code that writes EmployeeRecord.status. An `end_date` is stored with it; None keeps the stored one.
    The caller checks who may do it, audits and commits."""
    if status not in STATUSES:
        raise HTTPException(422, 'Unknown employee status.')
    _person(db, employee_id)
    record = _record(db, employee_id, create=True)
    if end_date is not None:
        if record.start_date and end_date < record.start_date:
            raise HTTPException(422, DATES_REVERSED)
        record.end_date = end_date
    record.status, record.updated_at = status, now()
    db.flush()
    return record


def status_of(db, employee_id) -> str:
    record = _record(db, employee_id)
    return record.status if record else 'Active'


# ---- The record ---------------------------------------------------------------------------------------

def _shown(record, field):
    if field == 'status':
        return record.status if record else 'Active'
    value = getattr(record, field, None)
    if value is None:
        return '' if field in TEXT_FIELDS else None
    return str(value) if isinstance(value, date) else value


def _custom(db, employee_id, visible) -> list[tuple[CustomField, CustomFieldValue | None]]:
    values = {v.field_id: v for v in db.scalars(select(CustomFieldValue).where(CustomFieldValue.employee_id == employee_id))}
    return [(f, values.get(f.id)) for f in db.scalars(select(CustomField).where(CustomField.archived.is_(False)).order_by(CustomField.id))
            if f.tier in visible]


def record_view(db, viewer, employee_id) -> dict:
    """{fields, custom, can_edit, editable}: only what the viewer may see. `editable` lists the tiers they may change."""
    _person(db, employee_id)
    visible = tiers(db, viewer, employee_id)
    if not visible:
        raise HTTPException(403, 'This employee record is outside your access.')
    record, editable = _record(db, employee_id), tiers(db, viewer, employee_id, 'edit')
    return {'fields': {name: _shown(record, name) for name, (tier, _) in FIELDS.items() if tier in visible},
            'custom': [{'field_id': f.id, 'label': f.label, 'kind': f.kind, 'options': json.loads(f.options_json), 'tier': f.tier,
                        'value': v.value if v else ''} for f, v in _custom(db, employee_id, visible)],
            'can_edit': bool(editable), 'editable': sorted(editable)}


def _custom_value(field, value) -> str:
    """The value as stored text, checked against the field's kind. '' clears it."""
    text = '' if value is None else str(value).strip()
    if not text:
        return ''
    if field.kind == 'number':
        try:
            number = float(text)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise HTTPException(422, f'Enter a number for “{field.label}”.')
        return f'{number:.15g}'
    if field.kind == 'date':
        try:
            return str(date.fromisoformat(text))
        except ValueError:
            raise HTTPException(422, f'Enter a date for “{field.label}” (YYYY-MM-DD).')
    if field.kind == 'choice' and text not in json.loads(field.options_json):
        raise HTTPException(422, f'Choose one of the options for “{field.label}”.')
    if len(text) > MAX_TEXT:
        raise HTTPException(422, f'Keep “{field.label}” under {MAX_TEXT} characters.')
    return text


def update_record(db, actor, employee_id, changes: dict, custom: dict | None = None) -> None:
    """Change the given fields and custom fields ({field id: value}). A field the actor may see but not edit is accepted
    only when it is unchanged, so a form may send everything it shows."""
    person = _person(db, employee_id)
    visible, editable = tiers(db, actor, employee_id), tiers(db, actor, employee_id, 'edit')
    record, changed, new = _record(db, employee_id), [], {}

    def allowed(tier):
        if tier not in editable:
            raise HTTPException(403, f'You do not have permission to change {"HR" if tier == "hr" else "profile"} fields of this person.')

    for name, value in changes.items():
        tier, label = FIELDS[name]
        value = '' if value is None and name in TEXT_FIELDS else value
        if tier in visible and (str(value) if isinstance(value, date) else value) == _shown(record, name):
            continue
        allowed(tier)
        if name == 'status' and value not in EDITABLE_STATUSES:
            raise HTTPException(422, 'Choose Onboarding, Active or On leave. The other statuses are set by invites and offboarding.')
        if name == 'employment_type' and value not in EMPLOYMENT_TYPES:
            raise HTTPException(422, 'Choose full-time, contract or intern.')
        new[name] = value
        changed.append(label)
    start, end = (new.get(name, getattr(record, name, None)) for name in ('start_date', 'end_date'))
    if ('start_date' in new or 'end_date' in new) and start and end and end < start:
        raise HTTPException(422, DATES_REVERSED)

    fields = {f.id: (f, v) for f, v in _custom(db, employee_id, visible)}
    for field_id, value in (custom or {}).items():
        if field_id not in fields:  # unknown, archived, or in a tier they may not see: the same answer for each
            raise HTTPException(404, 'Custom field not found.')
        field, stored = fields[field_id]
        old = stored.value if stored else ''
        if ('' if value is None else str(value).strip()) == old:
            continue
        allowed(field.tier)
        text = _custom_value(field, value)
        if text == old:
            continue
        if not text:
            db.delete(stored)
        elif stored:
            stored.value = text
        else:
            db.add(CustomFieldValue(employee_id=employee_id, field_id=field_id, value=text))
        changed.append(field.label)

    if not changed:
        return
    record = _record(db, employee_id, create=True)
    if 'status' in new:
        set_status(db, employee_id, new.pop('status'))
    for name, value in new.items():
        setattr(record, name, value)
    record.updated_at = now()
    audit(db, actor, f'Updated the employee record of {person.name}: {", ".join(changed)}.')
    db.flush()


def can_set_experience(db, actor, employee_id) -> bool:
    """Whether a CV may set the total experience: a value already on record is replaced only by someone who may edit HR fields."""
    record = db.get(EmployeeRecord, employee_id)
    return record is None or record.total_experience_years is None or 'hr' in tiers(db, actor, employee_id, 'edit')


def experience_from_cv(db, actor, employee_id, years) -> None:
    """Total experience read from a CV. Refused, never dropped silently, when it would replace a value it may not."""
    if not can_set_experience(db, actor, employee_id):
        raise HTTPException(403, 'Your total experience is already on record. Ask HR to change it, then save the skills again without it.')
    record = _record(db, employee_id, create=True)
    record.total_experience_years, record.updated_at = years, now()
    db.flush()


# ---- Custom fields ------------------------------------------------------------------------------------

def list_fields(db) -> list[dict]:
    return [{'id': f.id, 'label': f.label, 'kind': f.kind, 'options': json.loads(f.options_json), 'tier': f.tier, 'archived': f.archived}
            for f in db.scalars(select(CustomField).order_by(CustomField.archived, CustomField.id))]


def _require_settings(db, actor):
    if not perms.everyone(actor, 'settings', 'edit', db):
        raise HTTPException(403, 'Only someone who can edit the settings can manage custom fields.')


def _free_label(db, label, but=0):
    label = ' '.join(label.split())
    if db.scalar(select(CustomField.id).where(func.lower(CustomField.label) == label.lower(), CustomField.id != but)):
        raise HTTPException(409, 'A custom field with this name already exists.')
    return label


def _options(kind, options) -> str:
    options = list(dict.fromkeys(o for x in options or [] if (o := ' '.join(str(x).split())))) if kind == 'choice' else []
    if kind == 'choice' and not options:
        raise HTTPException(422, 'Add at least one option to choose from.')
    return json.dumps(options)


def create_field(db, actor, label, kind, options=None, tier='hr'):
    _require_settings(db, actor)
    if kind not in KINDS or tier not in TIERS:
        raise HTTPException(422, 'Unknown kind or visibility for a custom field.')
    field = CustomField(label=_free_label(db, label), kind=kind, options_json=_options(kind, options), tier=tier)
    db.add(field)
    audit(db, actor, f'Added the custom field “{field.label}”.')
    db.flush()
    return field


def update_field(db, actor, field_id, label=None, options=None, archived=None):
    """Rename, change the options, or archive. The kind and the tier stay: values were entered under them."""
    _require_settings(db, actor)
    field = db.get(CustomField, field_id)
    if not field:
        raise HTTPException(404, 'Custom field not found.')
    if label is not None:
        field.label = _free_label(db, label, but=field.id)
    if options is not None:
        field.options_json = _options(field.kind, options)
    if archived is not None:
        field.archived = archived
    audit(db, actor, f'{"Archived" if archived else "Updated"} the custom field “{field.label}”.')
    db.flush()
    return field
