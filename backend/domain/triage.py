"""System-adjudicated batch routing for bilingual catalog assessments.

A triage batch evaluates a list of boxes through the existing assessment
engine, applies the versioned lane rules, allocates the limited review slots
deterministically, and persists one result row per box.  The routing decision
never rewrites the assessment evidence it was based on.
"""
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, StringConstraints
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.assessments import assessment_detail, calculate, latest_assessment
from domain.bilingual import (
    DEFAULT_REVIEW_CAPACITY,
    RULE_VERSION,
    ROUTE_MANUAL_REVIEW,
    ROUTE_PROPOSAL_READY,
    ROUTE_REVIEW_WAITING,
    adjudicate,
    allocate_routes,
)
from domain.accessions import Reference, box
from domain.retention_policy import MIN_CONFIDENCE

RuleVersionName = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{2,47}$")
]
ReviewNote = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=400)]


class TriageBatchInput(BaseModel):
    accessions: list[Reference] | None = Field(default=None, max_length=40)
    review_capacity: int | None = Field(default=None, ge=0, le=100)


class RuleVersionInput(BaseModel):
    version: RuleVersionName
    min_confidence: float = Field(default=MIN_CONFIDENCE, ge=0.0, le=1.0)
    review_capacity: int = Field(default=DEFAULT_REVIEW_CAPACITY, ge=0, le=100)
    conflict_policy: Literal["block_direct_proposal", "route_to_review"] = "block_direct_proposal"
    note: str | None = Field(default=None, max_length=400)


class ReviewResolutionInput(BaseModel):
    decision: Literal["cleared", "rejected"]
    note: ReviewNote


def active_rule(conn) -> dict:
    row = conn.execute(
        "SELECT * FROM catalog_rule_versions WHERE active ORDER BY published_at DESC, version DESC LIMIT 1"
    ).fetchone()
    if row is not None:
        return dict(row)
    return {
        "version": RULE_VERSION,
        "min_confidence": MIN_CONFIDENCE,
        "review_capacity": DEFAULT_REVIEW_CAPACITY,
        "conflict_policy": "block_direct_proposal",
    }


def rule_for_version(conn, version: str) -> dict:
    row = conn.execute(
        "SELECT * FROM catalog_rule_versions WHERE version=%s", (version,)
    ).fetchone()
    return dict(row) if row is not None else active_rule(conn)


def resolve_accessions(conn, requested: list[str] | None) -> list[str]:
    if requested:
        unique = list(dict.fromkeys(requested))
        for accession in unique:
            box(conn, accession)
        return unique
    rows = conn.execute(
        "SELECT b.accession FROM archive_boxes b "
        "WHERE NOT EXISTS (SELECT 1 FROM disposition_manifest_lines l WHERE l.accession = b.accession) "
        "ORDER BY b.accession LIMIT 200"
    ).fetchall()
    return [row["accession"] for row in rows]


def create_batch(conn, body: TriageBatchInput, actor: str) -> dict:
    accessions = resolve_accessions(conn, body.accessions)
    if not accessions:
        raise DomainError(409, "There are no boxes available for triage")
    rule = active_rule(conn)
    capacity = (
        body.review_capacity
        if body.review_capacity is not None
        else int(rule["review_capacity"])
    )
    batch_no = "TRG-" + uuid4().hex[:12].upper()
    batch = conn.execute(
        "INSERT INTO triage_batches (batch_no, rule_version, review_capacity, accessions, status, created_by) "
        "VALUES (%s,%s,%s,%s,'queued',%s) RETURNING id, batch_no, rule_version, review_capacity, status",
        (batch_no, rule["version"], capacity, Jsonb(accessions), actor),
    ).fetchone()
    job = enqueue(conn, "catalog_triage", {"batch_id": batch["id"]})
    return {
        "batch_id": batch["id"],
        "batch_no": batch["batch_no"],
        "rule_version": batch["rule_version"],
        "review_capacity": batch["review_capacity"],
        "accessions": accessions,
        "status": "queued",
        "job": job,
    }


def _result_dict(conn, row) -> dict:
    result = dict(row)
    detail = assessment_detail(conn, row["accession"], row["assessment_id"])
    result["sides"] = detail["sides"]
    result["lanes"] = detail["lanes"]
    return result


def get_batch(conn, batch_id: int) -> dict:
    batch = conn.execute("SELECT * FROM triage_batches WHERE id=%s", (batch_id,)).fetchone()
    if batch is None:
        raise DomainError(404, "Triage batch not found")
    rows = conn.execute(
        "SELECT * FROM box_triage_results WHERE batch_id=%s "
        "ORDER BY COALESCE(review_slot, 10000), priority, risk_score DESC, accession",
        (batch_id,),
    ).fetchall()
    results = [_result_dict(conn, row) for row in rows]
    counts = {
        "total": len(results),
        ROUTE_MANUAL_REVIEW: sum(item["route"] == ROUTE_MANUAL_REVIEW for item in results),
        ROUTE_REVIEW_WAITING: sum(item["route"] == ROUTE_REVIEW_WAITING for item in results),
        ROUTE_PROPOSAL_READY: sum(item["route"] == ROUTE_PROPOSAL_READY for item in results),
        "conflicts": sum(item["decision_code"] == "category_conflict" for item in results),
        "missing_side": sum(bool(item["missing_sides"]) for item in results),
    }
    return {**dict(batch), "results": results, "counts": counts}


def list_batches(conn, limit: int = 30) -> dict:
    rows = conn.execute(
        "SELECT b.*, (SELECT count(*) FROM box_triage_results r WHERE r.batch_id=b.id) AS result_count "
        "FROM triage_batches b ORDER BY b.id DESC LIMIT %s",
        (limit,),
    ).fetchall()
    return {"batches": rows}


def latest_result_for_box(conn, accession: str) -> dict:
    box(conn, accession)
    row = conn.execute(
        "SELECT r.*, b.batch_no, b.rule_version AS batch_rule_version, b.status AS batch_status "
        "FROM box_triage_results r JOIN triage_batches b ON b.id = r.batch_id "
        "WHERE r.accession=%s ORDER BY r.id DESC LIMIT 1",
        (accession,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "No triage result recorded for this box")
    return _result_dict(conn, row)


def run_batch(conn, batch_id: int) -> dict:
    """Execute one queued (or explicitly requested) triage batch."""
    batch = conn.execute("SELECT * FROM triage_batches WHERE id=%s FOR UPDATE", (batch_id,)).fetchone()
    if batch is None:
        raise DomainError(404, "Triage batch not found")
    existing = conn.execute(
        "SELECT count(*) AS count FROM box_triage_results WHERE batch_id=%s", (batch_id,)
    ).fetchone()["count"]
    if batch["status"] == "succeeded" and existing:
        return get_batch(conn, batch_id)

    conn.execute("UPDATE triage_batches SET status='running', error=NULL WHERE id=%s", (batch_id,))
    rule = rule_for_version(conn, batch["rule_version"])
    min_confidence = float(rule["min_confidence"])
    accessions = list(batch["accessions"])

    items = []
    for accession in accessions:
        assessment = latest_assessment(conn, accession)
        if assessment is None:
            calculated = calculate(conn, accession)
            assessment_id = calculated["assessment_id"]
            sides = calculated["sides"]
        else:
            assessment_id = assessment["id"]
            sides = assessment_detail(conn, accession, assessment_id)["sides"]
        verdict = adjudicate(sides, min_confidence=min_confidence)
        items.append({"accession": accession, "assessment_id": assessment_id, "verdict": verdict})

    allocation = allocate_routes(items, int(batch["review_capacity"]))

    # Replace any partial rows if a previous attempt died mid-batch.
    conn.execute("DELETE FROM box_triage_results WHERE batch_id=%s", (batch_id,))
    for item in items:
        accession = item["accession"]
        verdict = item["verdict"]
        route, slot = allocation[accession]
        conn.execute(
            "INSERT INTO box_triage_results "
            "(batch_id, accession, assessment_id, route, decision_code, reason, message, "
            "reason_codes, missing_sides, suggested_category, priority, risk_score, review_slot, "
            "capacity_deferred, rule_version) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (batch_id, accession, item["assessment_id"], route, verdict["decision_code"],
             verdict["reason"], verdict["message"],
             Jsonb(verdict["reason_codes"]),
             Jsonb(verdict["missing_sides"]),
             verdict["suggested_category"], verdict["priority"], verdict["risk_score"],
             slot, bool(verdict.get("capacity_deferred", False)), batch["rule_version"]),
        )

    conn.execute(
        "UPDATE triage_batches SET status='succeeded', completed_at=now(), error=NULL WHERE id=%s",
        (batch_id,),
    )
    return get_batch(conn, batch_id)


def review_result(conn, result_id: int, body: ReviewResolutionInput, actor: str) -> dict:
    row = conn.execute(
        "SELECT * FROM box_triage_results WHERE id=%s FOR UPDATE", (result_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "Triage result not found")
    if row["review_status"] != "pending":
        raise DomainError(409, "This triage result already has a review resolution")
    updated = conn.execute(
        "UPDATE box_triage_results SET review_status=%s, review_note=%s, reviewed_by=%s, "
        "reviewed_at=now() WHERE id=%s RETURNING *",
        (body.decision, body.note, actor, result_id),
    ).fetchone()
    return _result_dict(conn, updated)


def publish_rule_version(conn, body: RuleVersionInput, actor: str) -> dict:
    if conn.execute(
        "SELECT 1 FROM catalog_rule_versions WHERE version=%s", (body.version,)
    ).fetchone():
        raise DomainError(409, f"Rule version {body.version} already exists")
    conn.execute("UPDATE catalog_rule_versions SET active=false WHERE active=true")
    return conn.execute(
        "INSERT INTO catalog_rule_versions "
        "(version, min_confidence, review_capacity, conflict_policy, note, published_by, active) "
        "VALUES (%s,%s,%s,%s,%s,%s,true) RETURNING *",
        (body.version, body.min_confidence, body.review_capacity, body.conflict_policy,
         body.note, actor),
    ).fetchone()


def lane_conflict(conn, assessment_id: int) -> dict | None:
    """Return the two disagreeing recognizable lanes, or ``None``."""
    rows = conn.execute(
        "SELECT lane, category, matched_terms FROM catalog_assessment_sides WHERE assessment_id=%s",
        (assessment_id,),
    ).fetchall()
    by_lane = {row["lane"]: row for row in rows}
    zh = by_lane.get("zh")
    en = by_lane.get("en")
    if (
        zh is not None and en is not None
        and zh["matched_terms"] > 0 and en["matched_terms"] > 0
        and zh["category"] != en["category"]
    ):
        return {"zh": zh["category"], "en": en["category"]}
    return None


def cleared_review_exists(conn, assessment_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM box_triage_results WHERE assessment_id=%s AND review_status='cleared' LIMIT 1",
        (assessment_id,),
    ).fetchone() is not None


def ensure_proposal_lanes_allowed(conn, assessment: dict) -> None:
    """Enforce the hard rule: disagreeing lanes never enter pending signature directly."""
    conflict = lane_conflict(conn, assessment["id"])
    if conflict is None or cleared_review_exists(conn, assessment["id"]):
        return
    raise DomainError(
        409,
        "Bilingual lane categories disagree "
        f"(Chinese={conflict['zh']}, English={conflict['en']}); the box must be routed through "
        "batch review and cleared before a disposition proposal can be submitted",
    )
