"""Build screened handovers without HTTP so trial rules can be exercised directly."""
from datetime import date

from domain import scores
from domain.contracts import Handover, Mat, ReferenceSample
from domain.intake import add_handover, add_mat, seal
from domain.reference_bank import add_reference
from domain.tasks import run

ADMIN_ID = 1


def make_references(conn, material="cotton", center=20.0, residue=0.42, count=24):
    code_prefix = material.upper()
    for index in range(count):
        add_reference(
            conn,
            ReferenceSample(
                material=material,
                sample_code=f"REF-{code_prefix}-{index + 1:02d}",
                measured_on=date(2026, 11, 1) if index < 20 else date(2026, 11, 2),
                fold_darkness=round(center + ((index * 7) % 13 - 6) * 0.19, 3),
                residue_mg=round(residue + ((index * 5) % 11 - 5) * 0.012, 3),
            ),
        )


def screened_handover(conn, mats, code="CART-1", ticket="TICKET-1", expected=None):
    batch = add_handover(
        conn,
        Handover(handover_code=code, cart_name="测试餐车", collection_ticket=ticket,
                 expected_mats=expected or len(mats)),
    )
    for mat in mats:
        add_mat(conn, batch["id"], mat)
    sealed = seal(conn, batch["id"])
    job = scores.request_screen(conn, sealed["id"])
    queued = conn.execute("SELECT kind, payload FROM jobs WHERE id=%s", (job["id"],)).fetchone()
    result = run(conn, queued["kind"], queued["payload"])
    return sealed["id"], result


def clean_dry_mat(tag, material="cotton", darkness=20.0, residue=0.42):
    return Mat(mat_tag=tag, material=material, fold_darkness=darkness,
               residue_mg=residue, wet=False, visible_soil=False)


def mat_ids(conn, handover_id):
    return [row["id"] for row in conn.execute(
        "SELECT id FROM returned_mats WHERE handover_id=%s ORDER BY mat_tag", (handover_id,)
    ).fetchall()]
