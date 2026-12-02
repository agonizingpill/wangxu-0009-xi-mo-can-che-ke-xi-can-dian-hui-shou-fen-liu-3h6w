"""Dispatch the queued clean-reference scoring job."""
from core.errors import DomainError
from domain.scores import KIND, screen


def run(conn, kind, payload):
    if kind == KIND:
        profiles = payload.get("profiles")
        if profiles is None:
            # Jobs enqueued before pinned fold lines existed: live calibration per material.
            profiles = {
                material: {"mode": "live", "references": references}
                for material, references in payload["references"].items()
            }
        return screen(conn, payload["handover_id"], profiles)
    raise DomainError(422, "Unsupported folds scoring task")
