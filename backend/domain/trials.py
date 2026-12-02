"""Blind trials for relaxing the fold split line while protecting visibly clean dry mats.

One trial per material at a time. The roster, the current (legacy) line and the
candidate line share one fitted fold model. Both lane predictions stay hidden
until every roster mat has an independently recorded inspection.
"""
import numpy as np
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain import kde
from domain.reference_bank import references, references_by_ids

DEFAULT_ROSTER_SIZE = 12
OPEN_STATUSES = ("collecting", "ready")


def _trial(conn, trial_id, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    row = conn.execute("SELECT * FROM fold_line_trials WHERE id=%s" + suffix, (trial_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Fold line trial not found")
    return row


def _open_trial_for_material(conn, material, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        "SELECT * FROM fold_line_trials WHERE material=%s AND status = ANY(%s)" + suffix,
        (material, list(OPEN_STATUSES)),
    ).fetchone()


def _eligible_mats(conn, material, limit):
    return conn.execute(
        """
        SELECT m.id, m.material, m.fold_darkness, m.residue_mg, m.wet, m.visible_soil
        FROM returned_mats m
        JOIN fold_screenings s ON s.mat_id = m.id
        WHERE m.material = %s AND m.wet = false AND m.visible_soil = false
          AND NOT EXISTS (
              SELECT 1 FROM fold_line_trial_mats tm
              JOIN fold_line_trials t ON t.id = tm.trial_id
              WHERE tm.mat_id = m.id AND t.status = ANY(%s)
          )
        ORDER BY m.id LIMIT %s
        """,
        (material, list(OPEN_STATUSES), limit),
    ).fetchall()


def _fit_trial_profile(rows):
    data = np.array([kde.vector(row) for row in rows])
    candidates = [(width, kde.held_out(data, width)) for width in kde.BANDWIDTHS]
    bandwidth, validation = max(candidates, key=lambda candidate: np.mean(candidate[1]))
    model = kde.restore_model(rows, bandwidth)
    reference_ids = [row["id"] for row in rows]
    return {
        "model": model,
        "bandwidth": bandwidth,
        "reference_ids": reference_ids,
        "candidate_threshold": float(np.quantile(validation, kde.TRIAL_QUANTILE)),
        "legacy_threshold": float(np.quantile(validation, kde.LEGACY_QUANTILE)),
        "fingerprint": kde.model_fingerprint(reference_ids, bandwidth, kde.TRIAL_QUANTILE),
    }


def open_trial(conn, form, actor):
    material = form.material
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"fold-line-trial:{material}",),
    )
    if _open_trial_for_material(conn, material) is not None:
        raise DomainError(409, f"A blind fold line trial for {material} is still open")
    rows = references(conn, material)
    if len(rows) < 12:
        raise DomainError(409, f"{material} needs at least 12 independently checked fold references")

    explicit_ids = None
    if form.mat_ids is not None:
        explicit_ids = list(dict.fromkeys(form.mat_ids))
        if len(explicit_ids) != len(form.mat_ids):
            raise DomainError(409, "Roster mat ids must not repeat")
        roster = conn.execute(
            """
            SELECT m.id, m.material, m.fold_darkness, m.residue_mg, m.wet, m.visible_soil,
                   EXISTS (
                       SELECT 1 FROM fold_line_trial_mats tm
                       JOIN fold_line_trials t ON t.id = tm.trial_id
                       WHERE tm.mat_id = m.id AND t.status = ANY(%s)
                   ) AS on_open_trial,
                   s.lane IS NOT NULL AS screened
            FROM returned_mats m LEFT JOIN fold_screenings s ON s.mat_id = m.id
            WHERE m.id = ANY(%s)
            """,
            (list(OPEN_STATUSES), explicit_ids),
        ).fetchall()
        by_id = {row["id"]: row for row in roster}
        missing = [mat_id for mat_id in explicit_ids if mat_id not in by_id]
        if missing:
            raise DomainError(404, f"Roster mats not found: {missing[:5]}")
        bad_material = [mat_id for mat_id in explicit_ids if by_id[mat_id]["material"] != material]
        if bad_material:
            raise DomainError(409, "Every roster mat must share the trial material")
        not_screened = [mat_id for mat_id in explicit_ids if not by_id[mat_id]["screened"]]
        if not_screened:
            raise DomainError(409, "Roster mats must come from sealed, screened handovers")
        not_dry_clean = [
            mat_id for mat_id in explicit_ids
            if by_id[mat_id]["wet"] or by_id[mat_id]["visible_soil"]
        ]
        if not_dry_clean:
            raise DomainError(409, "Blind roster keeps only dry mats without visible soil")
        reserved = [mat_id for mat_id in explicit_ids if by_id[mat_id]["on_open_trial"]]
        if reserved:
            raise DomainError(409, f"Roster mats already on an open trial: {reserved[:5]}")
        roster = [by_id[mat_id] for mat_id in explicit_ids]
    else:
        roster_size = form.roster_size or DEFAULT_ROSTER_SIZE
        roster = _eligible_mats(conn, material, roster_size)
        if len(roster) < roster_size:
            raise DomainError(
                409,
                f"Only {len(roster)} screened clean-dry {material} mats are available for a blind roster",
            )

    profile = _fit_trial_profile(rows)
    trial = conn.execute(
        """
        INSERT INTO fold_line_trials(
            material, roster_size, reference_ids, bandwidth, model_fingerprint,
            candidate_quantile, candidate_threshold, legacy_threshold
        ) VALUES (%(material)s,%(roster_size)s,%(reference_ids)s,%(bandwidth)s,%(fingerprint)s,
                  %(quantile)s,%(candidate_threshold)s,%(legacy_threshold)s)
        RETURNING *
        """,
        {
            "material": material,
            "roster_size": len(roster),
            "reference_ids": Jsonb(profile["reference_ids"]),
            "bandwidth": profile["bandwidth"],
            "fingerprint": profile["fingerprint"],
            "quantile": kde.TRIAL_QUANTILE,
            "candidate_threshold": profile["candidate_threshold"],
            "legacy_threshold": profile["legacy_threshold"],
        },
    ).fetchone()
    for row in roster:
        lane, reason, density = kde.assess(row, profile["model"], profile["candidate_threshold"])
        conn.execute(
            """
            INSERT INTO fold_line_trial_mats(trial_id, mat_id, predicted_lane, predicted_reason, log_density)
            VALUES (%s,%s,%s,%s,%s)
            """,
            (trial["id"], row["id"], lane, reason, density),
        )
    return get_trial(conn, trial["id"])


def record_inspections(conn, trial_id, entries, actor):
    trial = _trial(conn, trial_id, lock=True)
    mat_ids = [entry.mat_id for entry in entries]
    rows = conn.execute(
        "SELECT id, mat_id FROM fold_line_trial_mats WHERE trial_id=%s AND mat_id = ANY(%s)",
        (trial_id, mat_ids),
    ).fetchall()
    by_mat = {row["mat_id"]: row for row in rows}
    unknown = [mat_id for mat_id in mat_ids if mat_id not in by_mat]
    if unknown:
        raise DomainError(404, f"Mats are not on this trial roster: {unknown[:5]}")
    for entry in entries:
        conn.execute(
            """
            INSERT INTO fold_line_inspections(trial_mat_id, verdict, recorded_by)
            VALUES (%(trial_mat_id)s,%(verdict)s,%(actor)s)
            ON CONFLICT (trial_mat_id) DO UPDATE
            SET verdict = EXCLUDED.verdict,
                recorded_by = EXCLUDED.recorded_by,
                updated_at = now()
            """,
            {"trial_mat_id": by_mat[entry.mat_id]["id"], "verdict": entry.verdict, "actor": actor},
        )
    inspected = conn.execute(
        "SELECT count(*) AS mats FROM fold_line_inspections i "
        "JOIN fold_line_trial_mats tm ON tm.id = i.trial_mat_id WHERE tm.trial_id=%s",
        (trial_id,),
    ).fetchone()["mats"]
    if trial["status"] == "collecting" and inspected == trial["roster_size"]:
        # The first complete batch reveals both lane predictions.
        conn.execute(
            "UPDATE fold_line_trials SET status='ready', ready_at=now(), inspection_version=inspection_version+1 "
            "WHERE id=%s",
            (trial_id,),
        )
    else:
        # Ready and even decided trials keep accepting late corrections on the same batch;
        # an activation decision keeps its own frozen basis untouched.
        conn.execute(
            "UPDATE fold_line_trials SET inspection_version=inspection_version+1 WHERE id=%s",
            (trial_id,),
        )
    return get_trial(conn, trial_id)


def _roster_rows(conn, trial):
    return conn.execute(
        """
        SELECT tm.id AS trial_mat_id, tm.mat_id, tm.predicted_lane, tm.predicted_reason, tm.log_density,
               i.verdict, i.recorded_at, i.updated_at,
               m.fold_darkness, m.residue_mg, m.wet, m.visible_soil
        FROM fold_line_trial_mats tm
        JOIN returned_mats m ON m.id = tm.mat_id
        LEFT JOIN fold_line_inspections i ON i.trial_mat_id = tm.id
        WHERE tm.trial_id=%s ORDER BY tm.id
        """,
        (trial["id"],),
    ).fetchall()


def _legacy_model(conn, trial):
    refs = references_by_ids(conn, trial["material"], trial["reference_ids"])
    return kde.restore_model(refs, trial["bandwidth"])


def evaluate(conn, trial):
    rows = _roster_rows(conn, trial)
    inspected = [row for row in rows if row["verdict"] is not None]
    if len(inspected) < trial["roster_size"]:
        raise DomainError(
            409,
            f"Only {len(inspected)} of {trial['roster_size']} roster mats have real inspections",
        )
    legacy = _legacy_model(conn, trial)
    metrics = {
        "inspected": len(inspected),
        "roster_size": trial["roster_size"],
        "legacy_line": {"mis_washed_clean": 0, "dirty_placed_clean": 0},
        "candidate_line": {"mis_washed_clean": 0, "dirty_placed_clean": 0},
        "verdicts": {"clean": 0, "rewash": 0},
    }
    for row in inspected:
        metrics["verdicts"][row["verdict"]] += 1
        legacy_lane, _reason, _density = kde.assess(row, legacy, trial["legacy_threshold"])
        if row["verdict"] == "clean":
            if row["predicted_lane"] != "clean":
                metrics["candidate_line"]["mis_washed_clean"] += 1
            if legacy_lane != "clean":
                metrics["legacy_line"]["mis_washed_clean"] += 1
        else:
            if row["predicted_lane"] == "clean":
                metrics["candidate_line"]["dirty_placed_clean"] += 1
            if legacy_lane == "clean":
                metrics["legacy_line"]["dirty_placed_clean"] += 1
    metrics["gate_passed"] = (
        metrics["candidate_line"]["mis_washed_clean"] < metrics["legacy_line"]["mis_washed_clean"]
        and metrics["candidate_line"]["dirty_placed_clean"] <= metrics["legacy_line"]["dirty_placed_clean"]
    )
    return metrics


def _decision(conn, trial_id):
    return conn.execute(
        "SELECT * FROM fold_line_decisions WHERE trial_id=%s", (trial_id,)
    ).fetchone()


def decide(conn, trial_id, decision, actor):
    trial = _trial(conn, trial_id, lock=True)
    if trial["status"] == "decided":
        raise DomainError(409, "This trial already has a recorded decision")
    if trial["status"] != "ready":
        raise DomainError(409, "Collect every roster inspection before deciding")
    metrics = evaluate(conn, trial)
    if decision == "activated" and not metrics["gate_passed"]:
        raise DomainError(
            409,
            "Candidate line not enabled: it must reduce mis-washed clean mats "
            "without placing more dirty mats in the clean lane",
        )
    basis = {
        "metrics": metrics,
        "candidate_threshold": trial["candidate_threshold"],
        "legacy_threshold": trial["legacy_threshold"],
        "model_fingerprint": trial["model_fingerprint"],
        "inspection_version": trial["inspection_version"],
    }
    conn.execute(
        """
        INSERT INTO fold_line_decisions(trial_id, material, decision, inspection_version, basis, decided_by)
        VALUES (%s,%s,%s,%s,%s,%s)
        """,
        (trial_id, trial["material"], decision, trial["inspection_version"], Jsonb(basis), actor),
    )
    if decision == "activated":
        conn.execute(
            """
            INSERT INTO active_fold_lines(
                material, trial_id, reference_ids, bandwidth, model_fingerprint,
                threshold_rule, threshold_value, activated_by
            ) VALUES (%(material)s,%(trial_id)s,%(reference_ids)s,%(bandwidth)s,%(fingerprint)s,
                      'q05',%(threshold)s,%(actor)s)
            ON CONFLICT (material) DO UPDATE SET
                trial_id = EXCLUDED.trial_id,
                reference_ids = EXCLUDED.reference_ids,
                bandwidth = EXCLUDED.bandwidth,
                model_fingerprint = EXCLUDED.model_fingerprint,
                threshold_rule = EXCLUDED.threshold_rule,
                threshold_value = EXCLUDED.threshold_value,
                activated_by = EXCLUDED.activated_by,
                activated_at = now()
            """,
            {
                "material": trial["material"],
                "trial_id": trial_id,
                "reference_ids": Jsonb(trial["reference_ids"]),
                "bandwidth": trial["bandwidth"],
                "fingerprint": trial["model_fingerprint"],
                "threshold": trial["candidate_threshold"],
                "actor": actor,
            },
        )
    conn.execute(
        "UPDATE fold_line_trials SET status='decided', decided_at=now() WHERE id=%s",
        (trial_id,),
    )
    return get_trial(conn, trial_id)


def get_trial(conn, trial_id):
    trial = _trial(conn, trial_id)
    rows = _roster_rows(conn, trial)
    decision = _decision(conn, trial_id)
    inspected = [row for row in rows if row["verdict"] is not None]
    payload = {
        "id": trial["id"],
        "material": trial["material"],
        "status": trial["status"],
        "roster_size": trial["roster_size"],
        "inspected_count": len(inspected),
        "inspection_version": trial["inspection_version"],
        "created_at": trial["created_at"],
        "ready_at": trial["ready_at"],
        "decided_at": trial["decided_at"],
    }
    roster = [
        {
            "mat_id": row["mat_id"],
            "inspected": row["verdict"] is not None,
            "verdict": row["verdict"],
        }
        for row in rows
    ]
    if trial["status"] == "collecting":
        # Both predictions stay hidden while real inspections are still coming in.
        payload["roster"] = roster
        payload["predictions_hidden"] = True
        return payload
    payload["predictions_hidden"] = False
    payload["candidate_quantile"] = trial["candidate_quantile"]
    payload["candidate_threshold"] = trial["candidate_threshold"]
    payload["legacy_threshold"] = trial["legacy_threshold"]
    payload["bandwidth"] = trial["bandwidth"]
    payload["model_fingerprint"] = trial["model_fingerprint"]
    payload["reference_ids"] = trial["reference_ids"]
    payload["roster"] = [
        {
            **entry,
            "predicted_lane": row["predicted_lane"],
            "predicted_reason": row["predicted_reason"],
            "log_density": row["log_density"],
        }
        for entry, row in zip(roster, rows)
    ]
    if decision is not None:
        payload["decision"] = {
            "decision": decision["decision"],
            "decided_at": decision["decided_at"],
            "inspection_version": decision["inspection_version"],
            "basis": decision["basis"],
        }
    if len(inspected) == trial["roster_size"]:
        payload["live_metrics"] = evaluate(conn, trial)
    return payload


def list_trials(conn, material=None):
    if material:
        rows = conn.execute(
            "SELECT id FROM fold_line_trials WHERE material=%s ORDER BY id DESC", (material,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT id FROM fold_line_trials ORDER BY id DESC").fetchall()
    return [get_trial(conn, row["id"]) for row in rows]


def active_lines(conn):
    return conn.execute("SELECT * FROM active_fold_lines ORDER BY material").fetchall()


def active_line(conn, material):
    return conn.execute("SELECT * FROM active_fold_lines WHERE material=%s", (material,)).fetchone()


def screening_snapshot(conn, materials):
    """Freeze the line each material is screened against when a handover is sealed."""
    profiles = {}
    for material in sorted(set(materials)):
        pinned = active_line(conn, material)
        if pinned is None:
            rows = references(conn, material)
            if len(rows) < 12:
                raise DomainError(
                    409, f"{material} needs at least 12 independently checked fold references"
                )
            profiles[material] = {
                "mode": "live",
                "references": [
                    {key: row[key] for key in ("id", "fold_darkness", "residue_mg")} for row in rows
                ],
            }
        else:
            refs = references_by_ids(conn, material, pinned["reference_ids"])
            profiles[material] = {
                "mode": "pinned",
                "references": [
                    {key: row[key] for key in ("id", "fold_darkness", "residue_mg")} for row in refs
                ],
                "bandwidth": pinned["bandwidth"],
                "threshold_rule": pinned["threshold_rule"],
                "threshold_value": pinned["threshold_value"],
                "model_fingerprint": pinned["model_fingerprint"],
            }
    return profiles
