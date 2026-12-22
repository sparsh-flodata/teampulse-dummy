"""Roles & permissions: the role editor and per-person overrides (docs/ACCESS_AND_ONBOARDING.md).

GET    /api/roles                          catalogue, reaches and every role with its permissions
POST   /api/roles                          {name, description, permissions}           -> role
PATCH  /api/roles/{key}                    {name?, description?, permissions?, is_default?}
DELETE /api/roles/{key}
GET    /api/employees/{id}/permissions     the person's role, overrides and effective permissions
POST   /api/employees/{id}/permissions     (replaces them) {overrides: {"resource.action": {"effect": "allow"|"deny", "reach"?}}}
"""
import re
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from backend.app.core import permissions as perms
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee, Role, RolePermission, PermissionOverride
from backend.app.schemas import Input
from backend.app.services.work import audit

router = APIRouter(prefix='/api')

Reach = Literal['own', 'direct', 'reports', 'team', 'everyone']


class RoleCreate(Input):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default='', max_length=500)
    permissions: dict[str, Reach] = Field(default_factory=dict)


class RolePatch(Input):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    permissions: dict[str, Reach] | None = None
    is_default: Literal[True] | None = None


class Override(Input):
    effect: Literal['allow', 'deny']
    reach: Reach | None = None


class OverridesPut(Input):
    overrides: dict[str, Override]


# ---- Helpers ------------------------------------------------------------------------------------------

def _require(db, user, action):
    if not perms.everyone(user, 'roles', action, db):
        raise HTTPException(403, 'You do not have permission to manage roles and permissions.')


def _split(key: str):
    resource, _, action = key.partition('.')
    spec = perms.CATALOGUE.get(resource)
    if not spec or action not in spec[1]:
        raise HTTPException(422, f'Unknown permission “{key}”.')
    return resource, action


def _validate(permissions: dict) -> dict:
    out = {}
    for key, reach in permissions.items():
        resource, action = _split(key)
        if perms.CATALOGUE[resource][2] and reach != 'everyone':
            raise HTTPException(422, f'{perms.CATALOGUE[resource][0]} is organisation-wide: its only reach is Everyone.')
        out[(resource, action)] = reach
    return out


def _check_grants(db, user, before: dict, after: dict):
    """Changing a permission needs the reach you give and the reach you take away: you hold both."""
    for key in set(before) | set(after):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        for value in (old, new):
            if value is not None and not perms.can_grant(user, key[0], key[1], value, db):
                label = f'{perms.CATALOGUE[key[0]][0]}: {key[1]} ({perms.REACH_LABELS[value]})'
                raise HTTPException(403, f'You can only change permissions you hold yourself. You do not hold {label}.')


def _role(db, key) -> Role:
    role = db.scalar(select(Role).where(Role.key == key))
    if not role:
        raise HTTPException(404, 'Role not found.')
    return role


def _stored(db, role) -> dict:
    return {(p.resource, p.action): p.reach for p in db.scalars(select(RolePermission).where(RolePermission.role_id == role.id))}


def _serialize(db, role, holders) -> dict:
    stored = perms.DEFAULT_ROLES[perms.SUPER_ADMIN]['permissions'] if role.key == perms.SUPER_ADMIN else _stored(db, role)
    return {'key': role.key, 'name': role.name, 'description': role.description, 'protected': role.protected,
            'is_default': role.is_default, 'people': holders.get(role.key, 0),
            'permissions': {f'{r}.{a}': v for (r, a), v in stored.items()}}


def _save_permissions(db, role, wanted: dict):
    current = {(p.resource, p.action): p for p in db.scalars(select(RolePermission).where(RolePermission.role_id == role.id))}
    for key, row in current.items():
        if key not in wanted:
            db.delete(row)
        elif row.reach != wanted[key]:
            row.reach = wanted[key]
    for key, reach in wanted.items():
        if key not in current:
            db.add(RolePermission(role_id=role.id, resource=key[0], action=key[1], reach=reach))


def _describe(before: dict, after: dict) -> str:
    changes = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old != new:
            label = f'{perms.CATALOGUE[key[0]][0]} {key[1]}'
            changes.append(f'{label}: {perms.REACH_LABELS.get(old, "none")} → {perms.REACH_LABELS.get(new, "none")}')
    return '; '.join(changes) or 'no permission changes'


def _new_key(db, name):
    base = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:14] or 'role'
    key, n = base, 1
    while perms.role_exists(db, key):
        n += 1
        key = f'{base}_{n}'
    return key


# ---- Roles --------------------------------------------------------------------------------------------

@router.get('/roles')
def list_roles(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'view')
    holders = dict(db.execute(select(Employee.role, func.count()).where(Employee.active.is_(True)).group_by(Employee.role)).all())
    return {
        'catalogue': [{'resource': r, 'label': label, 'actions': list(actions), 'organisation_wide': wide}
                      for r, (label, actions, wide) in perms.CATALOGUE.items()],
        'reaches': [{'key': k, 'label': perms.REACH_LABELS[k]} for k in perms.REACHES],
        'roles': [_serialize(db, r, holders) for r in db.scalars(select(Role).order_by(Role.id))],
        'mine': user.role,
        'super_admin': perms.is_super_admin(user),
    }


@router.post('/roles', status_code=201)
def create_role(body: RoleCreate, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'create')
    wanted = _validate(body.permissions)
    _check_grants(db, user, {}, wanted)
    if db.scalar(select(Role.id).where(func.lower(Role.name) == body.name.strip().lower())):
        raise HTTPException(409, 'A role with this name already exists.')
    role = Role(key=_new_key(db, body.name), name=body.name.strip(), description=body.description.strip())
    db.add(role)
    db.flush()
    _save_permissions(db, role, wanted)
    audit(db, user, f'Created role “{role.name}”: {_describe({}, wanted)}.')
    db.commit()
    perms.forget(db)
    return _serialize(db, role, {})


@router.patch('/roles/{key}')
def edit_role(key: str, body: RolePatch, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'edit')
    role = _role(db, key)
    if role.protected:
        raise HTTPException(409, 'The super-admin role always has every permission and cannot be edited.')
    if role.key == user.role:
        raise HTTPException(409, 'Ask someone else to change your own role; nobody can change their own access.')
    fields = body.model_dump(exclude_unset=True)
    notes = []
    if fields.get('name'):
        if db.scalar(select(Role.id).where(func.lower(Role.name) == body.name.strip().lower(), Role.id != role.id)):
            raise HTTPException(409, 'A role with this name already exists.')
        notes.append(f'renamed “{role.name}” → “{body.name.strip()}”')
        role.name = body.name.strip()
    if 'description' in fields:
        role.description = (body.description or '').strip()
    if body.permissions is not None:
        before, wanted = _stored(db, role), _validate(body.permissions)
        _check_grants(db, user, before, wanted)
        _save_permissions(db, role, wanted)
        notes.append(_describe(before, wanted))
    if body.is_default:
        for other in db.scalars(select(Role).where(Role.is_default.is_(True))):
            other.is_default = False
        role.is_default = True
        notes.append('now the default role for new people')
    audit(db, user, f'Updated role “{role.name}”: ' + '; '.join(notes or ['details']) + '.')
    db.commit()
    perms.forget(db)
    holders = dict(db.execute(select(Employee.role, func.count()).where(Employee.active.is_(True)).group_by(Employee.role)).all())
    return _serialize(db, role, holders)


@router.delete('/roles/{key}')
def delete_role(key: str, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'delete')
    role = _role(db, key)
    if role.protected:
        raise HTTPException(409, 'The super-admin role cannot be deleted.')
    if role.is_default:
        raise HTTPException(409, 'Choose another default role before deleting this one.')
    count = db.scalar(select(func.count()).select_from(Employee).where(Employee.role == role.key))
    if count:
        raise HTTPException(409, f'{count} {"person still has" if count == 1 else "people still have"} this role. Move them to another role first.')
    _check_grants(db, user, _stored(db, role), {})
    for row in db.scalars(select(RolePermission).where(RolePermission.role_id == role.id)):
        db.delete(row)
    db.delete(role)
    audit(db, user, f'Deleted role “{role.name}”.')
    db.commit()
    perms.forget(db)
    return {'ok': True}


# ---- Per-person overrides -----------------------------------------------------------------------------

def _overrides(db, person_id) -> dict:
    return {(o.resource, o.action): o for o in db.scalars(select(PermissionOverride).where(PermissionOverride.employee_id == person_id))}


@router.get('/employees/{person_id}/permissions')
def person_permissions(person_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'view')
    person = db.get(Employee, person_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    return {'person_id': person.id, 'role': person.role, 'role_name': perms.role_name(db, person.role),
            'super_admin': perms.is_super_admin(person),
            'overrides': {f'{r}.{a}': {'effect': o.effect, 'reach': o.reach} for (r, a), o in _overrides(db, person.id).items()},
            'effective': perms.effective(person, db)}


@router.post('/employees/{person_id}/permissions')
def set_person_permissions(person_id: int, body: OverridesPut, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user, 'edit')
    person = db.get(Employee, person_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    if person.id == user.id:
        raise HTTPException(409, 'Ask someone else to change your own permissions; nobody can change their own access.')
    if perms.is_super_admin(person):
        raise HTTPException(409, 'Super-admins always have every permission; they cannot be given exceptions.')
    current = _overrides(db, person.id)
    wanted = {}
    for key, o in body.overrides.items():
        resource, action = _split(key)
        if o.effect == 'allow':
            if o.reach is None:
                raise HTTPException(422, f'Choose how far “{key}” reaches.')
            if perms.CATALOGUE[resource][2] and o.reach != 'everyone':
                raise HTTPException(422, f'{perms.CATALOGUE[resource][0]} is organisation-wide: its only reach is Everyone.')
        wanted[(resource, action)] = (o.effect, o.reach if o.effect == 'allow' else None)
    before = {k: (o.effect, o.reach) for k, o in current.items()}
    # What changes is what you need to hold: the reach given or taken away, and for a deny the role's reach it removes.
    role_perms = perms.role_permissions(db, person.role)
    for key in set(before) | set(wanted):
        if before.get(key) == wanted.get(key):
            continue
        for state in (before.get(key), wanted.get(key)):
            reach = state[1] if state and state[0] == 'allow' else role_perms.get(key)
            if reach is not None and not perms.can_grant(user, key[0], key[1], reach, db):
                raise HTTPException(403, f'You can only change permissions you hold yourself. You do not hold {perms.CATALOGUE[key[0]][0]}: {key[1]} ({perms.REACH_LABELS[reach]}).')
    for key, row in current.items():
        if key not in wanted:
            db.delete(row)
        else:
            row.effect, row.reach = wanted[key]
    for key, (effect, reach) in wanted.items():
        if key not in current:
            db.add(PermissionOverride(employee_id=person.id, resource=key[0], action=key[1], effect=effect, reach=reach))
    described = '; '.join(f'{perms.CATALOGUE[k[0]][0]} {k[1]}: ' + ('deny' if e == 'deny' else f'allow {perms.REACH_LABELS[r]}')
                          for k, (e, r) in sorted(wanted.items())) or 'none'
    audit(db, user, f'Set permission exceptions for {person.name}: {described}.')
    db.commit()
    perms.forget(db)
    return person_permissions(person.id, user, db)
