from fastapi import APIRouter
from .routes import auth, workspace, work, dependencies, people, projects, notifications, assistant, organization, profiles, coordination, integrations, attachments, checkins, roadmaps, roles, skills, employee_db, talent, matching, staffing, setup, onboarding

router = APIRouter()
for resource in (auth, workspace, work, dependencies, people, projects, notifications, assistant, organization, profiles, coordination, integrations, attachments, checkins, roadmaps, roles, skills, employee_db, talent, matching, staffing, setup, onboarding):
    router.include_router(resource.router)
