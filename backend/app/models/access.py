"""Roles, their permissions and per-person overrides (docs/ACCESS_AND_ONBOARDING.md).

An employee's `role` column holds the role's `key`. Built-in keys are `super_admin`,
`admin`, `manager` and `employee`; roles a company creates get generated keys.
"""
from sqlalchemy import String, Text, Boolean, Integer, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base


class Role(Base):
    __tablename__ = 'roles'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    key: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default='')
    protected: Mapped[bool] = mapped_column(Boolean, default=False)  # Super-admin: cannot be edited or deleted
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)  # pre-fills invites, applies on approval


class RolePermission(Base):
    __tablename__ = 'role_permissions'
    __table_args__ = (UniqueConstraint('role_id', 'resource', 'action'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    role_id: Mapped[int] = mapped_column(ForeignKey('roles.id', ondelete='CASCADE'), index=True)
    resource: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(20))
    reach: Mapped[str] = mapped_column(String(20))


class PermissionOverride(Base):
    """One person's exception to their role: `allow` (at a reach) or `deny`. It beats the role."""
    __tablename__ = 'permission_overrides'
    __table_args__ = (UniqueConstraint('employee_id', 'resource', 'action'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    resource: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(20))
    effect: Mapped[str] = mapped_column(String(10))  # allow | deny
    reach: Mapped[str | None] = mapped_column(String(20), nullable=True)  # for allow
