import numpy as np
import pytest
from sklearn.neighbors import KernelDensity

from core.errors import DomainError
from domain import kde, trials
from domain.contracts import InspectionEntry, TrialOpen
from domain.reference_bank import references
from tests.helpers import ADMIN_ID, clean_dry_mat, make_references, mat_ids, screened_handover

MATERIAL = "cotton"


def _roster_rows(conn, trial_id):
    return conn.execute(
        """SELECT tm.mat_id, tm.predicted_lane FROM fold_line_trial_mats tm
           WHERE tm.trial_id=%s ORDER BY tm.id""",
        (trial_id,),
    ).fetchall()


def _thresholds(conn):
    rows = references(conn, MATERIAL)
    data = [kde.vector(row) for row in rows]
    candidates = [(bw, kde.held_out(np.array(data), bw)) for bw in kde.BANDWIDTHS]
    bandwidth, validation = max(candidates, key=lambda c: np.mean(c[1]))
    model = KernelDensity(kernel="gaussian", bandwidth=bandwidth).fit(np.array(data))
    q10 = float(np.quantile(validation, kde.LEGACY_QUANTILE))
    q05 = float(np.quantile(validation, kde.TRIAL_QUANTILE))
    return model, q10, q05


def _gap_mat(conn):
    """A dry, visibly clean mat the relaxed line keeps but the legacy line rewashes."""
    model, q10, q05 = _thresholds(conn)
    for step in range(150):
        darkness = 21.0 + step * 0.01
        row = {"fold_darkness": darkness, "residue_mg": 0.42, "wet": False, "visible_soil": False}
        density = float(model.score_samples([kde.vector(row)])[0])
        if q05 <= density < q10:
            return clean_dry_mat("CT-GAP", darkness=round(darkness, 3), residue=0.42)
    raise AssertionError("No mat lands between the q05 and q10 split lines")


def _seed_roster_handover(conn):
    make_references(conn)
    mats = [clean_dry_mat(f"CT-{i + 1:03d}", darkness=20.0 + (i % 4) * 0.5) for i in range(11)]
    mats.append(_gap_mat(conn))
    handover_id, _ = screened_handover(conn, mats, code="CART-1", ticket="TICKET-1")
    return handover_id


def _open_with_roster(conn, handover_id):
    ids = mat_ids(conn, handover_id)
    trial = trials.open_trial(conn, TrialOpen(material=MATERIAL, mat_ids=ids), ADMIN_ID)
    return trial, ids


def _verdicts_matching_candidate(conn, trial_id):
    return [
        InspectionEntry(
            mat_id=row["mat_id"],
            verdict="clean" if row["predicted_lane"] == "clean" else "rewash",
        )
        for row in _roster_rows(conn, trial_id)
    ]


def _ready_trial(conn):
    handover_id = _seed_roster_handover(conn)
    trial, _ = _open_with_roster(conn, handover_id)
    trials.record_inspections(conn, trial["id"], _verdicts_matching_candidate(conn, trial["id"]), ADMIN_ID)
    return trial["id"]


def test_open_trial_fixes_roster_lines_and_shared_model(conn):
    handover_id = _seed_roster_handover(conn)
    trial, ids = _open_with_roster(conn, handover_id)
    assert trial["status"] == "collecting"
    assert trial["roster_size"] == 12
    assert len(trial["roster"]) == 12
    stored = conn.execute("SELECT * FROM fold_line_trials WHERE id=%s", (trial["id"],)).fetchone()
    assert stored["candidate_threshold"] < stored["legacy_threshold"]
    assert stored["candidate_quantile"] == kde.TRIAL_QUANTILE
    assert len(stored["reference_ids"]) == 24
    assert stored["model_fingerprint"]
    assert {row["mat_id"] for row in _roster_rows(conn, trial["id"])} == set(ids)
    # The shared model means one mat differs only because of the quantile cut.
    gap = conn.execute(
        """SELECT tm.predicted_lane FROM fold_line_trial_mats tm
           JOIN returned_mats m ON m.id=tm.mat_id WHERE tm.trial_id=%s AND m.mat_tag='CT-GAP'""",
        (trial["id"],),
    ).fetchone()
    assert gap["predicted_lane"] == "clean"


def test_predictions_are_hidden_until_all_inspections_arrive(conn):
    handover_id = _seed_roster_handover(conn)
    trial, _ = _open_with_roster(conn, handover_id)
    assert trial["predictions_hidden"] is True
    assert "predicted_lane" not in trial["roster"][0]
    assert "candidate_threshold" not in trial
    assert _roster_rows(conn, trial["id"])[0]["predicted_lane"] in {"clean", "dry_rewash"}

    entries = _verdicts_matching_candidate(conn, trial["id"])
    partial = trials.record_inspections(conn, trial["id"], entries[:6], ADMIN_ID)
    assert partial["status"] == "collecting"
    assert partial["inspected_count"] == 6
    full = trials.record_inspections(conn, trial["id"], entries[6:], ADMIN_ID)
    assert full["status"] == "ready"
    assert full["predictions_hidden"] is False
    assert full["roster"][0]["predicted_lane"] in {"clean", "dry_rewash"}
    assert full["candidate_threshold"] < full["legacy_threshold"]


def test_only_one_open_trial_per_material(conn):
    handover_id = _seed_roster_handover(conn)
    _open_with_roster(conn, handover_id)
    with pytest.raises(DomainError) as exc:
        trials.open_trial(conn, TrialOpen(material=MATERIAL, roster_size=1), ADMIN_ID)
    assert exc.value.status == 409
    # A second material can still open its own trial in parallel.
    make_references(conn, material="silicone", center=14.4, residue=0.23)
    silicone_mats = [
        clean_dry_mat(f"SI-{i + 1:03d}", material="silicone", darkness=14.5 + i * 0.1)
        for i in range(12)
    ]
    silicone_id, _ = screened_handover(conn, silicone_mats, code="CART-SI", ticket="TICK-SI")
    other = trials.open_trial(
        conn, TrialOpen(material="silicone", mat_ids=mat_ids(conn, silicone_id)), ADMIN_ID
    )
    assert other["material"] == "silicone"
    # Deciding the cotton trial frees the material for a later blind round.
    cotton_id = trials.list_trials(conn, MATERIAL)[0]["id"]
    trials.record_inspections(conn, cotton_id, _verdicts_matching_candidate(conn, cotton_id), ADMIN_ID)
    trials.decide(conn, cotton_id, "rejected", ADMIN_ID)
    next_round = trials.open_trial(
        conn, TrialOpen(material=MATERIAL, mat_ids=mat_ids(conn, handover_id)), ADMIN_ID
    )
    assert next_round["status"] == "collecting"


def test_retries_do_not_double_count(conn):
    handover_id = _seed_roster_handover(conn)
    trial, _ = _open_with_roster(conn, handover_id)
    entries = _verdicts_matching_candidate(conn, trial["id"])
    first = trials.record_inspections(conn, trial["id"], entries[:11], ADMIN_ID)
    assert first["inspected_count"] == 11
    # Re-send an overlapping batch: the shared gap mat was already in the first batch.
    late = trials.record_inspections(conn, trial["id"], entries[:12], ADMIN_ID)
    assert late["inspected_count"] == 12
    assert late["status"] == "ready"
    count = conn.execute(
        "SELECT count(*) AS c FROM fold_line_inspections i "
        "JOIN fold_line_trial_mats tm ON tm.id=i.trial_mat_id WHERE tm.trial_id=%s",
        (trial["id"],),
    ).fetchone()["c"]
    assert count == 12
    flipped = InspectionEntry(mat_id=entries[0].mat_id, verdict="rewash")
    trials.record_inspections(conn, trial["id"], [flipped], ADMIN_ID)
    count = conn.execute(
        "SELECT count(*) AS c FROM fold_line_inspections i "
        "JOIN fold_line_trial_mats tm ON tm.id=i.trial_mat_id WHERE tm.trial_id=%s",
        (trial["id"],),
    ).fetchone()["c"]
    assert count == 12


def test_activation_gate_requires_fewer_miswash_and_no_extra_dirty_placement(conn):
    trial_id = _ready_trial(conn)
    detail = trials.get_trial(conn, trial_id)
    metrics = detail["live_metrics"]
    assert metrics["gate_passed"] is True
    assert metrics["candidate_line"]["mis_washed_clean"] == metrics["legacy_line"]["mis_washed_clean"] - 1
    assert metrics["candidate_line"]["dirty_placed_clean"] == 0
    activated = trials.decide(conn, trial_id, "activated", ADMIN_ID)
    assert activated["status"] == "decided"
    line = trials.active_line(conn, MATERIAL)
    assert line["threshold_rule"] == "q05"
    assert line["model_fingerprint"] == activated["model_fingerprint"]
    assert activated["decision"]["basis"]["metrics"]["gate_passed"] is True
    assert activated["decision"]["basis"]["inspection_version"] == activated["inspection_version"]


def test_gate_blocks_activation_when_dirty_mat_lands_in_clean_lane(conn):
    trial_id = _ready_trial(conn)
    # The gap mat is clean under the relaxed line but rewash under the legacy line.
    target = conn.execute(
        """SELECT tm.mat_id, tm.predicted_lane FROM fold_line_trial_mats tm
           JOIN returned_mats m ON m.id=tm.mat_id WHERE tm.trial_id=%s AND m.mat_tag='CT-GAP'""",
        (trial_id,),
    ).fetchone()
    assert target["predicted_lane"] == "clean"
    trials.record_inspections(
        conn, trial_id, [InspectionEntry(mat_id=target["mat_id"], verdict="rewash")], ADMIN_ID
    )
    detail = trials.get_trial(conn, trial_id)
    assert detail["live_metrics"]["candidate_line"]["dirty_placed_clean"] == 1
    assert detail["live_metrics"]["legacy_line"]["dirty_placed_clean"] == 0
    assert detail["live_metrics"]["gate_passed"] is False
    with pytest.raises(DomainError) as exc:
        trials.decide(conn, trial_id, "activated", ADMIN_ID)
    assert exc.value.status == 409
    rejected = trials.decide(conn, trial_id, "rejected", ADMIN_ID)
    assert rejected["decision"]["decision"] == "rejected"
    assert trials.active_line(conn, MATERIAL) is None


def test_activation_freezes_basis_but_late_corrections_keep_landing_on_batch(conn):
    trial_id = _ready_trial(conn)
    activated = trials.decide(conn, trial_id, "activated", ADMIN_ID)
    frozen = activated["decision"]["basis"]
    target = _roster_rows(conn, trial_id)[0]
    updated = trials.record_inspections(
        conn, trial_id, [InspectionEntry(mat_id=target["mat_id"], verdict="rewash")], ADMIN_ID
    )
    assert updated["id"] == trial_id
    assert updated["decision"]["basis"] == frozen
    assert updated["inspection_version"] == activated["inspection_version"] + 1
    decision_row = conn.execute(
        "SELECT * FROM fold_line_decisions WHERE trial_id=%s", (trial_id,)
    ).fetchone()
    assert decision_row["basis"]["inspection_version"] == frozen["inspection_version"]
    with pytest.raises(DomainError):
        trials.decide(conn, trial_id, "rejected", ADMIN_ID)


def test_sealed_screen_uses_the_line_active_at_seal_time(conn):
    trial_id = _ready_trial(conn)
    trials.decide(conn, trial_id, "activated", ADMIN_ID)
    make_references(conn, material="silicone", center=14.4, residue=0.23)
    silicone_mats = [
        clean_dry_mat("SI-101", material="silicone", darkness=14.5, residue=0.24),
        clean_dry_mat("SI-102", material="silicone", darkness=14.7, residue=0.25),
    ]
    silicone_id, silicone_result = screened_handover(
        conn, silicone_mats, code="CART-2", ticket="TICKET-2"
    )
    assert set(silicone_result["material_profiles"]) == {"silicone"}
    assert silicone_result["material_profiles"]["silicone"]["threshold_rule"] == "q10"

    cotton_mats = [clean_dry_mat(f"CT2-{i:03d}", darkness=20.2 + i * 0.4) for i in range(3)]
    cotton_id, cotton_result = screened_handover(
        conn, cotton_mats, code="CART-3", ticket="TICKET-3"
    )
    profile = cotton_result["material_profiles"]["cotton"]
    line = trials.active_line(conn, MATERIAL)
    assert profile["threshold_rule"] == "q05"
    assert profile["model_fingerprint"] == line["model_fingerprint"]
    screening = conn.execute(
        "SELECT DISTINCT threshold_rule, model_fingerprint FROM fold_screenings "
        "JOIN returned_mats m ON m.id=fold_screenings.mat_id WHERE m.handover_id=%s",
        (cotton_id,),
    ).fetchone()
    assert screening["threshold_rule"] == "q05"
    assert screening["model_fingerprint"] == line["model_fingerprint"]
    assert silicone_id != cotton_id
