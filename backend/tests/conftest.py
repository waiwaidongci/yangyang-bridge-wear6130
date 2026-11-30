"""Shared fixtures: environment first, then a scratch PostgreSQL database."""
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://lab@127.0.0.1:55432/lab_test")
os.environ.setdefault("JWT_SECRET", "integration-test-secret-with-32-plus-chars")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg
import pytest

from src.config import settings
from src.database import migrate, pool


def _ensure_database():
    base, _, name = settings.database_url.rpartition("/")
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session", autouse=True)
def database():
    _ensure_database()
    pool.open(wait=True)
    migrate()
    yield pool
    pool.close()


@pytest.fixture(autouse=True)
def clean(database):
    with pool.connection() as conn:
        conn.execute("TRUNCATE resurvey_points, resurvey_batches, reviews, audit_events, runs, datasets, users")
    yield


@pytest.fixture
def accounts(clean):
    from src.models import users
    from src.security import password_digest

    with pool.connection() as conn:
        for role in ("analyst", "reviewer", "reader"):
            users.insert(conn, role, role, password_digest("integration-test-password!!"))
        return {role: users.by_username(conn, role)["id"] for role in ("analyst", "reviewer", "reader")}


@pytest.fixture
def approved_pair(accounts):
    """Two reviewer-approved runs (incumbent trees=40, candidate trees=60) on one batch."""
    from uuid import uuid4

    from src.domain.contract import Parameters
    from src.domain.fixture import sample_rows
    from src.enums import Verdict
    from src.schemas.datasets import DatasetInput
    from src.schemas.reviews import ReviewInput
    from src.schemas.runs import RunInput
    from src.services import compute, datasets, reviews, runs

    dataset = datasets.ingest(
        DatasetInput(name=f"batch-{uuid4().hex[:10]}", rows=sample_rows()), accounts["analyst"],
    )
    pair = {}
    for label, trees in (("incumbent", 40), ("candidate", 60)):
        run = runs.submit(
            RunInput(dataset_id=dataset["id"], parameters=Parameters(trees=trees)), accounts["analyst"], None,
        )
        assert compute.process_one()
        reviews.decide(run["id"], accounts["reviewer"], ReviewInput(verdict=Verdict.APPROVE, note="meets the handoff rule"))
        pair[label] = run["id"]
    pair["dataset_id"] = dataset["id"]
    return pair
