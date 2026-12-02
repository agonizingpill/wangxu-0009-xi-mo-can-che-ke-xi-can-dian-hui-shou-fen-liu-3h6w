"""HTTP behavior: prediction hiding, role gates and the correction/activation ordering."""
import pytest
from fastapi.testclient import TestClient

from core.access import identity
from main import app
from tests.helpers import ADMIN_ID, mat_ids
from tests.test_trials import _seed_roster_handover, _verdicts_matching_candidate


def _client(role):
    user = {"admin": {"id": ADMIN_ID, "username": "admin", "role": "admin"},
            "operator": {"id": 2, "username": "operator", "role": "operator"},
            "viewer": {"id": 3, "username": "viewer", "role": "viewer"}}[role]
    app.dependency_overrides[identity] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_collecting_trial_hides_predictions_over_http(conn):
    handover_id = _seed_roster_handover(conn)
    client = _client("operator")
    created = client.post(
        "/fold-line-trials",
        json={"material": "cotton", "mat_ids": mat_ids(conn, handover_id)},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["predictions_hidden"] is True
    assert "predicted_lane" not in body["roster"][0]
    assert "candidate_threshold" not in body

    trial_id = body["id"]
    # Viewers can read but still cannot see predictions while collecting.
    viewer_body = _client("viewer").get(f"/fold-line-trials/{trial_id}").json()
    assert viewer_body["predictions_hidden"] is True

    # Operators cannot activate; only admins hold the activation gate.
    forbidden = _client("operator").post(f"/fold-line-trials/{trial_id}/activate")
    assert forbidden.status_code == 403


def test_correction_before_and_after_activation_keep_decision_basis(conn):
    handover_id = _seed_roster_handover(conn)
    admin = _client("admin")
    trial = admin.post(
        "/fold-line-trials",
        json={"material": "cotton", "mat_ids": mat_ids(conn, handover_id)},
    ).json()
    trial_id = trial["id"]
    entries = _verdicts_matching_candidate(conn, trial_id)
    # First correct one verdict, then send the rest: readiness must use the latest result.
    flipped = [{"mat_id": entries[0].mat_id, "verdict": "rewash"}]
    r1 = admin.put(f"/fold-line-trials/{trial_id}/inspections", json={"inspections": flipped})
    assert r1.status_code == 200
    corrected_back = [{"mat_id": entries[0].mat_id, "verdict": entries[0].verdict}]
    admin.put(f"/fold-line-trials/{trial_id}/inspections",
              json={"inspections": corrected_back + [e.model_dump() for e in entries[1:]]})
    ready = admin.get(f"/fold-line-trials/{trial_id}").json()
    assert ready["status"] == "ready"
    assert ready["live_metrics"]["gate_passed"] is True

    activated = admin.post(f"/fold-line-trials/{trial_id}/activate")
    assert activated.status_code == 201
    basis = activated.json()["decision"]["basis"]
    # A late correction after activation stays on the same batch and does not rewrite the basis.
    late = admin.put(
        f"/fold-line-trials/{trial_id}/inspections",
        json={"inspections": [{"mat_id": entries[0].mat_id, "verdict": "rewash"}]},
    )
    assert late.status_code == 200
    again = admin.get(f"/fold-line-trials/{trial_id}").json()
    assert again["decision"]["basis"] == basis
    lines = admin.get("/fold-line-trials/active-lines").json()["items"]
    assert lines and lines[0]["material"] == "cotton" and lines[0]["threshold_rule"] == "q05"


def test_evaluation_endpoint_waits_for_the_full_batch(conn):
    handover_id = _seed_roster_handover(conn)
    admin = _client("admin")
    trial_id = admin.post(
        "/fold-line-trials",
        json={"material": "cotton", "mat_ids": mat_ids(conn, handover_id)},
    ).json()["id"]
    entries = _verdicts_matching_candidate(conn, trial_id)
    missing = admin.get(f"/fold-line-trials/{trial_id}/evaluation")
    assert missing.status_code == 409
    admin.put(f"/fold-line-trials/{trial_id}/inspections",
              json={"inspections": [e.model_dump() for e in entries]})
    metrics = admin.get(f"/fold-line-trials/{trial_id}/evaluation").json()
    assert metrics["inspected"] == 12
    assert "candidate_line" in metrics and "legacy_line" in metrics
