"""HTTP-level checks: roles, validation and the happy path through the API."""
import pytest
from fastapi.testclient import TestClient

import src.routes.resurveys as resurvey_routes
from src.app import app
from src.security import issue_token


@pytest.fixture
def client(monkeypatch):
    class PoolStub:
        def open(self, *args, **kwargs):
            pass

        def close(self):
            pass

    # The shared pool is managed by the session fixture; the app lifespan must not close it.
    monkeypatch.setattr("src.lifecycle.pool", PoolStub())
    monkeypatch.setattr(resurvey_routes, "write_allowed", lambda *args, **kwargs: True)
    with TestClient(app) as test_client:
        yield test_client


def auth(user_id):
    return {"Authorization": f"Bearer {issue_token(str(user_id))}"}


def test_resurvey_api_happy_path(client, approved_pair, accounts):
    payload = {
        "incumbent_run_id": str(approved_pair["incumbent"]),
        "candidate_run_id": str(approved_pair["candidate"]),
        "quota": 22, "seed": 11,
    }
    assert client.get("/api/resurveys").status_code == 401
    assert client.post("/api/resurveys", json=payload, headers=auth(accounts["reader"])).status_code == 403

    created = client.post("/api/resurveys", json=payload, headers=auth(accounts["analyst"]))
    assert created.status_code == 201
    batch = created.json()
    assert batch["state"] == "open" and batch["frame_size"] == 45
    assert batch["strata"]["flagged"]["selected"] == 19

    same_run = client.post(
        "/api/resurveys",
        json={**payload, "candidate_run_id": payload["incumbent_run_id"]},
        headers=auth(accounts["analyst"]),
    )
    assert same_run.status_code == 422

    listed = client.get("/api/resurveys", headers=auth(accounts["reader"]))
    assert listed.status_code == 200 and listed.json()[0]["id"] == batch["id"]

    page = client.get(f"/api/resurveys/{batch['id']}/points", params={"limit": 100}, headers=auth(accounts["reader"]))
    assert page.status_code == 200
    assert page.json()["total"] == 45
    selected = [item for item in page.json()["items"] if item["selected"]]
    assert len(selected) == 22

    body = {
        "measurements": [
            {"point_id": item["point_id"], "measured_wear_mm": item["candidate_prediction_mm"]}
            for item in reversed(selected)
        ]
    }
    done = client.post(f"/api/resurveys/{batch['id']}/receipts", json=body, headers=auth(accounts["analyst"]))
    assert done.status_code == 200
    assert done.json()["state"] == "assessed"
    assert done.json()["result"]["outcome"] == "adopt"
    assert done.json()["result"]["field_mae_candidate"] == 0.0

    detail = client.get(f"/api/resurveys/{batch['id']}", headers=auth(accounts["reader"]))
    assert detail.status_code == 200
    assert detail.json()["state"] == "assessed"
    assert detail.json()["result"]["outcome"] == "adopt"


def test_openapi_lists_resurvey_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/resurveys" in paths
    assert "/api/resurveys/{batch_id}/receipts" in paths
