"""HTTP surface for bilingual batch adjudication and rule versions."""
from fastapi import APIRouter, Depends, Query

from core.access import allow
from core.db import transaction
from domain import triage
from domain.triage import (
    ReviewResolutionInput,
    RuleVersionInput,
    TriageBatchInput,
    publish_rule_version,
    review_result,
)

router = APIRouter(tags=["Bilingual triage"])


@router.get("/catalog/policy")
def catalog_policy(_actor=Depends(allow())):
    with transaction() as conn:
        rule = triage.active_rule(conn)
        versions = conn.execute(
            "SELECT version, active, published_at FROM catalog_rule_versions ORDER BY published_at DESC, version DESC LIMIT 10"
        ).fetchall()
        return {
            "rule_version": rule["version"],
            "min_confidence": rule["min_confidence"],
            "review_capacity": rule["review_capacity"],
            "conflict_policy": rule["conflict_policy"],
            "lanes": ["zh", "en"],
            "routes": ["proposal_ready", "manual_review", "review_waiting"],
            "versions": versions,
        }


@router.post("/catalog/rules/versions", status_code=201)
def publish_rules(body: RuleVersionInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return publish_rule_version(conn, body, actor["username"])


@router.post("/catalog/triage-batches", status_code=202)
@router.post("/catalog/triage", status_code=202)
def create_triage_batch(body: TriageBatchInput, actor=Depends(allow("operator", "admin"))):
    """Enqueue a whole-batch adjudication and also settle it inline.

    The response carries the per-box results immediately; the queued
    ``catalog_triage`` job remains the durable worker path and is idempotent
    when it reaches a batch that already has its results.
    """
    with transaction() as conn:
        created = triage.create_batch(conn, body, actor["username"])
        settled = triage.run_batch(conn, created["batch_id"])
        return {**settled, "batch_id": settled["id"], "job": created["job"]}


@router.get("/catalog/triage-batches")
def list_triage_batches(limit: int = Query(30, ge=1, le=100), _actor=Depends(allow())):
    with transaction() as conn:
        return triage.list_batches(conn, limit)


@router.get("/catalog/triage-batches/{batch_id}")
@router.get("/catalog/triage/{batch_id}")
def triage_batch_detail(batch_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return triage.get_batch(conn, batch_id)


@router.get("/boxes/{accession}/triage")
def box_triage_detail(accession: str, _actor=Depends(allow())):
    with transaction() as conn:
        return triage.latest_result_for_box(conn, accession)


@router.post("/catalog/triage-results/{result_id}/review")
def resolve_triage_review(
    result_id: int,
    body: ReviewResolutionInput,
    actor=Depends(allow("operator", "admin")),
):
    with transaction() as conn:
        return review_result(conn, result_id, body, actor["username"])
