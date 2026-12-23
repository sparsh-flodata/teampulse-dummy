"""The talent pool: availability, skills and ratings, within what the viewer may see (services/talent/ratings.py)."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.services.talent import model, ratings

router = APIRouter(prefix='/api')


def _values(raw: list[str]) -> list[str]:
    """?x=1&x=2 and ?x=1,2 mean the same."""
    return [part.strip() for item in raw for part in item.split(',') if part.strip()]


@router.get('/talent')
def talent_pool(team_ids: list[str] = Query([]), state: list[str] = Query([]), q: str = '', refresh: bool = False,
                user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    teams, states, words = _values(team_ids), {s.lower() for s in _values(state)}, q.lower().split()
    if not all(t.isdigit() for t in teams):
        raise HTTPException(422, 'Choose teams from the list.')
    people = [p for p in ratings.visible_people(db, user) if not teams or p.team_id in {int(t) for t in teams}]
    rows = ratings.talent_rows(db, user, people, force=refresh)
    factors = ratings.factor_list(rows)
    versions = [r['rating']['model_version'] for r in rows if r['rating']]
    # Saved ratings say which model made them, whatever is connected now.
    placeholder = any(v.startswith('placeholder') for v in versions) if versions else model.is_placeholder()
    if states:
        rows = [r for r in rows if r['availability']['state'].lower() in states]
    if words:
        rows = [r for r in rows if all(w in ' '.join([r['name'], r['title'], *(s['name'] for s in r['skills'])]).lower() for w in words)]
    return {'people': rows, 'factors': factors,
            'model': {'version': max(set(versions), key=versions.count) if versions else '', 'placeholder': placeholder}}


@router.get('/people/{person_id}/talent')
def person_talent(person_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    person = db.get(Employee, person_id)
    if not person:
        raise HTTPException(404, 'Person not found.')
    rows = ratings.talent_rows(db, user, [person])
    if not rows:
        raise HTTPException(403, 'Skills and ratings are limited to yourself and your reporting team.')
    return rows[0]
