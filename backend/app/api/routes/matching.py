"""Finding people for a new project (docs/TALENT_POOL.md). Plain `def` routes: FastAPI runs them in worker threads, so
reading a file or waiting for the scoring model never holds up the rest of the app."""
import asyncio
from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy.orm import Session
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.schemas import Input
from backend.app.services.talent import documents, matching
from backend.app.services.talent.contract import ProjectNeeds

router = APIRouter(prefix='/api')


class MatchInput(Input):
    title: str = Field(default='', max_length=120)
    text: str = Field(default='', max_length=documents.MAX_CHARS)
    filename: str = Field(default='', max_length=255)
    content_type: str = Field(default='', max_length=200)
    data: str | None = None  # base64


class NeedsInput(Input):
    title: str = Field(default='', max_length=120)
    needs: ProjectNeeds


class Pick(Input):
    role_id: str = Field(min_length=1, max_length=20)
    employee_id: int


class NewProject(Input):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default='', max_length=2000)
    team_id: int


class SelectInput(Input):
    picks: list[Pick] = Field(min_length=1, max_length=matching.MAX_PICKS)
    project_id: int | None = None
    project: NewProject | None = None


@router.post('/matches', status_code=201)
def create_match(body: MatchInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    data = documents.decode(body.data) if body.data else None
    # Its own event loop, in this worker thread.
    match = asyncio.run(matching.create_match(db, user, body.title, body.text, body.filename, body.content_type, data))
    db.commit()
    return matching.match_view(db, user, match.id)


@router.get('/matches')
def list_matches(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return matching.list_matches(db, user)


@router.get('/matches/{match_id}')
def get_match(match_id: int, role_id: str | None = None, team_ids: list[str] = Query(default=[]), available_only: bool = False,
              factor: str | None = None, min_score: float | None = Query(default=None, ge=0, le=100),
              user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    teams = {int(t) for value in team_ids for t in value.split(',') if t.strip().isdecimal()}  # ?team_ids=1,2 or repeated
    return matching.match_view(db, user, match_id, role_id or None, teams, available_only, factor or None, min_score)


@router.patch('/matches/{match_id}')
def update_needs(match_id: int, body: NeedsInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    matching.update_needs(db, user, match_id, body.title, body.needs)
    db.commit()
    return matching.match_view(db, user, match_id)


@router.post('/matches/{match_id}/run')
def run_match(match_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    matching.run_match(db, user, match_id)
    db.commit()
    return matching.match_view(db, user, match_id)


@router.post('/matches/{match_id}/select')
def select_people(match_id: int, body: SelectInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    result = matching.select_people(db, user, match_id, [pick.model_dump() for pick in body.picks], body.project_id,
                                    body.project.model_dump() if body.project else None)
    db.commit()
    return result
