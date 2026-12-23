"""Bulk import of people from CSV or XLSX: preview first, then apply.

Rows are matched on email, so importing the same file again updates instead of duplicating. New people are invited
(inactive until they accept); the importer chooses whether the invitation emails go now or later.
XLSX is read with the standard library (the first sheet; text and numbers only).
"""
import csv
import io
import re
import zipfile
from xml.etree import ElementTree
from fastapi import HTTPException
from sqlalchemy import func, select
from backend.app.core import permissions as perms
from backend.app.models import Employee, Team
from backend.app.models.onboarding import ChecklistTemplate

COLUMNS = ('name', 'email', 'title', 'team', 'manager_email', 'role', 'checklist')
ALIASES = {'full name': 'name', 'work email': 'email', 'email address': 'email', 'job title': 'title', 'department': 'team',
           'manager': 'manager_email', 'manager email': 'manager_email', 'onboarding checklist': 'checklist', 'checklist template': 'checklist'}
MAX_ROWS = 2000
TEMPLATE = 'name,email,title,team,manager_email,role,checklist\nAsha Rao,asha.rao@example.com,Data Analyst,Analytics,lead@example.com,employee,\n'
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


# ---- Reading files ----------------------------------------------------------------------------------

def _xlsx_rows(data: bytes) -> list[list[str]]:
    ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
        shared = []
        if 'xl/sharedStrings.xml' in book.namelist():
            for si in ElementTree.fromstring(book.read('xl/sharedStrings.xml')).findall('m:si', ns):
                shared.append(''.join(t.text or '' for t in si.iter('{%s}t' % ns['m'])))
        sheets = sorted(n for n in book.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n))
        sheet = ElementTree.fromstring(book.read('xl/worksheets/sheet1.xml' if 'xl/worksheets/sheet1.xml' in sheets else sheets[0]))
    except (zipfile.BadZipFile, KeyError, IndexError, ElementTree.ParseError):
        raise HTTPException(422, 'This file is not a readable XLSX workbook. Save it as .xlsx or .csv and try again.')
    rows = []
    for row in sheet.iter('{%s}row' % ns['m']):
        values = {}
        for cell in row.findall('m:c', ns):
            letters = re.match(r'[A-Z]+', cell.get('r', 'A'))[0]
            index = 0
            for ch in letters:
                index = index * 26 + ord(ch) - 64
            kind, v = cell.get('t'), cell.find('m:v', ns)
            if kind == 's' and v is not None:
                text = shared[int(v.text)]
            elif kind == 'inlineStr':
                text = ''.join(t.text or '' for t in cell.iter('{%s}t' % ns['m']))
            else:
                text = v.text if v is not None and v.text else ''
                if re.fullmatch(r'-?\d+\.0', text):
                    text = text[:-2]
            values[index - 1] = text
        rows.append([values.get(i, '') for i in range(max(values) + 1)] if values else [])
    return rows


def read_rows(filename: str, data: bytes) -> list[dict]:
    """[{column: value, '_row': line number}] from a CSV or XLSX file with a header row."""
    if filename.lower().endswith('.xlsx'):
        table = _xlsx_rows(data)
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = data.decode('latin-1')
        table = list(csv.reader(io.StringIO(text)))
    table = [r for r in table if any(c.strip() for c in r)]
    if not table:
        raise HTTPException(422, 'The file is empty.')
    header = [ALIASES.get(h.strip().lower(), h.strip().lower().replace(' ', '_')) for h in table[0]]
    if 'email' not in header:
        raise HTTPException(422, 'The file needs a header row with at least an "email" column. Download the template to see the columns.')
    if len(table) - 1 > MAX_ROWS:
        raise HTTPException(422, f'Import at most {MAX_ROWS} people at a time.')
    rows = []
    for line, values in enumerate(table[1:], start=2):
        row = {col: (values[i].strip() if i < len(values) else '') for i, col in enumerate(header) if col in COLUMNS}
        row['_row'] = line
        rows.append(row)
    return rows


# ---- Checking -----------------------------------------------------------------------------------------

def _require(db, actor):
    if not (perms.everyone(actor, 'employees', 'create', db) and perms.everyone(actor, 'employees', 'edit', db)):
        raise HTTPException(403, 'Bulk import needs permission to add and edit people across the company.')


def _role_key(db, value, fallback):
    if not value:
        return fallback
    names = perms.role_names(db)
    lowered = value.strip().lower()
    return next((k for k, n in names.items() if k == lowered or n.lower() == lowered), None)


def plan(db, actor, rows: list[dict]) -> list[dict]:
    """One entry per row: action create / update / unchanged / reject, with reasons and the changes it makes."""
    from backend.app.core.security import email_allowed
    from backend.app.services.lifecycle import default_role
    _require(db, actor)
    teams = {t.name.lower(): t for t in db.scalars(select(Team).where(Team.archived.is_(False)))}
    templates = {t.name.lower(): t for t in db.scalars(select(ChecklistTemplate).where(ChecklistTemplate.archived.is_(False)))}
    people = {p.email.lower(): p for p in db.scalars(select(Employee))}
    in_file = {}
    for row in rows:
        email = row.get('email', '').lower()
        if email:
            in_file.setdefault(email, row)
    can_create_teams = perms.everyone(actor, 'org', 'create', db)
    fallback_role = default_role(db)
    out = []
    for row in rows:
        email, reasons, changes = row.get('email', '').lower(), [], {}
        existing = people.get(email)
        name, title = row.get('name', ''), row.get('title', '')
        if not EMAIL.match(email):
            reasons.append('The email address is not valid.')
        elif not email_allowed(email, db):
            reasons.append('The email domain is not one of the allowed domains.')
        elif in_file.get(email) is not row:
            reasons.append('This email appears more than once in the file.')
        if not existing and len(name) < 2:
            reasons.append('A new person needs a name.')
        team_name = row.get('team', '')
        team = teams.get(team_name.lower()) if team_name else None
        new_team = bool(team_name and not team)
        if new_team and not can_create_teams:
            reasons.append(f'Team “{team_name}” does not exist.')
        if not existing and not team_name:
            reasons.append('A new person needs a team.')
        role = _role_key(db, row.get('role', ''), existing.role if existing else fallback_role)
        if role is None:
            reasons.append(f'Role “{row.get("role")}” does not exist.')
        elif role != (existing.role if existing else None):
            if existing:
                try:
                    perms.check_role_change(db, actor, existing, role)
                except HTTPException as exc:
                    reasons.append(exc.detail)
            elif not perms.can_assign_role(actor, role, db):
                reasons.append('You can only give roles whose permissions you hold yourself.')
        manager_email = row.get('manager_email', '').lower()
        if manager_email:
            manager, from_file = people.get(manager_email), in_file.get(manager_email)
            if manager_email == email:
                reasons.append('A person cannot be their own manager.')
            elif manager and not manager.active and not from_file:
                reasons.append(f'Manager {manager_email} is not active.')
            elif not manager and not from_file:
                reasons.append(f'Manager {manager_email} is not in TeamPulse or in this file.')
            else:
                manager_role = _role_key(db, from_file.get('role', ''), manager.role if manager else fallback_role) if from_file else manager.role
                if manager_role and not perms.role_leads(db, manager_role):
                    reasons.append(f'Manager {manager_email} has a role that cannot lead a team.')
        template_name = row.get('checklist', '')
        if template_name and template_name.lower() not in templates:
            reasons.append(f'Checklist template “{template_name}” does not exist.')
        if existing:
            for key, new, old in (('name', name, existing.name), ('title', title, existing.title), ('role', role, existing.role)):
                if new and new != old:
                    changes[key] = new
            if team and team.id != existing.team_id or new_team:
                changes['team'] = team_name
            current_manager = db.get(Employee, existing.manager_id).email if existing.manager_id else ''
            if manager_email and manager_email != current_manager:
                changes['manager_email'] = manager_email
            if existing.id == actor.id and changes:
                reasons.append('You cannot change your own record by import.')
        action = 'reject' if reasons else 'update' if existing and changes else 'unchanged' if existing else 'create'
        out.append({'row': row['_row'], 'email': email, 'name': name or (existing.name if existing else ''), 'action': action,
                    'reasons': reasons, 'changes': changes, 'new_team': team_name if new_team else '',
                    'role': role, 'team': team_name, 'manager_email': manager_email, 'title': title,
                    'checklist': template_name if not reasons else ''})
    _reject_cycles(db, out, people)
    return out


def _reject_cycles(db, out, people):
    """A file whose managers would form a loop is refused for the rows in the loop."""
    manager_of = {p.email.lower(): (db.get(Employee, p.manager_id).email.lower() if p.manager_id and db.get(Employee, p.manager_id) else '')
                  for p in people.values()}
    for entry in out:
        if entry['action'] in ('create', 'update') and entry['manager_email']:
            manager_of[entry['email']] = entry['manager_email']
    for entry in out:
        seen, current = {entry['email']}, manager_of.get(entry['email'], '')
        while current:
            if current in seen:
                entry['action'] = 'reject'
                entry['reasons'].append('These managers would form a loop.')
                break
            seen.add(current)
            current = manager_of.get(current, '')


def apply(db, actor, rows: list[dict], send_invites: bool) -> dict:
    """Create the new teams and people, then set managers and updates. Rejected rows are skipped. Does not commit."""
    from backend.app.services import lifecycle
    from backend.app.services.work import audit
    entries = plan(db, actor, rows)
    teams = {t.name.lower(): t for t in db.scalars(select(Team).where(Team.archived.is_(False)))}
    for entry in entries:
        if entry['action'] in ('create', 'update') and entry['new_team'] and entry['new_team'].lower() not in teams:
            team = Team(name=entry['new_team'])
            db.add(team)
            db.flush()
            teams[team.name.lower()] = team
            audit(db, actor, f'Created team “{team.name}” by import.')
    templates = {t.name.lower(): t for t in db.scalars(select(ChecklistTemplate).where(ChecklistTemplate.archived.is_(False)))}
    invites, created, updated, new_managers = [], 0, 0, []
    for entry in entries:
        if entry['action'] != 'create':
            continue
        template = templates.get(entry['checklist'].lower()) if entry['checklist'] else None
        result = lifecycle.invite(db, actor, name=entry['name'], email=entry['email'], title=entry['title'] or 'Team member',
                                  team_id=teams[entry['team'].lower()].id, manager_id=None, role=entry['role'],
                                  template_id=template.id if template else None, send=send_invites)
        invites.append({'name': entry['name'], 'email': entry['email']} | {k: result[k] for k in ('emailed', 'email_error')})
        created += 1
    people = {p.email.lower(): p for p in db.scalars(select(Employee))}
    for entry in entries:
        if entry['action'] not in ('create', 'update'):
            continue
        person = people[entry['email']]
        changes = entry['changes']
        if entry['action'] == 'update':
            person.name = changes.get('name', person.name)
            person.title = changes.get('title', person.title)
            if 'role' in changes:
                person.role = changes['role']
            if 'team' in changes:
                person.team_id = teams[changes['team'].lower()].id
            updated += 1
        if entry['manager_email'] and (entry['action'] == 'create' or 'manager_email' in changes):
            person.manager_id = people[entry['manager_email']].id
            if entry['action'] == 'update':
                new_managers.append(person.id)
    db.flush()
    lifecycle.manager_changed(db, new_managers)
    rejected = [e for e in entries if e['action'] == 'reject']
    audit(db, actor, f'Imported people: {created} added, {updated} updated, {len(rejected)} rows skipped.')
    db.info.pop('organization_people', None)
    perms.forget(db)
    return {'created': created, 'updated': updated, 'unchanged': sum(e['action'] == 'unchanged' for e in entries),
            'rejected': [{'row': e['row'], 'email': e['email'], 'reasons': e['reasons']} for e in rejected],
            'invites': invites, 'emails_sent': sum(1 for i in invites if i['emailed'])}


def count_people(db) -> int:
    return db.scalar(select(func.count()).select_from(Employee))
