"""The scoring model's JSON format, version 1.0. The document for the ML team is docs/TALENT_MODEL_CONTRACT.md;
change both together.

Requests are built only through these classes. Responses are validated by them before anything is saved: unknown
extra fields are ignored (a later 1.x may add some), and a score outside its range fails the whole response.
"""
from datetime import date
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = '1.0'

Score = Annotated[float, Field(ge=0, le=100)] | None
Confidence = Annotated[float, Field(ge=0, le=1)] | None
Level = Annotated[int, Field(ge=1, le=5)] | None
Status = Literal['ok', 'insufficient_data', 'error']


class _Request(BaseModel):
    model_config = ConfigDict(extra='forbid')


class _Response(BaseModel):
    model_config = ConfigDict(extra='ignore', protected_namespaces=())


# ---- What the model receives --------------------------------------------------------------------------

class SkillIn(_Request):
    skill: str
    level: Level = None
    years: float | None = None
    last_used: date | None = None
    manager_confirmed: bool = False


class TaskIn(_Request):
    task_id: int
    project_id: int
    skills: list[str] = []
    priority: str
    estimated_hours: float
    first_due_date: date
    final_due_date: date
    completed_on: date
    days_blocked_by_others: float | None = None


class EmployeeIn(_Request):
    """Never a name, email, age or gender."""
    employee_id: int
    title: str
    department: str
    total_experience_years: float | None = None
    skills: list[SkillIn] = []
    completed_tasks: list[TaskIn] = []


class SkillNeed(_Request):
    skill: str = Field(min_length=1, max_length=80)
    min_level: int = Field(default=3, ge=1, le=5)
    importance: Literal['required', 'preferred'] = 'required'


class RoleNeed(_Request):
    role_id: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=120)
    people_needed: int = Field(default=1, ge=1, le=50)
    skills: list[SkillNeed] = Field(default_factory=list, max_length=30)


class ProjectNeeds(_Request):
    summary: str = ''
    roles: list[RoleNeed] = Field(default_factory=list, max_length=20)


class RateRequest(_Request):
    contract_version: str = CONTRACT_VERSION
    request_id: str
    as_of: date
    employees: list[EmployeeIn]


class MatchRequest(RateRequest):
    project: ProjectNeeds


# ---- What the model returns -----------------------------------------------------------------------------

class Overall(_Response):
    score: Score = None
    confidence: Confidence = None


class Factor(_Response):
    key: str = Field(min_length=1, max_length=60)
    group: Literal['capability', 'delivery']
    score: Score = None
    confidence: Confidence = None
    reasons: list[str] = []


class SkillScore(_Response):
    skill: str
    score: Score = None
    confidence: Confidence = None


class RatingResult(_Response):
    employee_id: int
    status: Status
    overall: Overall = Overall()
    factors: list[Factor] = []
    skills: list[SkillScore] = []


class SkillMatch(_Response):
    skill: str
    match: Literal['meets', 'below', 'missing']
    score: Score = None


class Candidate(_Response):
    employee_id: int
    status: Status
    fit_score: Score = None
    confidence: Confidence = None
    skills: list[SkillMatch] = []
    reasons: list[str] = []


class RoleResult(_Response):
    role_id: str
    candidates: list[Candidate]


class ModelError(_Response):
    code: str
    message: str = ''


class _Envelope(_Response):
    contract_version: str
    request_id: str
    model_version: str = Field(min_length=1, max_length=60)
    error: ModelError | None = None


class RateResponse(_Envelope):
    results: list[RatingResult] = []


class MatchResponse(_Envelope):
    results: list[RoleResult] = []
