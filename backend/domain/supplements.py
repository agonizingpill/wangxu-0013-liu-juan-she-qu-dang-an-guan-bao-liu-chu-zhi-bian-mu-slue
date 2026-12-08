"""Record late-arriving supplement documents for a box.

A supplement is an intake record (for example the English transfer sheet handed
over after the Chinese summary).  It is only an input to *future* assessments:
recording it never updates or backfills an earlier assessment's lanes.
"""
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

from domain.accessions import box

SupplementText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1600)
]
SourceRef = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=96)]


class SupplementInput(BaseModel):
    text: SupplementText
    source_ref: SourceRef
    lane: Literal["auto", "zh", "en"] = "auto"


def add_supplement(conn, accession, body: SupplementInput, actor: str):
    box(conn, accession)
    return conn.execute(
        "INSERT INTO box_supplements (accession, lane, text, source_ref, recorded_by) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (accession, body.lane, body.text, body.source_ref, actor),
    ).fetchone()


def list_supplements(conn, accession):
    box(conn, accession)
    rows = conn.execute(
        "SELECT * FROM box_supplements WHERE accession=%s ORDER BY id",
        (accession,),
    ).fetchall()
    return {"accession": accession, "supplements": rows}
