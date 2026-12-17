import os
import secrets
import sys
from pathlib import Path

TEST_ROOT = Path(__file__).resolve().parent / ".runtime"
TEST_ROOT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
isolated_mysql = os.environ.get('RUN_ISOLATED_MYSQL_TEST') == 'true'
os.environ["MINUTESTRACE_DATABASE_URL"] = (
    'mysql+pymysql://root@127.0.0.1:13316/minutes_audit' if isolated_mysql
    else f"sqlite:///{(TEST_ROOT / 'test.db').as_posix()}"
)
os.environ["MINUTESTRACE_STORAGE_DIR"] = str(TEST_ROOT / "uploads")
# A fresh signing key per run.  A fixed key written in the repository is a
# key in every clone of the repository, and the secret scanner treats such a
# literal as a leaked credential.
os.environ["MINUTESTRACE_JWT_SECRET"] = secrets.token_hex(32)
os.environ["MINUTESTRACE_LLM_API_KEY"] = ""
os.environ["MINUTESTRACE_DEMO_PASSWORD"] = "demo123456"

import pytest
from fastapi.testclient import TestClient

from app.database import Base, engine
from app.main import app


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(bind=engine)
    yield


@pytest.fixture
def client():
    with TestClient(app) as value:
        yield value


@pytest.fixture
def auth(client: TestClient) -> dict[str, str]:
    response = client.post("/auth/login", json={"username": "demo", "password": "demo123456"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}
