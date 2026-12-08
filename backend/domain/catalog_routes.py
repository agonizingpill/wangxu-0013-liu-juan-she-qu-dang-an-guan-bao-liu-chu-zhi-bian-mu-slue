"""Expose verified-example intake and asynchronous retention suggestions."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.assessments import assessment_detail as get_assessment_detail
from domain.assessments import queue_assessment
from domain.supplements import SupplementInput, add_supplement, list_supplements
from domain.training_register import ExampleInput, add_example, coverage

router = APIRouter(tags=["Catalog modeling"])


@router.get("/catalog/coverage")
def training_coverage(_actor=Depends(allow())):
    with transaction() as conn:
        return {"verified_examples": coverage(conn)}


@router.post("/catalog/examples", status_code=201)
def verify_example(body: ExampleInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return add_example(conn, body, actor["username"])


@router.post("/boxes/{accession}/assessments", status_code=202)
def enqueue_assessment(accession: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return {"job": queue_assessment(conn, accession)}


@router.get("/boxes/{accession}/assessments/{assessment_id}")
def assessment_detail(accession: str, assessment_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return get_assessment_detail(conn, accession, assessment_id)


@router.post("/boxes/{accession}/supplements", status_code=201)
def record_supplement(accession: str, body: SupplementInput, actor=Depends(allow("operator", "admin"))):
    """Record a late supplement; existing assessments keep their original lanes."""
    with transaction() as conn:
        return add_supplement(conn, accession, body, actor["username"])


@router.get("/boxes/{accession}/supplements")
def supplements_detail(accession: str, _actor=Depends(allow())):
    with transaction() as conn:
        return list_supplements(conn, accession)
