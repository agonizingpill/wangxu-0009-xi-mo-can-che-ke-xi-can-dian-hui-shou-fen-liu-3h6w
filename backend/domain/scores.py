"""Run a material-specific fold screen on the reconciled contents of a handover."""
from core.errors import DomainError
from core.jobs import enqueue
from domain import kde
from domain.intake import handover
from domain import trials

KIND = "screen_mat_folds"


def request_screen(conn, handover_id):
    batch = handover(conn, handover_id, lock=True)
    if batch["stage"] == "collecting":
        raise DomainError(409, "Reconcile and seal the handover before fold screening")
    if batch["stage"] == "dispatched":
        raise DomainError(409, "A dispatched handover cannot be screened again")
    if batch["score_job_id"] is not None:
        job = conn.execute("SELECT id,kind,status FROM jobs WHERE id=%s", (batch["score_job_id"],)).fetchone()
        if job["status"] != "failed":
            return job
    materials = conn.execute(
        "SELECT DISTINCT material FROM returned_mats WHERE handover_id=%s", (handover_id,)
    ).fetchall()
    snapshot = trials.screening_snapshot(conn, [row["material"] for row in materials])
    job = enqueue(conn, KIND, {"handover_id": handover_id, "profiles": snapshot})
    conn.execute("UPDATE mat_handovers SET score_job_id=%s WHERE id=%s", (job["id"], handover_id))
    return job


def _build_model(profile):
    references = profile["references"]
    if profile.get("mode") == "pinned":
        model = kde.restore_model(references, profile["bandwidth"])
        return model, profile["threshold_value"], profile["threshold_rule"], profile["model_fingerprint"]
    model, metadata = kde.calibrate(references)
    return (
        model,
        metadata["threshold_q10"],
        "q10",
        kde.model_fingerprint(metadata["reference_ids"], metadata["bandwidth"], kde.LEGACY_QUANTILE),
    )


def screen(conn, handover_id, profiles):
    batch = handover(conn, handover_id, lock=True)
    if batch["stage"] != "sealed":
        raise DomainError(409, "Only sealed handovers can run a fold screen")
    rows = conn.execute(
        """
        SELECT id,material,fold_darkness,residue_mg,wet,visible_soil
        FROM returned_mats WHERE handover_id=%s ORDER BY id
        """,
        (handover_id,),
    ).fetchall()
    models = {material: _build_model(profile) for material, profile in profiles.items()}
    counts = {"clean": 0, "dry_rewash": 0, "wet_rewash": 0}
    material_profiles = {}
    for row in rows:
        model, threshold, rule, fingerprint = models[row["material"]]
        lane, reason, density = kde.assess(row, model, threshold)
        counts[lane] += 1
        conn.execute(
            """
            INSERT INTO fold_screenings(
                mat_id,job_id,lane,reason,log_density,clean_threshold,model_fingerprint,threshold_rule
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (row["id"], batch["score_job_id"], lane, reason, density, threshold, fingerprint, rule),
        )
    for material, (_model, threshold, rule, fingerprint) in models.items():
        material_profiles[material] = {
            "threshold": threshold,
            "threshold_rule": rule,
            "model_fingerprint": fingerprint,
        }
    conn.execute("UPDATE mat_handovers SET stage='sorting' WHERE id=%s", (handover_id,))
    return {
        "handover_id": handover_id, "lane_counts": counts,
        "material_profiles": material_profiles,
    }
