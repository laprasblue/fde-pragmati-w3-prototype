import json
import os
import sys
from pathlib import Path

os.environ.setdefault("SIM_LLM_LATENCY_MS", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import worker  # noqa: E402
from app.config import QUEUE_KEY  # noqa: E402
from app.main import app  # noqa: E402
from app.ports import llm  # noqa: E402
from seed import seed  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def fresh_db():
    llm.r().flushdb()
    seed.main()
    yield


@pytest.fixture(scope="session")
def client():
    return TestClient(app)


def as_(user):
    return {"X-Actor-Id": user}


def drain():
    """Run the worker inline until the queue is empty (tests are deterministic)."""
    n = 0
    while True:
        item = llm.r().rpop(QUEUE_KEY)
        if not item:
            return n
        worker.process_item(json.loads(item))
        n += 1
