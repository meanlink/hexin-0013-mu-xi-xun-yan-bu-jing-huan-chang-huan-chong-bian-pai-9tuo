from uuid import UUID

from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.jobs import enqueue
from domain import route_repo
from domain.route_inputs import AdoptRouteTrial, OpenRouteTrial
from domain.route_service import adopt_trial, open_trial, trial_list, trial_view
from domain.tasks import ESTIMATE_ROUTE_TRIAL

router = APIRouter(tags=["备选走法"])


@router.get("/performances/{code}/route-trials", dependencies=[Depends(allow("admin", "operator", "viewer"))])
def performance_route_trials(code: str):
    with transaction() as conn:
        return trial_list(conn, code)


@router.post("/performances/{code}/route-trials", dependencies=[Depends(allow("admin", "operator"))], status_code=202)
def request_route_trial(code: str, request: OpenRouteTrial):
    with transaction() as conn:
        trial = open_trial(conn, code, request)
        job = enqueue(conn, ESTIMATE_ROUTE_TRIAL, {"trial_id": str(trial["trial_id"])})
        return {"trial": trial_view(conn, trial), "job": job}


@router.get("/route-trials/{trial_id}", dependencies=[Depends(allow("admin", "operator", "viewer"))])
def route_trial_detail(trial_id: UUID):
    with transaction() as conn:
        return trial_view(conn, route_repo.get_trial(conn, trial_id))


@router.post("/route-trials/{trial_id}/adopt")
def adopt_route_trial(trial_id: UUID, request: AdoptRouteTrial, actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return adopt_trial(conn, trial_id, actor["username"], request.reason)
