"""Talent pool and employee database (docs/TALENT_POOL.md)."""
from datetime import date, datetime
from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base
from .base import now


class Skill(Base):
    """One entry of the company's shared skill list. `key` is what the scoring model sees."""
    __tablename__ = 'skills'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    key: Mapped[str] = mapped_column(String(80), unique=True)  # lowercase, single spaces
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EmployeeSkill(Base):
    __tablename__ = 'employee_skills'
    __table_args__ = (UniqueConstraint('employee_id', 'skill_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    skill_id: Mapped[int] = mapped_column(ForeignKey('skills.id'))
    level: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1 beginner .. 5 expert; None: not stated
    years: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default='employee')  # employee, manager, cv, hr, chat, legacy
    manager_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SkillSuggestion(Base):
    """A skill noticed elsewhere (group chat). It counts only after the person accepts it in their own DM."""
    __tablename__ = 'skill_suggestions'
    __table_args__ = (UniqueConstraint('employee_id', 'skill_id'),)  # a dismissed skill is not suggested again
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    skill_id: Mapped[int] = mapped_column(ForeignKey('skills.id'))
    source: Mapped[str] = mapped_column(String(20), default='chat')
    source_ref: Mapped[str] = mapped_column(String(255), default='')
    status: Mapped[str] = mapped_column(String(20), default='Open')  # Open, Accepted, Dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class EmployeeRecord(Base):
    """Employee database fields. Profile tier: phone, location, department. HR tier: everything else."""
    __tablename__ = 'employee_records'
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), primary_key=True)
    phone: Mapped[str] = mapped_column(String(40), default='')
    location: Mapped[str] = mapped_column(String(120), default='')
    department: Mapped[str] = mapped_column(String(120), default='')
    employee_code: Mapped[str] = mapped_column(String(40), default='')
    employment_type: Mapped[str] = mapped_column(String(20), default='')  # full_time, contract, intern
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default='Active')
    total_experience_years: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CustomField(Base):
    __tablename__ = 'custom_fields'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    label: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(10))  # text, number, date, choice
    options_json: Mapped[str] = mapped_column(Text, default='[]')
    tier: Mapped[str] = mapped_column(String(10), default='hr')  # profile, hr
    archived: Mapped[bool] = mapped_column(Boolean, default=False)


class CustomFieldValue(Base):
    __tablename__ = 'custom_field_values'
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), primary_key=True)
    field_id: Mapped[int] = mapped_column(ForeignKey('custom_fields.id', ondelete='CASCADE'), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default='')


class TalentRating(Base):
    """One saved answer of the scoring model for one person. The newest row is the current rating."""
    __tablename__ = 'talent_ratings'
    __table_args__ = (Index('ix_talent_ratings_employee_created', 'employee_id', 'created_at'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'))
    input_hash: Mapped[str] = mapped_column(String(64))  # of what the model was given; unchanged input is not scored again
    contract_version: Mapped[str] = mapped_column(String(10))
    model_version: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20))  # ok, insufficient_data, error
    overall_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    overall_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    result_json: Mapped[str] = mapped_column(Text, default='{}')  # the model's full entry for this person
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ProjectMatch(Base):
    """A new project's needs, read from its document, and who fits. The document itself is not kept."""
    __tablename__ = 'project_matches'
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('employees.id'), index=True)
    title: Mapped[str] = mapped_column(String(120), default='')
    source_name: Mapped[str] = mapped_column(String(255), default='')
    read_problem: Mapped[str] = mapped_column(String(20), default='')  # failed, no_ai: why a document gave no roles
    summary: Mapped[str] = mapped_column(Text, default='')
    roles_json: Mapped[str] = mapped_column(Text, default='[]')  # contract Role objects, checked by the manager
    status: Mapped[str] = mapped_column(String(20), default='Draft')  # Draft, Matched, Staffed
    model_version: Mapped[str] = mapped_column(String(60), default='')
    results_json: Mapped[str] = mapped_column(Text, default='[]')  # the model's results, before any visibility rule
    project_id: Mapped[int | None] = mapped_column(ForeignKey('projects.id'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    matched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class StaffingRequest(Base):
    """Someone outside the requester's reporting line is wanted on a project; their own manager decides."""
    __tablename__ = 'staffing_requests'
    id: Mapped[int] = mapped_column(primary_key=True)
    requester_id: Mapped[int] = mapped_column(ForeignKey('employees.id'), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id'))
    approver_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True, index=True)  # None: any administrator
    project_id: Mapped[int] = mapped_column(ForeignKey('projects.id'))
    work_item_id: Mapped[int | None] = mapped_column(ForeignKey('work_items.id'), nullable=True)  # assigned once approved
    match_id: Mapped[int | None] = mapped_column(ForeignKey('project_matches.id'), nullable=True)
    role_title: Mapped[str] = mapped_column(String(120), default='')
    note: Mapped[str] = mapped_column(String(300), default='')
    status: Mapped[str] = mapped_column(String(20), default='Pending')  # Pending, Approved, Declined, Cancelled
    decided_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    decision_note: Mapped[str] = mapped_column(String(300), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
