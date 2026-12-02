"""Keep calibration references separately from unreviewed returned mats."""
from core.errors import DomainError

MIN_REFERENCES = 12
REFERENCE_LIMIT = 40


def add_reference(conn, form, *, seed=False):
    conflict = " ON CONFLICT(material,sample_code) DO NOTHING" if seed else ""
    return conn.execute(
        """
        INSERT INTO clean_fold_references (material,sample_code,measured_on,fold_darkness,residue_mg)
        VALUES (%(material)s,%(sample_code)s,%(measured_on)s,%(fold_darkness)s,%(residue_mg)s)
        """ + conflict + " RETURNING *",
        form.model_dump(),
    ).fetchone()


def references(conn, material, limit=REFERENCE_LIMIT):
    return conn.execute(
        "SELECT * FROM clean_fold_references WHERE material=%s ORDER BY id DESC LIMIT %s", (material, limit)
    ).fetchall()


def freeze(conn, materials):
    profiles = {}
    for material in sorted(set(materials)):
        rows = references(conn, material)
        if len(rows) < MIN_REFERENCES:
            raise DomainError(409, f"{material} needs at least {MIN_REFERENCES} independently checked fold references")
        profiles[material] = [
            {key: row[key] for key in ("id", "fold_darkness", "residue_mg")} for row in rows
        ]
    return profiles


def references_by_ids(conn, material, reference_ids):
    if not reference_ids:
        raise DomainError(409, f"{material} fold line needs its frozen calibration references")
    rows = conn.execute(
        "SELECT id,fold_darkness,residue_mg FROM clean_fold_references "
        "WHERE material=%s AND id = ANY(%s)",
        (material, list(reference_ids)),
    ).fetchall()
    by_id = {row["id"]: row for row in rows}
    missing = [ref_id for ref_id in reference_ids if ref_id not in by_id]
    if missing:
        raise DomainError(409, f"{material} fold line references are no longer complete: {missing[:5]}")
    return [by_id[ref_id] for ref_id in reference_ids]
