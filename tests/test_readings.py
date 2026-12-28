"""An outside agent reads documents in place of a model (contract 2.32 `readings`): the same checks and
acceptance, and no document is ever sent to a model as well."""
import base64
import json
import io
import time

import fake
import pytest
from PIL import Image
from conftest import OLLAMA, auth, drain, up
from hmfin import models, reader, readings, runtime, worker
from test_ladder import reading

GOV, H, URL = auth("hmc"), auth("anna"), "/api/hm/readings"


class Paid:
    """HMC's gateway, counting the calls a household would pay for."""
    def __init__(self):
        self.calls = 0

    def run(self, purpose, input, job, rung="basic"):
        self.calls += 1
        return {"output": json.dumps(reading(90)), "model": "anthropic/big", "usage": {"in": 1, "out": 1}, "rung": rung,
                "next": "best", "attempts": [{"rung": rung, "model": "anthropic/big", "outcome": "ok", "why": ""}]}


@pytest.fixture
def paid(client):
    gate = Paid()
    models._GATE[:] = [gate]
    use(client, "agent")
    return gate


def use(client, who):
    runtime.use({"ai_text": OLLAMA, "ai_vision": OLLAMA, "read_by": who})


def pdf(closing="90.00", n=0):
    return fake._pdf(["Musterbank AG  Kontoauszug", f"IBAN {fake.IBAN}", "Zeitraum 01.11.2026 - 30.11.2026",
                      "Anfangssaldo: 100.00 EUR", f"Endsaldo: {closing} EUR", "05.11.2026 Kiosk -10.00", f"Blatt {n}",
                      "Bitte pruefen Sie die Buchungen und melden Sie Einwaende unverzueglich."])


def act(client, what, did=1, **body):
    return client.post(f"{URL}/{did}/{what}", headers=GOV, json=body)


def doc(client, did=1):
    return client.get(f"/api/documents/{did}", headers=H).json()


def test_only_the_governor_gets_in(client, paid):
    up(client, pdf(), "a.pdf")
    for path in ("", "/instructions"):
        assert client.get(URL + path).status_code == 401
        assert client.get(URL + path, headers=auth("boss")).status_code == 403
    for what in ("take", "submit", "release"):
        assert client.post(f"{URL}/1/{what}", json={}).status_code == 401
        assert client.post(f"{URL}/1/{what}", json={}, headers=auth("boss")).status_code == 403


def test_a_held_document_is_read_by_the_agent_alone(client, paid):
    up(client, pdf(), "a.pdf")
    assert drain(client) == 0 and doc(client)["state"] == "waiting"
    assert client.get("/api/hm/work", headers=H).json()["work"][0]["label"] == "Waiting for an agent to read"
    got = client.get(URL, headers=GOV).json()
    assert got == {"hold": True, "waiting": 1, "items": [
        {"id": "1", "name": "a.pdf", "mime": "application/pdf", "state": "waiting", "taken": False}]}
    assert '"kind": one of "statement"' in client.get(URL + "/instructions", headers=GOV).json()["text"]
    t = act(client, "take").json()
    assert t["as"] == "text" and t["parts"] == 1 and "Endsaldo: 90.00" in t["text"]
    r = act(client, "submit", lease=t["lease"], reading=reading(90), model="claude-sonnet-5-5").json()
    assert r["state"] == "accepted" and not r["again"] and all(c["ok"] for c in r["checks"])
    d = doc(client)
    assert d["accepted_by"] == "auto" and d["proposal"]["model"] == "agent/claude-sonnet-5-5"
    # done is done: not offered, not taken, not submitted twice, not queued by a restart or by turning the hold off
    assert client.get(URL, headers=GOV).json()["items"] == []
    assert act(client, "take").status_code == 409
    assert act(client, "submit", lease=t["lease"], reading=reading(90)).status_code == 409
    use(client, "model")
    assert drain(client) == 0 and up(client, pdf(), "again.pdf").json()["duplicate"] is True
    assert drain(client) == 0 and paid.calls == 0


def test_a_start_waits_for_the_settings_before_it_pays(client, paid):
    up(client, pdf(), "a.pdf")
    runtime.STATE.version = None   # as after a restart, before HMC answered
    use_ = runtime.STATE.settings
    runtime.STATE.settings = {}
    assert drain(client) == 0 and doc(client)["state"] == "waiting"
    runtime.STATE.version, runtime.STATE.settings = "1", use_
    assert drain(client) == 0 and paid.calls == 0


def test_a_lease_keeps_the_queue_off_without_the_hold(client, paid):
    up(client, pdf(), "a.pdf")
    lease = act(client, "take").json()["lease"]
    use(client, "model")
    assert drain(client) == 0 and paid.calls == 0
    assert act(client, "take").status_code == 409   # one reader
    w = worker.Worker(client.data_dir / "hmfin.db", client.data_dir)   # a restart
    w.start(); time.sleep(0.3); w.stop()
    assert paid.calls == 0 and doc(client)["state"] == "waiting"
    assert act(client, "release", lease=lease).status_code == 204
    assert drain(client) == 1 and paid.calls == 1


def test_an_ended_lease_frees_the_document_and_refuses_the_late_reading(client, paid):
    up(client, pdf(), "a.pdf")
    lease = act(client, "take").json()["lease"]
    client.conn.execute("UPDATE reading_lease SET until = 1")
    assert act(client, "submit", lease=lease, reading=reading(90)).status_code == 409
    assert drain(client) == 0   # still held for an agent
    other = act(client, "take").json()["lease"]
    assert other != lease and act(client, "release", lease=lease).status_code == 409


def test_a_misread_statement_goes_back_to_the_agent_and_never_climbs(client, paid):
    up(client, pdf(), "a.pdf")
    lease = act(client, "take").json()["lease"]
    r = act(client, "submit", lease=lease, reading=reading(150)).json()   # a closing the text does not print
    assert r["state"] == "proposed" and r["again"] and [c["name"] for c in r["checks"] if not c["ok"]] == ["balance"]
    use(client, "model")
    assert drain(client) == 0 and paid.calls == 0
    r = act(client, "submit", lease=lease, reading=reading(90)).json()
    assert r["state"] == "accepted" and not r["again"] and paid.calls == 0


def test_a_person_who_decided_first_wins(client, paid):
    up(client, pdf(), "a.pdf")
    lease = act(client, "take").json()["lease"]
    act(client, "submit", lease=lease, reading=reading(150))
    assert client.post("/documents/1/discard", headers=H, follow_redirects=False).status_code == 303
    assert act(client, "submit", lease=lease, reading=reading(90)).status_code == 409
    assert doc(client)["state"] == "discarded"


def test_a_document_no_model_could_read_is_offered(client, paid):
    use(client, "model")
    models._GATE[:] = [None]
    up(client, pdf(), "a.pdf")
    drain(client)
    assert doc(client)["state"] == "failed"
    assert client.get(URL, headers=GOV).json()["items"][0]["state"] == "failed"
    lease = act(client, "take").json()["lease"]
    assert act(client, "submit", lease=lease, reading=reading(90)).json()["state"] == "accepted"


def test_a_bank_export_is_parsed_under_the_hold(client, paid):
    up(client, pdf(), "a.pdf")
    up(client, fake.camt(2026, 1), "a.xml", mime="application/xml")
    up(client, fake.mt940(2026, 2), "a.sta", mime="text/plain")
    assert [i["id"] for i in client.get(URL, headers=GOV).json()["items"]] == ["1"]
    assert act(client, "take", 2).status_code == 409
    assert drain(client) == 2 and doc(client, 1)["state"] == "waiting" and paid.calls == 0


def test_a_reading_out_of_shape_keeps_the_lease(client, paid):
    up(client, pdf(), "a.pdf")
    lease = act(client, "take").json()["lease"]
    for bad in (None, [], "x", {}, {"kind": "novel"}):
        assert act(client, "submit", lease=lease, reading=bad).status_code == 400, bad
    assert doc(client)["state"] == "waiting"
    assert act(client, "submit", lease=lease, reading=reading(90)).status_code == 200
    for bad in ({"as": "words"}, {"part": 0}, {"part": True}):
        assert act(client, "take", **bad).status_code == 400
    assert act(client, "take", 99).status_code == 404


def test_not_finance_is_discarded_but_never_after_a_finance_reading(client, paid):
    up(client, pdf(), "a.pdf")
    up(client, pdf(n=2), "b.pdf")
    lease = act(client, "take").json()["lease"]
    assert act(client, "submit", lease=lease, reading={"kind": "not_finance"}).json()["state"] == "discarded"
    lease = act(client, "take", 2).json()["lease"]
    act(client, "submit", 2, lease=lease, reading=reading(150))
    assert act(client, "submit", 2, lease=lease, reading={"kind": "not_finance"}).status_code == 409
    assert doc(client, 2)["state"] == "proposed"


def test_pages_and_parts(client, paid):
    out = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(out, "PNG")
    up(client, out.getvalue(), "scan.png", mime="image/png")
    t = act(client, "take").json()
    assert t["as"] == "pages" and (t["part"], t["parts"]) == (1, 1) and "text" not in t
    assert Image.open(io.BytesIO(base64.b64decode(t["images"][0]["data"]))).format == "JPEG"
    assert act(client, "take", lease=t["lease"], part=2).status_code == 400
    long = "".join(f"{i:05d} Zeile mit Text\n" for i in range(4000))
    up(client, long.encode(), "long.txt", mime="text/plain")
    t = act(client, "take", 2).json()
    text = "".join(act(client, "take", 2, lease=t["lease"], part=n + 1).json()["text"] for n in range(t["parts"]))
    assert text == long and t["parts"] > 1   # all of it, past what a model call is given
    assert reader.slices("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]


def test_a_take_that_shows_nothing_leaves_no_lease(client, paid):
    up(client, pdf(), "a.pdf")
    assert act(client, "take", part=9).status_code == 400
    assert client.conn.execute("SELECT COUNT(*) FROM reading_lease").fetchone()[0] == 0


def test_the_list_matches_the_contract(client, paid):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
    import hmcontract
    up(client, pdf(), "a.pdf", hint="statement")
    assert hmcontract.readings_errors(client.get(URL, headers=GOV).json()) == []


def hand(client, data, name="a.pdf", person="anna", who=GOV, mime="application/octet-stream"):
    return client.post(f"{URL}/hand", params={"name": name, "person": person}, content=data,
                       headers={**who, "Content-Type": mime})


def test_a_document_handed_in_is_never_paid_for(client, paid):
    """With the AI models set: neither the queue, an ended lease, a release nor a restart sends it to one."""
    use(client, "model")
    got = hand(client, pdf())
    body = got.json()
    assert got.status_code == 201 and body["state"] == "waiting" and not body["duplicate"]
    assert drain(client) == 0
    assert client.get("/api/hm/work", headers=H).json()["work"][0]["label"] == "Waiting for an agent to read"
    client.conn.execute("UPDATE reading_lease SET until = 1")
    assert drain(client) == 0 and doc(client)["state"] == "waiting"
    lease = act(client, "take").json()["lease"]
    assert act(client, "release", lease=lease).status_code == 204
    assert drain(client) == 0
    lease = act(client, "take").json()["lease"]
    assert act(client, "submit", lease=lease, reading=reading(90), model="m").json()["state"] == "accepted"
    assert paid.calls == 0 and doc(client)["added_by"] == "anna"


def test_the_same_file_again_is_not_read_again(client, paid):
    use(client, "model")
    first = hand(client, pdf()).json()
    again = hand(client, pdf(), "copy.pdf")
    assert again.status_code == 200 and again.json()["duplicate"] and "lease" not in again.json()
    act(client, "submit", lease=first["lease"], reading=reading(90))
    again = hand(client, pdf()).json()
    assert (again["state"], again["duplicate"], "lease" in again) == ("accepted", True, False)
    assert client.post("/api/hm/ingest", headers=H, files={"file": ("b.pdf", pdf(), "application/pdf")}).json()["duplicate"]
    assert drain(client) == 0 and paid.calls == 0


def test_a_waiting_document_handed_in_goes_to_the_agent(client, paid):
    up(client, pdf(), "a.pdf")
    got = hand(client, pdf()).json()
    assert got["duplicate"] and got["lease"]
    use(client, "model")
    client.conn.execute("DELETE FROM reading_lease")
    assert drain(client) == 0 and paid.calls == 0


def test_a_bank_export_handed_in_is_parsed(client, paid):
    csv = "Buchung;Valuta;Text;Betrag;Saldo\n05.11.2026;05.11.2026;Kiosk;-10,00;90,00\n".encode()
    from hmfin import statements
    assert statements.detect(csv)
    got = hand(client, csv, "umsatz.csv")
    assert got.status_code == 201 and "lease" not in got.json()
    assert drain(client) == 1 and paid.calls == 0


def test_read_again_by_a_person_goes_to_the_models(client, paid):
    use(client, "model")
    got = hand(client, pdf("95.00")).json()
    act(client, "submit", lease=got["lease"], reading=reading(95))
    client.conn.execute("DELETE FROM reading_lease")
    assert doc(client)["state"] == "proposed" and paid.calls == 0
    client.post("/documents/1/read-again", headers={**H, "Origin": "http://testserver"})
    assert readings.next_waiting(client.conn, client.data_dir)["id"] == 1


def test_who_and_what_may_be_handed_in(client, paid):
    assert client.post(f"{URL}/hand", params={"name": "a", "person": "anna"}, content=b"x").status_code == 401
    assert hand(client, pdf(), who=auth("boss")).status_code == 403
    assert hand(client, pdf(), name="").status_code == 400 and hand(client, pdf(), person="").status_code == 400
    assert hand(client, b"").status_code == 400 and hand(client, b"\x00\x01zip").status_code == 415
    assert client.conn.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 0


def test_an_agent_reads_its_own_open_document_again(client, paid):
    """A text in cipher cannot show the balance, so the first reading lost it: the pages can."""
    up(client, pdf(closing="??"), "a.pdf")
    t = act(client, "take").json()
    r = act(client, "submit", lease=t["lease"], reading=reading(90), model="m").json()
    assert r["state"] == "proposed"
    client.conn.execute("DELETE FROM reading_lease")   # its lease has ended
    assert client.get(URL, headers=GOV).json()["waiting"] == 0   # it waits for a person, not for a reader
    t = act(client, "take", **{"as": "pages"}).json()
    assert act(client, "submit", lease=t["lease"], reading=reading(90), model="m").json()["state"] == "accepted"
    assert act(client, "take").status_code == 409 and paid.calls == 0


def test_a_card_statement_opens_at_zero_after_any_other(client, paid):
    """The bank account settles each month's card statement, so nothing is carried over."""
    def card(frm, to, amount):
        r = reading(0)
        r["account"] = {**r["account"], "iban": None, "name": "Karte 1111", "kind": "card"}
        r.update(period={"from": frm, "to": to}, balances={"opening": "0.00", "closing": amount})
        r["transactions"] = [{**r["transactions"][0], "booking_date": to, "value_date": to, "amount": amount}]
        return r
    for n, r in enumerate((card("2026-10-01", "2026-10-31", "-10.00"), card("2026-11-01", "2026-11-30", "-7.00")), 1):
        up(client, pdf(n=n), f"{n}.pdf")
        t = act(client, "take", n, **{"as": "pages"}).json()
        x = act(client, "submit", n, lease=t["lease"], reading=r, model="m").json()
        assert x["state"] == "accepted", x["checks"]
