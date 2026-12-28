"""A routed news topic (hm-news/1, contract 2.6) is filed in the watch list: keyed on its topic, the
newest `published` wins, an invalid carrier is refused, and it is never a document or a model call."""
import json
import sys
from pathlib import Path

import pytest
from conftest import auth, up

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract  # noqa: E402
from hmfin import news  # noqa: E402

CARRIER = json.loads((Path(__file__).parent / "fixtures" / "hm-news-regulation.json").read_text())
TYPE = "application/vnd.hm.news+json"
H = auth("anna")


def send(client, doc, sub="anna"):
    body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    return up(client, body, "topic.json", sub=sub, mime=TYPE)


def notes(client):
    return client.conn.execute("SELECT * FROM watch_note").fetchall()


def test_news_ingest_files_the_topic_as_a_note(client):
    r = send(client, CARRIER)
    assert r.status_code == 201 and r.json()["duplicate"] is False
    assert r.json()["from"]["label"] == CARRIER["headline"]
    (n,) = notes(client)
    assert (n["topic"], n["kind"], n["headline"], n["published"], n["machine_written"]) == (
        CARRIER["topic"], "regulation", CARRIER["headline"], CARRIER["published"], 1)
    assert json.loads(n["sources"]) == CARRIER["sources"]
    # a note to read: no document, no proposal, no model reading queued
    assert client.conn.execute("SELECT count(*) FROM document").fetchone()[0] == 0
    assert client.conn.execute("SELECT count(*) FROM proposal").fetchone()[0] == 0
    # HMC resolves the item it was told about
    uri = r.json()["from"]["uri"]
    got = client.get("/api/hm/resolve", params={"uri": uri}, headers=H).json()
    assert got["label"] == CARRIER["headline"] and got["kind"] == "watch"


def test_news_ingest_newer_replaces_older_and_equal_is_a_no_op(client):
    first = send(client, CARRIER).json()["from"]["uri"]
    again = send(client, CARRIER)   # the same digest, a retry
    assert again.status_code == 200 and again.json()["duplicate"] is True and again.json()["from"]["uri"] == first
    older = send(client, {**CARRIER, "published": CARRIER["published"] - 1, "headline": "An older digest"})
    assert older.status_code == 200 and older.json()["duplicate"] is True
    assert [n["headline"] for n in notes(client)] == [CARRIER["headline"]]
    newer = send(client, {**CARRIER, "published": CARRIER["published"] + 60, "headline": "A newer digest",
                          "machine_written": False, "sources": CARRIER["sources"][:1]})
    assert newer.status_code == 201 and newer.json()["from"]["uri"] == first   # replaced, not duplicated
    (n,) = notes(client)
    assert (n["headline"], n["published"], n["machine_written"]) == ("A newer digest", CARRIER["published"] + 60, 0)
    assert len(json.loads(n["sources"])) == 1
    other = send(client, {**CARRIER, "topic": "hm://hmnews/topic/43"})
    assert other.status_code == 201 and len(notes(client)) == 2


@pytest.mark.parametrize("bad", [
    {**CARRIER, "schema": "hm-news/2"},
    {**CARRIER, "topic": "not a uri"},
    {**CARRIER, "headline": ""},
    {**CARRIER, "published": "yesterday"},
    {**CARRIER, "machine_written": "yes"},
    {**CARRIER, "sources": []},
    {**CARRIER, "sources": [{"title": "t", "url": "ftp://example.org/x", "feed": "f"}]},
    {**CARRIER, "summary": "x" * 1201},
])
def test_news_ingest_refuses_an_invalid_carrier_and_stores_nothing(client, bad):
    assert hmcontract.news_errors(bad)   # the kit refuses it too
    r = send(client, bad)
    assert r.status_code == 400 and r.json()["error"] == "invalid"
    assert not notes(client)


def test_news_ingest_refuses_a_file_that_is_not_json_or_too_big(client):
    assert send(client, b"\xff\xfe not json").status_code == 400
    assert send(client, json.dumps({**CARRIER, "summary": "x" * (news.MAX_BYTES)}).encode()).status_code == 400
    assert not notes(client)


def test_news_ingest_check_agrees_with_the_kit(client):
    cases = [CARRIER, {**CARRIER, "kind": "Bad Kind"}, {**CARRIER, "language": "eng"}, {**CARRIER, "where": None},
             {**CARRIER, "who": ["a"] * 6}, {**CARRIER, "facts": ["a"] * 7}, {**CARRIER, "published": -1},
             {**CARRIER, "sources": [{"title": "t", "url": "https://e.org/x"}]},
             {**CARRIER, "sources": [{"title": "t", "url": "https://e.org/x", "feed": "f"}] * 21},
             {**CARRIER, "extra": "ignored"}, [], "text"]
    for c in cases:
        assert bool(news.errors_of(c)) == bool(hmcontract.news_errors(c)), c


def test_news_ingest_is_named_in_the_contract_document(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert TYPE in doc["ingest"]["accepts"] and "application/pdf" in doc["ingest"]["accepts"]
    assert "watch" in doc["entities"] and not hmcontract.routing_doc_errors(doc)


def test_news_ingest_the_budget_page_shows_the_note(client):
    assert 'id="watch"' not in client.get("/", headers=H).text   # nothing routed, no card
    send(client, CARRIER)
    send(client, {**CARRIER, "topic": "hm://hmnews/topic/43", "published": CARRIER["published"] + 5,
                  "headline": "Second invented topic", "machine_written": False})
    html = client.get("/", headers=H).text
    assert 'id="watch"' in html and CARRIER["headline"] in html and 'href="https://example.net/households"' in html
    assert html.index("Second invented topic") < html.index(CARRIER["headline"])   # newest first
    assert html.count("written by a model") == 1   # only the machine-written note says so
    assert "Draft form circulated" in html and "Example Gazette" in html


def test_news_ingest_note_text_is_escaped(client):
    send(client, {**CARRIER, "headline": "<script>alert(1)</script>"})
    assert "<script>alert(1)" not in client.get("/", headers=H).text


def test_news_ingest_undo_removes_the_note(client):
    uri = send(client, CARRIER).json()["from"]["uri"]
    assert client.delete("/api/hm/resolve", params={"uri": uri}, headers=H).status_code == 204
    assert not notes(client)
    assert client.get("/api/hm/resolve", params={"uri": uri}, headers=H).status_code == 404
