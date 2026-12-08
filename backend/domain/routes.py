"""Assemble the archive accession, catalog, hold, triage and disposition desks."""
from fastapi import APIRouter

from domain import catalog_routes, disposition_routes, hold_routes, inventory_routes, triage_routes

router = APIRouter()
for section in (inventory_routes, catalog_routes, hold_routes, disposition_routes, triage_routes):
    router.include_router(section.router)
