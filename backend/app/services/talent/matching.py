"""Finding people for a new project: read its document, let the manager check the needs, match everyone, staff it.

The model's results are saved as they came. Who may see what is decided each time they are shown (match_view), so a
change of role or reporting line takes effect at once. Nothing here commits, except where ratings are refreshed
(ratings.talent_rows); routes and Chat handlers do.
"""
import asyncio
import json
import secrets
from pathlib import PurePath
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from backend.app.core import llm, permissions as perms
from backend.app.core.access import descendants
from backend.app.models import Employee, Project, ProjectMatch, ProjectMember, Skill, TalentRating, Team, now
from backend.app.schemas import ProjectCreate
from backend.app.services.talent import contract, documents
from backend.app.services.talent.needs import read_needs, tidy
from backend.app.services.work import audit, today, visible_projects

HAS_ROOM = ('Available', 'Partially available')
MAX_PICKS = 200


# ---- Access -------------------------------------------------------------------------------------------

def _require(db, user):
    if not perms.everyone(user, 'matching', 'create', db):
        raise HTTPException(403, 'You do not have permission to match people to projects.')


def _sees_all(db, user) -> bool:
    return perms.everyone(user, 'ratings', 'view', db)


def get_match(db, user, match_id) -> ProjectMatch:
    """The match, for the person who made it and for those who may see everyone's ratings."""
    _require(db, user)
    match = db.get(ProjectMatch, match_id)
    if not match or (match.created_by != user.id and not _sees_all(db, user)):
        raise HTTPException(404, 'Match not found.')
    return match


def list_matches(db, user) -> list[dict]:
    _require(db, user)
    query = select(ProjectMatch).order_by(ProjectMatch.id.desc()).limit(100)
    if not _sees_all(db, user):
        query = query.where(ProjectMatch.created_by == user.id)
    return [{'id': m.id, 'title': m.title, 'status': m.status, 'created_at': m.created_at.isoformat() + 'Z', 'project_id': m.project_id}
            for m in db.scalars(query)]


# ---- Needs --------------------------------------------------------------------------------------------

def _needs(match) -> contract.ProjectNeeds:
    return contract.ProjectNeeds(summary=match.summary, roles=json.loads(match.roles_json or '[]'))


def _store_needs(match, needs):
    match.summary = needs.summary
    match.roles_json = json.dumps([role.model_dump() for role in needs.roles])


def _listed(db, needs) -> contract.ProjectNeeds:
    """The same needs with every skill under its key. A skill that is not in the company's list is not added to it: the
    list holds what people have, and a typing mistake in one project should not reach everyone."""
    from backend.app.services.talent import skills

    def key(name):
        skill = skills.get_skill(db, name)
        return skill.key if skill else skills.skill_key(name)
    return tidy(needs.summary, [role.model_dump() for role in needs.roles], key)


async def create_match(db, user, title='', text='', filename='', content_type='', data=None) -> ProjectMatch:
    """A draft from pasted text, a file (`data` is its bytes), or only a title. Neither the text nor the file is kept.
    When the document cannot be read by the AI provider the draft has no roles, and the manager fills them in."""
    _require(db, user)
    title, text = (title or '').strip(), (text or '').strip()
    if data:
        read = await asyncio.to_thread(documents.extract_text, filename, content_type, data)
        text = f'{text}\n\n{read}'.strip()
    if not title and not text:
        raise HTTPException(422, 'Paste the project description, or send its document.')
    known = list(db.scalars(select(Skill.name).order_by(Skill.name).limit(500)))
    read_title, needs = await read_needs(text, known)
    fallback = PurePath(filename or '').stem.replace('_', ' ').strip() if data else ''
    match = ProjectMatch(created_by=user.id, title=(title or read_title or fallback or 'New project')[:120],
                         source_name=(filename or '')[:255] if data else '')
    if text and not needs.roles:  # a document that was read always gives at least one role
        match.read_problem = 'failed' if llm.configured() else 'no_ai'
    _store_needs(match, _listed(db, needs))
    db.add(match)
    db.flush()
    return match


def update_needs(db, user, match_id, title, needs: contract.ProjectNeeds) -> ProjectMatch:
    """The manager's corrected needs. Earlier results no longer apply, so they are dropped."""
    match = get_match(db, user, match_id)
    title = (title or '').strip()
    if title:
        match.title = title[:120]
    _store_needs(match, _listed(db, needs))
    match.status, match.results_json, match.model_version, match.matched_at = 'Draft', '[]', '', None
    if needs.roles:
        match.read_problem = ''
    db.flush()
    return match


# ---- Matching -----------------------------------------------------------------------------------------

def run_match(db, user, match_id) -> ProjectMatch:
    """Score every active person for every role that names a skill, and keep the results. Calls the model, so it can be slow."""
    from backend.app.services.talent import inputs, model, skills
    match = get_match(db, user, match_id)
    needs, asked = _needs(match), (match.summary, match.roles_json)
    roles = [role for role in needs.roles if role.skills]
    if not roles:
        raise HTTPException(422, 'Add at least one role with one skill before matching.')
    people = list(db.scalars(select(Employee).where(Employee.active.is_(True)).order_by(Employee.id)))
    skills.skills_of(db, [p.id for p in people])  # also turns skills that were only typed as text into rows
    request = contract.MatchRequest(request_id=f'match-{match.id}-{secrets.token_hex(4)}', as_of=today(),
                                    employees=inputs.employees_input(db, people),
                                    project=contract.ProjectNeeds(summary=needs.summary, roles=roles))
    db.commit()  # nothing is held, and nobody waits, while the model works
    try:
        response = model.match(request)
    except model.ModelUnavailable as exc:
        raise HTTPException(503, str(exc) or 'The scoring model is not available right now. Please try again later.')
    db.refresh(match, with_for_update=True)
    if (match.summary, match.roles_json) != asked:
        raise HTTPException(409, 'What the project needs was changed while people were being scored. Please find people again.')
    match.results_json = json.dumps([r.model_dump() for r in response.results])  # complete: model.match checked it
    match.model_version, match.status, match.matched_at = response.model_version, 'Matched', now()
    db.flush()
    return match


# ---- Showing results ----------------------------------------------------------------------------------

def _factors(db, needed, employee_ids) -> list[dict]:
    """What this viewer can filter by: the needed skills, then the factors in the saved ratings of these people."""
    from backend.app.services.talent.ratings import label
    names = dict(db.execute(select(Skill.key, Skill.name).where(Skill.key.in_(needed))).all())
    skills = [{'key': key, 'label': names.get(key) or label(key), 'group': 'skill'} for key in sorted(needed)]
    newest = select(func.max(TalentRating.id)).group_by(TalentRating.employee_id)
    found = {}
    for rating in db.scalars(select(TalentRating).where(TalentRating.id.in_(newest), TalentRating.employee_id.in_(employee_ids))):
        for factor in json.loads(rating.result_json or '{}').get('factors', []):
            if factor['key'] not in needed:
                found.setdefault(factor['key'], {'key': factor['key'], 'label': label(factor['key']), 'group': factor['group']})
    return skills + sorted(found.values(), key=lambda f: (f['group'], f['label']))


def _rating_scores(db, user, people, factor) -> dict[int, float]:
    """{employee id: score} for one rating factor, under the same rules as the talent pool page (too little history: no score)."""
    from backend.app.services.talent.ratings import talent_rows
    return {row['employee_id']: f['score'] for row in talent_rows(db, user, people=people) for f in (row['rating'] or {}).get('factors', [])
            if f['key'] == factor and f['enough_data']}


def _note(match, needs) -> str:
    if match.read_problem == 'failed':
        return 'The AI provider could not read this document, so nothing was filled in. Send it again, or add the roles yourself.'
    if match.read_problem == 'no_ai':
        return 'No AI provider is set up, so the document was not read. Add the roles and skills this project needs, then match.'
    if not any(role.skills for role in needs.roles):
        return 'No skills were found. Add the roles and skills this project needs, then match.'
    empty = [role.title for role in needs.roles if not role.skills]
    return f'Not matched, because no skill is listed: {", ".join(empty)}.' if empty else ''


def match_view(db, user, match_id, role_id=None, team_ids=None, available_only=False, factor=None, min_score=None) -> dict:
    """The match as this person may see it. For people whose rating they may not see, a fit is a
    number without confidence, skills or reasons; their own fit is not shown to them.

    `factor` (a needed skill, or a factor of the employee rating) keeps only people whose rating the viewer may see and
    who have a score for it, highest first; `min_score` then applies to that score, otherwise to the fit."""
    from backend.app.services.talent import availability, model, ratings, staffing
    match = get_match(db, user, match_id)
    needs = _needs(match)
    if role_id and role_id not in {role.role_id for role in needs.roles}:
        raise HTTPException(422, 'That role is not part of this match.')
    results = {r['role_id']: r['candidates'] for r in json.loads(match.results_json or '[]')}
    scored = {c['employee_id'] for candidates in results.values() for c in candidates}
    people = {p.id: p for p in db.scalars(select(Employee).where(Employee.active.is_(True))) if p.id in scored}
    seen = {pid for pid in people if ratings.can_see_rating(db, user, pid)}
    below = descendants(db, user.id)
    project = db.get(Project, match.project_id) if match.project_id else None
    needed = {s.skill for role in needs.roles for s in role.skills}
    factors = _factors(db, needed, seen)
    if factor and factor not in {f['key'] for f in factors}:
        raise HTTPException(422, 'That factor is not part of this match.')
    by_rating = _rating_scores(db, user, [people[i] for i in sorted(seen)], factor) if factor and factor not in needed else None
    rooms = availability.availabilities(db, list(people.values())) if people else {}
    approval = {pid: staffing.needs_approval(db, user, person, project) for pid, person in people.items()}  # project None: not created yet

    def candidate(c):
        """This person's row, or None when a filter leaves them out."""
        person = people.get(c['employee_id'])
        if not person or (team_ids and person.team_id not in team_ids):
            return None
        visible = person.id in seen
        value = fit = c['fit_score'] if visible or person.id != user.id else None  # your own fit is not shown to you
        if factor:
            value = None if not visible else by_rating.get(person.id) if by_rating is not None else \
                next((s['score'] for s in c['skills'] if s['skill'] == factor), None)
        if (factor and value is None) or (min_score is not None and (value is None or value < min_score)):
            return None
        if available_only and rooms[person.id]['state'] not in HAS_ROOM:
            return None
        return {'employee_id': person.id, 'name': person.name, 'title': person.title, 'team_id': person.team_id,
                'fit_score': fit, 'confidence': c['confidence'] if visible else None, 'in_line': person.id in below, 'needs_approval': approval[person.id],
                'availability': rooms[person.id], 'skills': c['skills'] if visible else None, 'reasons': c['reasons'] if visible else None,
                'factor_score': value if factor else None}

    def order(row):
        fit = row['fit_score']
        return -(row['factor_score'] or 0), fit is None, -(fit or 0), row['name']

    # Saved results say which model made them, whatever is connected now.
    placeholder = match.model_version.startswith('placeholder') if match.model_version else model.is_placeholder()
    roles = [{'role_id': role.role_id, 'title': role.title, 'people_needed': role.people_needed,
              'candidates': sorted((row for c in results.get(role.role_id, []) if (row := candidate(c))), key=order)}
             for role in needs.roles if not role_id or role.role_id == role_id]
    return {'id': match.id, 'title': match.title, 'status': match.status, 'source_name': match.source_name, 'project_id': match.project_id,
            'model_version': match.model_version, 'placeholder': placeholder, 'note': _note(match, needs),
            'needs': needs.model_dump(), 'factors': factors, 'roles': roles}


# ---- Staffing -----------------------------------------------------------------------------------------

def _new_project(db, user, match, wanted: dict) -> Project:
    """The project this match is for, under the same rules as POST /api/projects. A repeated call finds the one it made."""
    try:
        body = ProjectCreate.model_validate({'name': wanted.get('name') or match.title, 'team_id': wanted.get('team_id') or user.team_id,
                                             'description': wanted.get('description') or match.summary[:2000]})
    except ValidationError:
        raise HTTPException(422, 'Give the project a name of 2 to 120 characters, a team, and a description of at most 2000 characters.')
    made = db.get(Project, match.project_id) if match.project_id else None
    if made and not made.archived and made.name == body.name:
        return _own_project(db, user, made.id)
    if not perms.beyond_own(user, 'projects', 'create', db):
        raise HTTPException(403, 'Manager access is required.')
    if not db.get(Team, body.team_id):
        raise HTTPException(422, 'Team not found.')
    if not perms.everyone(user, 'projects', 'create', db) and body.team_id != user.team_id:
        raise HTTPException(403, 'Managers can create projects in their own team.')
    if db.scalar(select(Project.id).where(Project.name == body.name)):
        raise HTTPException(409, 'A project with this name already exists. Choose another name, or add people to that project.')
    project = Project(**body.model_dump(exclude={'member_ids'}))
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, employee_id=user.id))  # the creator is on it, so they can see it
    db.flush()
    audit(db, user, f'Created project “{project.name}”.')
    return project


def _own_project(db, user, project_id) -> Project:
    from backend.app.services.projects import can_manage_members
    project = next((p for p in visible_projects(db, user) if p.id == project_id), None)
    if not project:
        raise HTTPException(404, 'Project not found.')
    if not can_manage_members(db, user, project):
        raise HTTPException(403, 'Administrators and managers on the project add people to it.')
    return project


def _picked(match, needs, picks) -> dict[int, str]:
    """{employee id: role title} for valid picks. Someone picked for two roles is added once, with both titles."""
    if match.status == 'Draft':
        raise HTTPException(409, 'Match people to this project first.')
    if not picks or len(picks) > MAX_PICKS:
        raise HTTPException(422, f'Choose between 1 and {MAX_PICKS} people.')
    titles = {role.role_id: role.title for role in needs.roles}
    offered = {(r['role_id'], c['employee_id']) for r in json.loads(match.results_json or '[]') for c in r['candidates']}
    chosen = {}
    for pick in picks:
        role, person = pick.get('role_id'), pick.get('employee_id')
        if (role, person) not in offered or role not in titles:
            raise HTTPException(422, 'Choose people from the results of this match.')
        roles = chosen.setdefault(person, [])
        if titles[role] not in roles:
            roles.append(titles[role])
    return {person: ', '.join(roles)[:120] for person, roles in chosen.items()}


def select_people(db, user, match_id, picks, project_id=None, project=None) -> dict:
    """Put the chosen people on a project: `project_id`, or a new one from `project` ({name, description, team_id}), or
    the one this match already has. People who need their manager's approval are requested instead.
    All or nothing. A repeated call gives the same answer and asks nobody twice."""
    from backend.app.services.talent import staffing
    match = get_match(db, user, match_id)
    chosen = _picked(match, _needs(match), picks)
    if project_id and project:
        raise HTTPException(422, 'Choose an existing project or a new one, not both.')
    if not project_id and not project and not match.project_id:
        raise HTTPException(422, 'Choose a project, or name a new one.')
    people = {p.id: p for p in db.scalars(select(Employee).where(Employee.id.in_(chosen)))}
    if gone := sorted(p.name for p in people.values() if not p.active):
        raise HTTPException(422, f'{", ".join(gone)} no longer has an active account. Match again.')
    added, requested = [], []
    try:
        target = _new_project(db, user, match, project) if project else _own_project(db, user, project_id or match.project_id)
        for person_id, title in sorted(chosen.items()):  # in one order, so two managers picking the same people cannot block each other
            answer = staffing.add_or_request(db, user, people[person_id], target, match_id=match.id, role_title=title)
            (requested if answer['status'] == 'requested' else added).append(person_id)  # 'already' on it counts as added
        match.project_id, match.status = target.id, 'Staffed'
        db.flush()
    except Exception:
        db.rollback()  # a caller that goes on after the error must not commit half of it
        raise
    return {'project_id': target.id, 'added': added, 'requested': requested}
