"""Calibrate Gaussian density one material at a time using leave-one-out scores."""
import hashlib
import json

import numpy as np
from sklearn.neighbors import KernelDensity

BANDWIDTHS = (0.25, 0.5, 0.9, 1.2)
DARKNESS_UNIT = 4.0
RESIDUE_UNIT_MG = 0.15
LEGACY_QUANTILE = 0.10
TRIAL_QUANTILE = 0.05


def vector(row):
    return [row["fold_darkness"] / DARKNESS_UNIT, row["residue_mg"] / RESIDUE_UNIT_MG]


def held_out(data, bandwidth):
    scores = []
    for index in range(len(data)):
        train = np.delete(data, index, axis=0)
        kde = KernelDensity(kernel="gaussian", bandwidth=bandwidth).fit(train)
        scores.append(float(kde.score_samples(data[index:index + 1])[0]))
    return scores


def calibrate(rows):
    data = np.array([vector(row) for row in rows])
    candidates = [(width, held_out(data, width)) for width in BANDWIDTHS]
    width, validation = max(candidates, key=lambda candidate: np.mean(candidate[1]))
    model = KernelDensity(kernel="gaussian", bandwidth=width).fit(data)
    metadata = {
        "bandwidth": width,
        "reference_ids": [row["id"] for row in rows],
        "reference_count": len(rows),
        "validation_log_density_mean": round(float(np.mean(validation)), 6),
        "threshold_q10": float(np.quantile(validation, 0.10)),
    }
    return model, metadata


def fit_profile(rows, quantile):
    """Fit the shared fold model and cut a split line at any leave-one-out quantile."""
    data = np.array([vector(row) for row in rows])
    candidates = [(width, held_out(data, width)) for width in BANDWIDTHS]
    width, validation = max(candidates, key=lambda candidate: np.mean(candidate[1]))
    model = KernelDensity(kernel="gaussian", bandwidth=width).fit(data)
    reference_ids = [row["id"] for row in rows]
    metadata = {
        "bandwidth": width,
        "reference_ids": reference_ids,
        "reference_count": len(rows),
        "validation_log_density_mean": round(float(np.mean(validation)), 6),
        "threshold": float(np.quantile(validation, quantile)),
        "quantile": quantile,
        "fingerprint": model_fingerprint(reference_ids, width, quantile),
    }
    return model, metadata


def restore_model(rows, bandwidth):
    return KernelDensity(kernel="gaussian", bandwidth=bandwidth).fit(
        np.array([vector(row) for row in rows])
    )


def model_fingerprint(reference_ids, bandwidth, quantile):
    payload = json.dumps(
        {"reference_ids": list(reference_ids), "bandwidth": bandwidth, "quantile": quantile},
        separators=(",", ":"), sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def assess(row, model, threshold):
    log_density = float(model.score_samples([vector(row)])[0])
    if row["wet"]:
        lane, reason = "wet_rewash", "wet"
    elif row["visible_soil"]:
        lane, reason = "dry_rewash", "visible_soil"
    elif log_density < threshold:
        lane, reason = "dry_rewash", "low_density"
    else:
        lane, reason = "clean", "profile_match"
    return lane, reason, log_density
