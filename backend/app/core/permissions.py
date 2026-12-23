"""The permission engine: what a person may do, and how far it reaches.

A permission is (resource, action, reach). Each employee has one role (`Employee.role` holds the role's
key); a per-person override (allow at a reach, or deny) beats the role. Super-admins have everything.
See docs/ACCESS_AND_ONBOARDING.md.
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import object_session

SUPER_ADMIN = 'super_admin'

ACTIONS = ('view', 'create', 'edit', 'delete', 'approve')
# Ordered narrowest first. `team` is the person's team and its sub-teams.
REACHES = ('own', 'direct', 'reports', 'team', 'everyone')
REACH_LABELS = {'own': 'Own', 'direct': 'Direct reports', 'reports': 'All reports', 'team': 'Team', 'everyone': 'Everyone'}

# resource: (label, actions, organisation-wide). Organisation-wide resources only take reach `everyone`.
CATALOGUE = {
    'tasks': ('Tasks', ('view', 'create', 'edit', 'delete', 'approve'), False),
    'projects': ('Projects', ('view', 'create', 'edit', 'delete'), False),
    'dependencies': ('Dependencies', ('view', 'create', 'edit', 'delete', 'approve'), False),
    'profiles': ('Employee profile', ('view', 'edit'), False),
    'hr_fields': ('HR fields', ('view', 'edit'), False),
    'employees': ('Employee accounts', ('view', 'create', 'edit', 'delete', 'approve'), False),
    'onboarding': ('Onboarding checklists', ('view', 'create', 'edit', 'delete', 'approve'), False),
    'reports': ('Reports & dashboards', ('view',), False),
    'skills': ('Skills', ('view', 'edit', 'approve'), False),
    'ratings': ('Employee ratings', ('view',), False),  # reaching yourself needs `own` or `everyone` (talent/ratings.py)
    'matching': ('Project matching', ('create',), True),
    # Group chat recording (docs/KNOWLEDGE_BASE_PLAN.md): view = use the knowledge base, create = ask to record a space
    # one is a member of, approve = approve, reject or stop recording, and see every recorded space.
    'knowledge': ('Company knowledge (group chats)', ('view', 'create', 'approve'), True),
    'org': ('Teams & org chart', ('view', 'create', 'edit', 'delete'), True),
    'audit': ('Audit log', ('view',), True),
    'settings': ('Settings & integrations', ('view', 'edit'), True),
    'roles': ('Roles & permissions', ('view', 'create', 'edit', 'delete'), True),
}


def _all(reach, *resources, actions=None):
    return {(r, a): reach for r in resources for a in (actions or CATALOGUE[r][1])}


# The seeded roles reproduce what employee / manager / admin could do before roles became editable.
DEFAULT_ROLES = {
    SUPER_ADMIN: {'name': 'Super-admin', 'protected': True,
                  'description': 'Everything, always. Only super-admins can appoint other super-admins.',
                  'permissions': _all('everyone', *CATALOGUE)},
    'admin': {'name': 'Admin', 'description': 'Runs the whole workspace, except roles and permissions.',
              'permissions': _all('everyone', *(r for r in CATALOGUE if r != 'roles'))},
    'manager': {'name': 'Manager', 'description': 'Leads a reporting line: sees and manages the work of everyone below them.',
                'permissions': _all('reports', 'tasks', 'dependencies')
                | _all('reports', 'profiles', 'hr_fields', 'reports', 'onboarding', actions=('view',))
                | _all('reports', 'skills', actions=('view', 'approve')) | _all('reports', 'ratings')
                | _all('everyone', 'knowledge', actions=('view', 'create'))
                | {('skills', 'edit'): 'own', ('matching', 'create'): 'everyone',
                   ('profiles', 'edit'): 'own', ('onboarding', 'approve'): 'reports',
                   ('projects', 'view'): 'reports', ('projects', 'create'): 'team', ('projects', 'edit'): 'team',
                   ('employees', 'view'): 'everyone', ('employees', 'create'): 'team', ('org', 'view'): 'everyone'}},
    'employee': {'name': 'Employee', 'is_default': True, 'description': 'Plans and reports their own work.',
                 'permissions': _all('own', 'tasks', 'dependencies', actions=('view', 'create', 'edit'))
                 | _all('own', 'skills', actions=('view', 'edit'))
                 | _all('everyone', 'knowledge', actions=('view', 'create'))
                 | {('projects', 'view'): 'own', ('profiles', 'view'): 'own', ('profiles', 'edit'): 'own',
                    ('hr_fields', 'view'): 'own', ('onboarding', 'view'): 'own', ('reports', 'view'): 'own',
                    ('employees', 'view'): 'everyone', ('org', 'view'): 'everyone'}},
}


class _Everyone(frozenset):
    """Reach `everyone`: contains every employee id."""
    def __contains__(self, item):
        return True

    def __repr__(self):
        return 'EVERYONE'


EVERYONE = _Everyone()


# ---- Loading ----------------------------------------------------------------------------------------

def _db(user, db=None):
    return db if db is not None else object_session(user)


def role_permissions(db, key):
    """{(resource, action): reach} for a role key. Seeded roles fall back to their defaults until stored."""
    if db is None:
        return DEFAULT_ROLES.get(key, {}).get('permissions', {})
    cache = db.info.setdefault('access_roles', {})
    if key not in cache:
        from backend.app.models import Role, RolePermission
        role = db.scalar(select(Role).where(Role.key == key))
        if role is None:
            cache[key] = DEFAULT_ROLES.get(key, {}).get('permissions', {})
        else:
            cache[key] = {(p.resource, p.action): p.reach for p in db.scalars(select(RolePermission).where(RolePermission.role_id == role.id))}
    return cache[key]


def overrides(db, employee_id):
    """{(resource, action): reach or None (deny)} for one person."""
    if db is None or employee_id is None:
        return {}
    cache = db.info.setdefault('access_overrides', {})
    if employee_id not in cache:
        from backend.app.models import PermissionOverride
        cache[employee_id] = {(o.resource, o.action): (o.reach if o.effect == 'allow' else None)
                              for o in db.scalars(select(PermissionOverride).where(PermissionOverride.employee_id == employee_id))}
    return cache[employee_id]


def forget(db):
    """Drop cached roles and overrides after they change."""
    db.info.pop('access_roles', None)
    db.info.pop('access_overrides', None)
    db.info.pop('access_role_names', None)


# ---- Questions ----------------------------------------------------------------------------------------

def is_super_admin(user) -> bool:
    return user is not None and user.role == SUPER_ADMIN


def reach(user, resource, action, db=None):
    """The reach this person has for (resource, action), or None."""
    if user is None:
        return None
    if is_super_admin(user):
        return 'everyone'
    db = _db(user, db)
    own = overrides(db, user.id)
    if (resource, action) in own:
        return own[(resource, action)]
    return role_permissions(db, user.role).get((resource, action))


def effective(user, db=None):
    """{'resource.action': reach} of everything this person may do."""
    return {f'{r}.{a}': value for r, (_, actions, _) in CATALOGUE.items() for a in actions
            if (value := reach(user, r, a, db))}


def everyone(user, resource, action, db=None) -> bool:
    return reach(user, resource, action, db) == 'everyone'


def beyond_own(user, resource, action, db=None) -> bool:
    return reach(user, resource, action, db) not in (None, 'own')


def leads(user, db=None) -> bool:
    """Has a team view: can be someone's manager or a team lead, gets the manager's brief and team questions."""
    return beyond_own(user, 'reports', 'view', db)


def reach_ids(db, user, resource, action):
    """The employee ids this permission covers (EVERYONE for reach everyone, an empty set for none)."""
    value = reach(user, resource, action, db)
    if value is None:
        return set()
    if value == 'everyone':
        return EVERYONE
    from backend.app.core.access import descendants, people_snapshot
    if value == 'own':
        return {user.id}
    if value == 'direct':
        return {user.id} | {p.id for p in people_snapshot(db) if p.manager_id == user.id}
    if value == 'reports':
        return {user.id} | descendants(db, user.id)
    return {user.id} | {p.id for p in people_snapshot(db) if p.team_id in team_tree(db, user.team_id)}


def team_tree(db, team_id):
    from backend.app.models import Team
    teams = list(db.scalars(select(Team)))
    seen, queue = {team_id}, [team_id]
    while queue:
        current = queue.pop()
        for t in teams:
            if t.parent_id == current and t.id not in seen:
                seen.add(t.id)
                queue.append(t.id)
    return seen


def allows(db, user, resource, action, target_id=None) -> bool:
    """Whether the person may do this; with a target, whether that employee is within reach."""
    if target_id is None:
        return reach(user, resource, action, db) is not None
    return target_id in reach_ids(db, user, resource, action)


def manages(db, user, resource, action, target_id) -> bool:
    """Acting on someone else's records: within reach and not the person themselves (unless reach is everyone)."""
    ids = reach_ids(db, user, resource, action)
    return ids is EVERYONE or (target_id in ids and target_id != user.id)


def require(db, user, resource, action, target_id=None, message=None):
    if not allows(db, user, resource, action, target_id):
        label = CATALOGUE[resource][0].lower()
        raise HTTPException(403, message or f'You do not have permission to {action} {label} here.')


# ---- Seeding ------------------------------------------------------------------------------------------

def ensure_default_roles(db):
    """Store the seeded roles once, and make sure a workspace with administrators has a super-admin."""
    from backend.app.models import Role, RolePermission, Employee
    existing = {r.key for r in db.scalars(select(Role))}
    for key, spec in DEFAULT_ROLES.items():
        if key in existing:
            continue
        role = Role(key=key, name=spec['name'], description=spec['description'],
                    protected=spec.get('protected', False), is_default=spec.get('is_default', False))
        db.add(role)
        db.flush()
        if key != SUPER_ADMIN:  # super-admins always have everything; nothing to store
            db.add_all([RolePermission(role_id=role.id, resource=r, action=a, reach=v) for (r, a), v in spec['permissions'].items()])
    if not db.scalar(select(Employee.id).where(Employee.role == SUPER_ADMIN, Employee.active.is_(True)).limit(1)):
        for person in db.scalars(select(Employee).where(Employee.role == 'admin', Employee.active.is_(True))):
            person.role = SUPER_ADMIN
    db.flush()
    forget(db)


# ---- Granting and assigning ---------------------------------------------------------------------------

def covers(have, want) -> bool:
    """Whether holding reach `have` lets someone hand out reach `want`."""
    if have is None or want is None:
        return False
    return have == 'everyone' or have == want or want == 'own' or (have == 'reports' and want == 'direct')


def can_grant(user, resource, action, want, db=None) -> bool:
    return is_super_admin(user) or covers(reach(user, resource, action, db), want)


def role_exists(db, key) -> bool:
    from backend.app.models import Role
    return key in DEFAULT_ROLES or db.scalar(select(Role.id).where(Role.key == key)) is not None


def role_names(db) -> dict:
    """{key: name} of every role, seeded ones first."""
    from backend.app.models import Role
    if db is None:
        return {k: v['name'] for k, v in DEFAULT_ROLES.items()}
    if 'access_role_names' not in db.info:
        names = {k: v['name'] for k, v in DEFAULT_ROLES.items()}
        names.update({r.key: r.name for r in db.scalars(select(Role).order_by(Role.id))})
        db.info['access_role_names'] = names
    return db.info['access_role_names']


def role_name(db, key) -> str:
    return role_names(db).get(key, key.replace('_', ' ').title())


def role_leads(db, key) -> bool:
    return key == SUPER_ADMIN or role_permissions(db, key).get(('reports', 'view')) not in (None, 'own')


def can_assign_role(user, key, db=None) -> bool:
    """Only roles within your own permissions; only super-admins give out super-admin."""
    if is_super_admin(user):
        return True
    if key == SUPER_ADMIN:
        return False
    db = _db(user, db)
    return all(can_grant(user, r, a, v, db) for (r, a), v in role_permissions(db, key).items())


def activated_super_admin_ids(db):
    """Super-admins who count toward the 'always at least one' rule: active accounts that have been set up."""
    from backend.app.models import Employee
    return set(db.scalars(select(Employee.id).where(Employee.role == SUPER_ADMIN, Employee.active.is_(True))))


def ensure_not_last_super_admin(db, person):
    """Refuse a change that would leave the workspace without a super-admin."""
    if person.role == SUPER_ADMIN and not (activated_super_admin_ids(db) - {person.id}):
        raise HTTPException(409, 'There must always be at least one super-admin. Make someone else a super-admin first.')


def check_role_change(db, actor, person, new_key):
    """Every rule for giving `person` the role `new_key` (no-op when unchanged)."""
    if new_key == person.role:
        return
    if not role_exists(db, new_key):
        raise HTTPException(422, 'Choose an existing role.')
    if person.id == actor.id:
        raise HTTPException(409, 'Ask someone else to change your own role; nobody can change their own access.')
    if SUPER_ADMIN in (new_key, person.role) and not is_super_admin(actor):
        raise HTTPException(403, 'Only a super-admin can give or take away the super-admin role.')
    if not can_assign_role(actor, new_key, db):
        raise HTTPException(403, 'You can only give roles whose permissions you hold yourself.')
    ensure_not_last_super_admin(db, person)
