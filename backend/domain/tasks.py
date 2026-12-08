"""Run catalog assessments claimed by the shared durable worker."""
from core.errors import DomainError
from domain.assessments import calculate
from domain.triage import run_batch


def run(conn, kind, payload):
    if kind == "catalog_retention":
        return calculate(conn, payload["accession"])
    if kind == "catalog_triage":
        return run_batch(conn, payload["batch_id"])
    raise DomainError(422, "Unknown archive worker job")
