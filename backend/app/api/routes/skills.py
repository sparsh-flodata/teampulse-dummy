"""Skills, CV reading and skill suggestions (docs/TALENT_POOL.md)."""
from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.schemas import Input
from backend.app.services.talent import cv, documents, skills

router = APIRouter(prefix='/api')

MAX_YEARS = skills.MAX_YEARS


class SkillValues(Input):
    level: int | None = Field(default=None, ge=1, le=5)
    years: float | None = Field(default=None, ge=0, le=MAX_YEARS)


class SkillConfirm(SkillValues):
    """`seen_*`: what the manager's screen showed. When the person changed it since, the answer is 409."""
    seen_level: int | None = None
    seen_years: float | None = None


class SkillInput(SkillValues):
    name: str = Field(min_length=1, max_length=skills.NAME_LENGTH)


class SuggestionDecision(SkillValues):
    accept: bool


class CvFile(Input):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default='', max_length=200)
    data: str = Field(min_length=1, max_length=documents.MAX_BYTES * 4 // 3 + 8)


class CvSkills(Input):
    skills: list[SkillInput] = Field(default_factory=list, max_length=cv.MAX_SKILLS)
    total_experience_years: float | None = Field(default=None, ge=0, le=MAX_YEARS)


def _page(db, user, person_id) -> dict:
    """The person's skills, after saving what this request changed (or the rows reading them just added)."""
    page = skills.skills_page(db, user, person_id)
    db.commit()
    return page


@router.get('/skills')
def skill_list(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return skills.list_skills(db)


@router.get('/people/{person_id}/skills')
def person_skills(person_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    return _page(db, user, person_id)


@router.post('/people/{person_id}/skills', status_code=201)
def add_skill(person_id: int, body: SkillInput, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    skills.set_skill(db, user, person_id, body.name, body.level, body.years)
    return _page(db, user, person_id)


@router.patch('/people/{person_id}/skills/{skill_id}')
def change_skill(person_id: int, skill_id: int, body: SkillValues, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    skills.update_skill(db, user, person_id, skill_id, **body.model_dump(exclude_unset=True))
    return _page(db, user, person_id)


@router.delete('/people/{person_id}/skills/{skill_id}')
def delete_skill(person_id: int, skill_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    skills.remove_skill(db, user, person_id, skill_id)
    return _page(db, user, person_id)


@router.post('/people/{person_id}/skills/{skill_id}/confirm')
def confirm(person_id: int, skill_id: int, body: SkillConfirm, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    seen = (body.seen_level, body.seen_years) if {'seen_level', 'seen_years'} <= body.model_fields_set else None
    skills.confirm_skill(db, user, person_id, skill_id, body.level, body.years, seen)
    return _page(db, user, person_id)


@router.post('/skill-suggestions/{suggestion_id}/decide')
def decide(suggestion_id: int, body: SuggestionDecision, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    suggestion = skills.decide_suggestion(db, user, suggestion_id, body.accept, body.level, body.years)
    db.commit()
    return {'status': suggestion.status}


@router.post('/people/{person_id}/cv')
async def read_cv(person_id: int, body: CvFile, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    """What the CV says, for the person to check. Nothing is saved."""
    from backend.app.services.employee_db import can_set_experience
    cv.require_upload(db, user, person_id)
    allowed = can_set_experience(db, user, person_id)
    return await cv.read_cv(body.filename, body.content_type, body.data) | {'can_set_experience': allowed}


@router.post('/people/{person_id}/cv/apply')
def apply_cv(person_id: int, body: CvSkills, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    cv.apply_cv(db, user, person_id, [s.model_dump() for s in body.skills], body.total_experience_years)
    return _page(db, user, person_id)
