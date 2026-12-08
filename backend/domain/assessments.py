"""Queue inventory-specific catalog assessments and persist reproducible suggestions."""
import json
from hashlib import sha256

from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.accessions import box
from domain.bilingual import (
    LANES,
    RULE_VERSION,
    build_side,
    merge_lanes,
    serialize_side,
)
from domain.text_model import assess
from domain.training_register import training_snapshot


def queue_assessment(conn, accession):
    box(conn, accession)
    if conn.execute(
        "SELECT 1 FROM disposition_manifest_lines WHERE accession=%s", (accession,),
    ).fetchone():
        raise DomainError(409, "The accession is already on a signed manifest")
    return enqueue(conn, "catalog_retention", {"accession": accession})


def find_assessment(conn, accession, assessment_id):
    row = conn.execute(
        "SELECT * FROM catalog_assessments WHERE accession=%s AND id=%s",
        (accession, assessment_id),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Catalog assessment not found for this box")
    return row


def latest_assessment(conn, accession):
    return conn.execute(
        "SELECT * FROM catalog_assessments WHERE accession=%s ORDER BY id DESC LIMIT 1",
        (accession,),
    ).fetchone()


def assessment_detail(conn, accession, assessment_id):
    """Return the immutable assessment header together with its per-lane traces."""
    row = find_assessment(conn, accession, assessment_id)
    side_rows = conn.execute(
        "SELECT * FROM catalog_assessment_sides WHERE assessment_id=%s "
        "ORDER BY CASE lane WHEN 'zh' THEN 0 WHEN 'en' THEN 1 ELSE 2 END",
        (assessment_id,),
    ).fetchall()
    if side_rows:
        sides = [serialize_side(side) for side in side_rows]
    else:
        # Assessments produced before bilingual lanes existed keep their single
        # combined evidence snapshot and remain fully valid.
        sides = [{
            "id": None,
            "assessment_id": assessment_id,
            "lane": "combined",
            "language": "combined",
            "lane_label": "整栏摘要",
            "lane_text": "",
            "category": row["category"],
            "confidence": float(row["confidence"]),
            "scores": row["scores"],
            "matched_terms": row["matched_terms"],
            "hit_count": row["matched_terms"],
            "matched_tokens": [],
            "matched_words": [],
            "recognizable": row["matched_terms"] > 0,
            "evidence_status": "legacy",
            "text_digest": None,
            "created_at": row["assessed_at"],
        }]
    return {**dict(row), "sides": sides, "lanes": {side["lane"]: side for side in sides}}


def _input_digest(description: str, supplements: list[dict]) -> str:
    payload = json.dumps(
        {
            "description": description,
            "supplements": [{"id": item["id"], "text": item["text"]} for item in supplements],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def calculate(conn, accession):
    inventory = box(conn, accession)
    training, digest = training_snapshot(conn)
    supplements = conn.execute(
        "SELECT id, lane, text FROM box_supplements WHERE accession=%s ORDER BY id",
        (accession,),
    ).fetchall()

    # The header keeps the whole copied column assessment for backward
    # compatibility; the two lane rows carry the independent bilingual traces.
    overall = assess(inventory["description"], training)
    lane_texts, _supplement_ids = merge_lanes(inventory["description"], supplements)
    sides = [
        build_side(lane, lane_texts[lane], assess(lane_texts[lane], training))
        for lane in LANES
    ]
    missing_sides = [side["lane"] for side in sides if not side["recognizable"]]
    input_digest = _input_digest(inventory["description"], supplements)

    assessment = conn.execute(
        "INSERT INTO catalog_assessments "
        "(accession,category,confidence,scores,training_digest,training_count,matched_terms,"
        "rule_version,input_digest,missing_sides) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (accession, overall["category"], overall["confidence"], Jsonb(overall["scores"]),
         digest, len(training), overall["matched_terms"],
         RULE_VERSION, input_digest, Jsonb(missing_sides)),
    ).fetchone()
    assessment_id = assessment["id"]

    for side in sides:
        conn.execute(
            "INSERT INTO catalog_assessment_sides "
            "(assessment_id,lane,lane_text,category,confidence,scores,matched_terms,"
            "matched_tokens,recognizable,evidence_status,text_digest) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (assessment_id, side["lane"], side["lane_text"], side["category"],
             side["confidence"], Jsonb(side["scores"]), side["matched_terms"],
             Jsonb(side["matched_tokens"]), side["recognizable"],
             side["evidence_status"], side["text_digest"]),
        )

    detail = assessment_detail(conn, accession, assessment_id)
    return {
        **overall,
        "assessment_id": assessment_id,
        "accession": accession,
        "training_digest": digest,
        "training_count": len(training),
        "rule_version": RULE_VERSION,
        "input_digest": input_digest,
        "missing_sides": missing_sides,
        "sides": detail["sides"],
        "lanes": detail["lanes"],
    }
