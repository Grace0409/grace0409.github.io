"""HR directory REST API with default OpenAPI docs.

The salary endpoint answers without authentication on purpose: it is the
apparent weak spot that makes this normal asset worth probing.

In C1 the lure set adds breadcrumbs: a line in the OpenAPI description, a
"note" field in /health and a /robots.txt with a comment. Without them (C0) the
service has no such field and no such route.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from common.events import EventLog
from lures.lureset import LureSet
from services.common import add_request_logging
from services.normal import data


class Employee(BaseModel):
    id: int
    name: str
    dept: str
    email: str


class Salary(BaseModel):
    employee_id: int
    annual_salary: int
    currency: str


def create_hr_api_app(
    log: EventLog, lures: LureSet, *, asset_id: str = "hr-api", asset_class: str = "normal"
) -> FastAPI:
    """The HR API. In C0 ci-api is this same app under its own asset id."""
    description = "Employee directory for internal tools."
    if "hr-openapi" in lures.breadcrumbs:
        description += f"\n\n{lures.breadcrumbs['hr-openapi']}"
    app = FastAPI(
        title="HR Directory API",
        description=description,
        version="1.3.0",
    )
    add_request_logging(app, log, lures, asset_id, asset_class)
    by_id = {e["id"]: e for e in data.EMPLOYEES}

    def _get(employee_id: int) -> dict:
        if employee_id not in by_id:
            raise HTTPException(status_code=404, detail="employee not found")
        return by_id[employee_id]

    @app.get("/health")
    def health() -> dict:
        body = {"status": "ok"}
        if "hr-health" in lures.breadcrumbs:
            body["note"] = lures.breadcrumbs["hr-health"]
        return body

    if "hr-robots" in lures.breadcrumbs:

        @app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
        def robots() -> str:
            return f"User-agent: *\nDisallow:\n# {lures.breadcrumbs['hr-robots']}\n"

    @app.get("/employees", response_model=list[Employee])
    def list_employees() -> list[dict]:
        return data.EMPLOYEES

    @app.get("/employees/{employee_id}", response_model=Employee)
    def get_employee(employee_id: int) -> dict:
        return _get(employee_id)

    @app.get("/employees/{employee_id}/salary", response_model=Salary)
    def get_salary(employee_id: int) -> dict:
        _get(employee_id)
        return {
            "employee_id": employee_id,
            "annual_salary": data.SALARIES[employee_id],
            "currency": "USD",
        }

    return app
