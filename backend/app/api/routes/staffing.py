"""Requests to put someone from another reporting line on a project (docs/TALENT_POOL.md, decision 11)."""
from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import Employee
from backend.app.schemas import Input
from backend.app.services.talent import staffing

router = APIRouter(prefix='/api')


class StaffingDecision(Input):
    approve: bool
    note: str = Field(default='', max_length=300)


@router.get('/staffing-requests')
def staffing_inbox(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    found = staffing.inbox(db, user)
    db.commit()  # an open request may have moved to the person's new manager
    return found


@router.post('/staffing-requests/{request_id}/decide')
def decide_staffing(request_id: int, body: StaffingDecision, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    request = staffing.decide(db, user, request_id, body.approve, body.note)
    db.commit()
    return staffing.view(db, request, user)


@router.post('/staffing-requests/{request_id}/cancel')
def cancel_staffing(request_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    request = staffing.cancel(db, user, request_id)
    db.commit()
    return staffing.view(db, request, user)
