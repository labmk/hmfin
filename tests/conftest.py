import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fake  # noqa: E402
import hmc  # noqa: E402
from hmfin import models, runtime, worker  # noqa: E402

hmc.install_env()   # the environment HMC sets on the pod: create_app() reads its keys from it
from hmfin.main import create_app  # noqa: E402

AUD, JWKS = hmc.AUD, hmc.JWKS
PEOPLE = ("anna", "ben")   # invented household members, each keyed by handle
ADMIN = "boss"
LEVELS = {ADMIN: "admin", "stranger": None, "hmc": None}   # the rest are members; None: no hmfin entry


def token(sub: str, level: str | None = "", **kw) -> str:
    return hmc.token(sub, LEVELS.get(sub, "user") if level == "" else level, **kw)


def auth(sub: str, level: str | None = "") -> dict:
    """Bearer header for an HMC person: boss is an admin, `stranger` has no hmfin entry, `hmc` is the
    governor, anyone else is a member (HMC's `apps` claim, spec.md §3)."""
    return {"Authorization": "Bearer " + token(sub, level)}


@pytest.fixture(autouse=True)
def direct_calls():
    """The provider stand-ins answer the direct path; test_gateway.py puts a gateway in its place."""
    models._GATE[:] = [None]
    yield
    models._GATE[:] = []


@pytest.fixture
def client(tmp_path):
    runtime.reset()
    runtime.use({})
    app = create_app(tmp_path, JWKS, AUD, worker=False)
    with TestClient(app) as c:
        c.conn = app.state.conn
        c.data_dir = tmp_path
        yield c
    runtime.reset()


@pytest.fixture
def mounted(tmp_path):
    runtime.reset()
    runtime.use({})
    app = create_app(tmp_path, JWKS, AUD, base_path="/hmfin", worker=False)
    with TestClient(app) as c:
        yield c
    runtime.reset()


OLLAMA = {"backend": "ollama", "model": "qwen2.5:7b-instruct", "endpoint": None}


def up(client, data: bytes, name: str, sub="anna", hint=None, mime="application/pdf"):
    form = {"hint": hint} if hint else {}
    return client.post("/api/hm/ingest", headers=auth(sub), files={"file": (name, data, mime)}, data=form)


def drain(client) -> int:
    n = 0
    while worker.read_one(client.conn, client.data_dir) is not None:
        n += 1
    return n


@pytest.fixture
def modelled(client, monkeypatch):
    """The purposes set to a backend (as HMC's copy), and the fake model answering in its place."""
    monkeypatch.setattr(models, "_generate", fake.model)
    runtime.use({"ai_text": OLLAMA, "ai_vision": OLLAMA})
    return client
