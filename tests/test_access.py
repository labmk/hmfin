"""HMC's token is the only way in (hmfin#32, contract 2.0 spec §3): a person with no hmfin entry
in the `apps` claim gets 403 on every route, no token is 401, and the level is read from the token
on every request, so a change in HMC reaches the next one."""
import pytest
from conftest import AUD, JWKS, auth, token
from fastapi.testclient import TestClient

import hmc
from hmfin import mount, runtime
from hmfin.main import create_app

ROUTES = [("GET", "/"), ("GET", "/documents/1"), ("GET", "/plan"), ("GET", "/search"), ("GET", "/transactions/1"),
          ("POST", "/upload"), ("POST", "/documents/1/accept"), ("POST", "/documents/1/discard"),
          ("POST", "/plan/1"), ("POST", "/transactions/1/category"), ("GET", "/api/version"), ("GET", "/api/documents"),
          ("GET", "/api/documents/1"), ("GET", "/api/documents/1/file"), ("DELETE", "/api/documents/1"),
          ("POST", "/api/proposals/1/accept"), ("POST", "/api/proposals/1/discard"),
          ("POST", "/api/batches/1/accept"), ("GET", "/api/transactions"), ("GET", "/api/accounts"),
          ("PUT", "/api/transactions/1"), ("GET", "/api/rules"), ("PUT", "/api/rules/1"),
          ("DELETE", "/api/rules/1"), ("GET", "/api/plan"), ("PUT", "/api/plan/1"),
          ("GET", "/api/months/2026-01"), ("GET", "/api/attention"),
          ("GET", "/api/reminders"), ("POST", "/api/reminders/1/done"), ("GET", "/api/categories"),
          ("POST", "/api/hm/ingest"), ("GET", "/api/hm/resolve?uri=hm://hmfin/document/1"),
          ("DELETE", "/api/hm/resolve?uri=hm://hmfin/document/1"), ("GET", "/api/hm/search?q=a"),
          ("GET", "/api/hm/badge"), ("GET", "/api/hm/widgets"), ("GET", "/api/hm/events"),
          ("GET", "/api/admin/hmc/backup"), ("POST", "/api/admin/hmc/backup"),
          ("GET", "/api/admin/hmc/backup/hmfin-20260101-000000-hmc.db")]
API = [r for r in ROUTES if r[1].startswith("/api/")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_no_entry_is_403_and_no_token_is_401_or_a_sign_in(client, method, path):
    assert client.request(method, path, headers=auth("stranger")).status_code == 403
    r = client.request(method, path, follow_redirects=False)
    if path.startswith("/api/"):
        assert r.status_code == 401
    else:   # a page goes to HMC's sign-in (a form post answers a page with the way back)
        assert r.status_code in (303, 401)


@pytest.mark.parametrize("fixture,base", [("client", ""), ("mounted", "/hmfin")])
@pytest.mark.parametrize("expired", [False, True])
def test_signed_out_browser_offers_sign_in_preserving_the_route(request, fixture, base, expired):
    import time
    from html.parser import HTMLParser
    from urllib.parse import parse_qs, urlsplit

    client = request.getfixturevalue(fixture)
    if expired:
        client.cookies.set("hm_access", hmc.token(exp=int(time.time()) - 60))
    path = base + "/?q=a%26b&msg=%22test%22"
    r = client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.hrefs = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.hrefs.append(dict(attrs)["href"])

    links = Links()
    links.feed(r.text)
    assert len(links.hrefs) == 1 and "Sign in with HMC" in r.text
    login = urlsplit(links.hrefs[0])
    assert login.path == "/_hmc/login"
    assert parse_qs(login.query)["next"] == [path]
    # Fetch and API clients never receive the sign-in HTML, even with an expired cookie.
    assert client.get(base + "/").headers["content-type"].startswith("application/json")
    api = client.get(base + "/api/documents", headers={"Accept": "text/html"})
    assert api.status_code == 401 and api.headers["content-type"].startswith("application/json")


def test_a_signed_out_form_keeps_its_recovery_page(client):
    r = client.post("/plan/1", headers={"referer": "/plan"}, follow_redirects=False)
    assert r.status_code == 401 and "Sign in again" in r.text and "/_hmc/login?next=/plan" in r.text


def test_the_cookie_signs_in_as_well_as_the_header(client):
    hmc.sign_in(client, "anna", "user")
    assert client.get("/api/documents").status_code == 200
    assert client.get("/").status_code == 200
    hmc.sign_out(client)
    assert client.get("/api/documents").status_code == 401


def test_the_level_is_read_from_the_token_on_every_request(client):
    url = "/api/admin/hmc/backup"
    assert client.get(url, headers=auth("anna", "user")).status_code == 403
    assert client.get(url, headers=auth("anna", "admin")).status_code == 200
    assert client.get(url, headers=auth("anna", None)).status_code == 403   # access taken away
    assert client.get(url, headers=auth("anna", "off")).status_code == 403   # not a level HMC mints


@pytest.mark.parametrize("claims", [{"apps": "hmfin"}, {"apps": ["hmfin"]}, {"apps": {"hmbi": "admin"}}])
def test_a_malformed_or_foreign_apps_claim_is_no_entry(client, claims):
    tok = hmc.token("anna", None, **claims)
    assert client.get("/api/documents", headers={"Authorization": "Bearer " + tok}).status_code == 403


def test_a_person_may_not_act_as_the_governor_nor_the_governor_as_a_person(client):
    assert client.get("/api/hm/events", headers=auth("anna")).status_code == 403
    assert client.get("/api/documents", headers=auth("hmc")).status_code == 403
    assert client.get("/api/documents", headers=auth("hmc", "admin")).status_code == 403


def test_events_is_the_governors(client):
    r = client.get("/api/hm/events", headers=auth("hmc"))
    assert r.status_code == 200 and r.json() == {"events": [], "cursor": "0"}
    assert client.get("/api/hm/events?after=99", headers=auth("hmc")).status_code == 400


def test_the_routes_that_were_standalone_are_gone(client):
    for method, path in [("GET", "/api/admin/schema"), ("GET", "/api/admin/config"), ("PUT", "/api/admin/config"),
                         ("GET", "/api/admin/users"), ("PUT", "/api/admin/users"),
                         ("POST", "/api/admin/users/governed"), ("POST", "/login")]:
        assert client.request(method, path, headers=auth("boss"), json={}).status_code in (404, 405), path


def test_contract_document_is_open_and_relative(mounted):
    d = mounted.get("/hmfin/.well-known/hm-app.json").json()
    assert d["app"] == "hmfin" and d["base_path"] == "/hmfin" and d["anonymous"] is False
    assert not d["ingest"]["url"].startswith("/") and d["badge"] == "api/hm/badge"
    assert mounted.get("/hmfin/healthz").status_code == 200


def test_a_second_install_is_its_own_app(tmp_path, monkeypatch):
    """Contract 2.23 §2 rule 8: under /hmfin2 the name is hmfin2 everywhere, and a grant of the
    first install opens nothing here."""
    monkeypatch.setattr(mount, "BASE", "/hmfin2")
    monkeypatch.setattr(mount, "NAME", "hmfin2")
    monkeypatch.setattr(mount, "DISPLAY", "HMFin <Anna>")
    runtime.reset()
    runtime.use({}, [{"handle": "boss", "level": "admin"}])
    with TestClient(create_app(tmp_path, JWKS, AUD, worker=False)) as c:
        d = c.get("/hmfin2/.well-known/hm-app.json").json()
        assert d["app"] == "hmfin2" and d["base_path"] == "/hmfin2"
        assert c.get("/hmfin2/api/documents", headers=auth("boss")).status_code == 403
        own = {"Authorization": "Bearer " + hmc.token("boss", None, apps={"hmfin2": "admin"})}
        r = c.post("/hmfin2/api/hm/ingest", headers=own, files={"file": ("a.txt", b"Rent 100 EUR", "text/plain")})
        sent = r.json()["from"]
        assert r.status_code == 201 and sent["app"] == "hmfin2" and sent["uri"].startswith("hm://hmfin2/document/")
        assert c.get("/hmfin2/api/hm/resolve", params={"uri": sent["uri"]}, headers=own).status_code == 200
        assert c.get("/hmfin2/api/hm/resolve", params={"uri": "hm://hmfin/document/1"}, headers=own).status_code == 400
        page = c.get("/hmfin2/about", headers=own).text
        assert "/_hmc/registry/hmfin2" in page and "HMFin &lt;Anna&gt;</title>" in page and "<Anna>" not in page
    runtime.reset()


def test_the_document_declares_settings_and_no_admin_routes_but_backup(client):
    d = client.get("/.well-known/hm-app.json").json()
    assert d["contract"] == "2.37" and d["managed_by"] == "hmc"
    assert d["profile"] == ["birth_date"]
    assert d["admin"] == {"backup": "api/admin/hmc/backup"}
    assert [s["key"] for s in d["settings"]] == ["remind_days", "gap_days", "jurisdiction", "read_by", "ai_text", "ai_vision"]
    by = {s["key"]: s for s in d["settings"]}
    assert by["ai_text"]["ref"] == "ai/text.extract" and by["ai_vision"]["ref"] == "ai/vision.extract"
    # Contract 2.2 `place`: no plugin setting (remind before and tax country are household settings that stay in
    # App specifics, the secret is HMC's own), so nothing carries one. The menu holds the accounts (test_accounts).
    assert not any("place" in s for s in d["settings"]) and d["menu"] == "api/menu"


def test_a_page_without_a_grant_signs_in_once_more_then_is_refused(client):
    """A token older than the grant goes back to HMC once; only a second refusal is the 403."""
    page = {"accept": "text/html"}
    client.cookies.set("hm_access", token("stranger", None))
    r = client.get("/", headers=page, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/_hmc/login?next=")
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("hm_regrant=1") for c in cookies)
    assert any(c.startswith("hm_access=") and "Max-Age=0" in c for c in cookies)
    client.cookies.set("hm_access", token("stranger", None))
    r = client.get("/", headers=page, follow_redirects=False)
    assert r.status_code == 403 and "hm_regrant" not in client.cookies
