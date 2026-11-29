import os

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PROJECT_ID", "hexin-test")
os.environ.setdefault("JWT_SECRET", "x" * 48)
os.environ.setdefault("SEED_DEMO", "false")

from main import app  # noqa: E402

ROUTE_PATHS = {
    "/performances/{code}/route-trials",
    "/route-trials/{trial_id}",
    "/route-trials/{trial_id}/adopt",
}


def test_route_trial_paths_are_registered():
    schema = app.openapi()
    assert ROUTE_PATHS.issubset(schema["paths"].keys())


def test_route_writes_require_auth_and_input_models():
    schema = app.openapi()
    request = schema["paths"]["/performances/{code}/route-trials"]["post"]
    assert request["security"] == [{"HTTPBearer": []}]
    ref = request["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.rsplit("/", 1)[-1] == "OpenRouteTrial"

    adopt = schema["paths"]["/route-trials/{trial_id}/adopt"]["post"]
    assert adopt["security"] == [{"HTTPBearer": []}]
    ref = adopt["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.rsplit("/", 1)[-1] == "AdoptRouteTrial"


def test_open_route_model_bounds_and_shape():
    schema = app.openapi()
    model = schema["components"]["schemas"]["OpenRouteTrial"]
    assert set(model["properties"]) == {
        "cue_code", "panels", "crew", "crossing_m", "hold_seconds", "reason",
    }
    assert set(model["required"]) == {"cue_code", "panels", "crew", "crossing_m", "hold_seconds"}
