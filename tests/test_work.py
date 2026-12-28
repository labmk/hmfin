"""The work strip's feed (`api/hm/work`, hmkit's hm-bar): the reading in progress as one bar, empty when idle."""
from conftest import auth

H = auth("anna")


def _doc(conn, n, state):
    conn.execute("INSERT INTO document (sha256, filename, mime, size, state, batch, added_by, via, added_at, updated_at) "
                 "VALUES (?, 'a.pdf', 'application/pdf', 1, ?, 1, 'anna', 'ui', 0, 0)", (f"w{n}", state))


def test_idle_is_an_empty_list(client):
    assert client.get("/api/hm/work", headers=H).json() == {"work": []}
    _doc(client.conn, 1, "proposed")   # a finished document alone is not work
    assert client.get("/api/hm/work", headers=H).json() == {"work": []}


def test_the_batch_starts_at_the_oldest_unread_document(client):
    for n, state in enumerate(["proposed", "reading", "proposed", "waiting"], 1):
        _doc(client.conn, n, state)
    # the proposed document before the first one still unread is older than the batch and stays out
    assert client.get("/api/hm/work", headers=H).json() == {
        "work": [{"label": "Reading documents", "done": 1, "total": 3, "href": "/_hmc/routing/activity"}]}
    de = client.get("/api/hm/work", headers={**H, "Accept-Language": "de"}).json()
    assert de["work"][0]["label"] == "Dokumente werden gelesen"


def test_work_needs_a_person(client):
    assert client.get("/api/hm/work").status_code == 401
