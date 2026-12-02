"""Blind fold-line trial workflow: roster, hidden predictions, inspections and activation."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain import trials
from domain.contracts import InspectionBatch, Material, TrialOpen

router = APIRouter(prefix="/fold-line-trials", tags=["Fold line trials"])


@router.get("")
def index(material: Material | None = None, _user=Depends(allow())):
    with transaction() as conn:
        return {"items": trials.list_trials(conn, material)}


@router.post("", status_code=201)
def open_trial(form: TrialOpen, user=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return trials.open_trial(conn, form, user["id"])


@router.get("/active-lines")
def active_lines(_user=Depends(allow())):
    with transaction() as conn:
        return {"items": trials.active_lines(conn)}


@router.get("/{trial_id}")
def detail(trial_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return trials.get_trial(conn, trial_id)


@router.put("/{trial_id}/inspections")
def record(trial_id: int, form: InspectionBatch, user=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return trials.record_inspections(conn, trial_id, form.inspections, user["id"])


@router.get("/{trial_id}/evaluation")
def evaluation(trial_id: int, _user=Depends(allow())):
    with transaction() as conn:
        trial = conn.execute("SELECT * FROM fold_line_trials WHERE id=%s", (trial_id,)).fetchone()
        if trial is None:
            raise DomainError(404, "Fold line trial not found")
        return trials.evaluate(conn, trial)


@router.post("/{trial_id}/activate", status_code=201)
def activate(trial_id: int, user=Depends(allow("admin"))):
    with transaction() as conn:
        return trials.decide(conn, trial_id, "activated", user["id"])


@router.post("/{trial_id}/reject", status_code=201)
def reject(trial_id: int, user=Depends(allow("admin"))):
    with transaction() as conn:
        return trials.decide(conn, trial_id, "rejected", user["id"])
