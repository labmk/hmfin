"""The string tables stay honest (hmkit blocks/i18n.md): every language has every key, invents none,
keeps the placeholders and names itself; every key the code asks for exists; the page follows
Accept-Language and says that it varies."""
import ast
import json
import re

from conftest import ROOT, auth, token

DIR = ROOT / "hmfin" / "i18n"
FILES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in DIR.glob("*.json")}
EN = FILES["en"]["strings"]
FIELD = re.compile(r"\{(\w+)\}")
H = auth("anna")


def test_no_gaps_no_orphans_same_placeholders_and_each_file_names_itself():
    assert set(FILES) == {"en", "de", "ru"}   # English, German and Russian are what we ship
    for code, data in FILES.items():
        assert data["_meta"]["code"] == code and data["_meta"]["label"].strip()
        s = data["strings"]
        assert set(s) == set(EN), (code, set(EN) ^ set(s))
        for k, v in s.items():
            assert v.strip(), (code, k)
            assert set(FIELD.findall(v)) == set(FIELD.findall(EN[k])), (code, k)


def _asked():
    """Every key the code asks for: the string literals inside `t(...)`, a refusal's `key=`, an
    `errors.Said(text, key)`, and the prefixes handed to `store.named(t, prefix, ...)`."""
    keys, prefixes = set(), set()
    for path in (ROOT / "hmfin").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            lits = lambda n: {c.value for c in ast.walk(n) if isinstance(c, ast.Constant) and isinstance(c.value, str)}  # noqa: E731
            if isinstance(f, ast.Name) and f.id == "t" and node.args:
                keys |= lits(node.args[0])
            if isinstance(f, (ast.Name, ast.Attribute)) and getattr(f, "id", getattr(f, "attr", "")) == "named" and len(node.args) > 1:
                prefixes |= lits(node.args[1])
            if isinstance(f, ast.Attribute) and f.attr == "Said" and len(node.args) > 1:
                keys |= lits(node.args[1])
            keys |= {c for kw in node.keywords if kw.arg == "key" for c in lits(kw.value)}
    shaped = re.compile(r"^[a-z]+\.[a-z0-9_.]*$")   # not the "." of an f-string inside the lookup itself
    return {k for k in keys if shaped.match(k)}, prefixes


def test_every_key_the_code_asks_for_exists():
    keys, prefixes = _asked()
    # a key built from a prefix ("month." + n) is checked against its value set below
    whole = {k for k in keys if not k.endswith((".", "_"))}
    assert whole and whole <= set(EN), whole - set(EN)
    assert {k for k in keys if k.endswith((".", "_"))} == {
        "month.", "nav.", "doc.kind.", "doc.kinds.", "plan.by_", "doc.state.", "cad.", "via.", "trade.", "price.src.", "what.",
        "attn.check_", "about.help.", "tf.", "role.", "dc.", "chart.", "chart.per_"}, keys
    assert prefixes == {"group", "cat", "chk", "checkw", "tax.sec"}, prefixes


def test_the_keys_built_from_a_prefix_have_every_value_they_can_take():
    from hmfin import budget, loans, portfolio, store, web
    from hmfin.jurisdictions import PLUGINS
    assert {f"month.{n}" for n in range(1, 13)} <= set(EN)
    assert {f"nav.{k}" for k in ("plan", "trends", "investments", "papers", "search")} | {f"plan.by_{k}" for k in ("sender", "amount", "next")} <= set(EN)
    assert {f"doc.{w}.{k}" for k in web.KINDS for w in ("kind", "kinds")} <= set(EN)
    assert {f"doc.state.{s}" for s in ("accepted_auto", "accepted", "waiting", "reading", "proposed", "failed", "discarded")} <= set(EN)
    assert {f"cad.{k}" for k in budget.STEP} == {f"cad.{k}" for k in web.CADENCE} <= set(EN)
    assert {f"via.{k}" for k in web.VIA} <= set(EN)
    assert {f"trade.{k}" for k in portfolio.KINDS} == {f"trade.{k}" for k in web.KIND} <= set(EN)
    assert {f"price.src.{k}" for k in portfolio.SOURCES} == {f"price.src.{k}" for k in web.SOURCE} <= set(EN)
    assert {"attn.check_statement", "attn.check_document"} <= set(EN)
    assert {f"tf.{k}" for k in web.PRESETS} <= set(EN)
    assert {f"role.{k}" for k in store.ROLES} <= set(EN)
    assert {f"dc.{k}" for k in ("ok", "gap", "none")} | {"chart.in", "chart.out", "chart.month", "chart.quarter", "chart.year", "chart.per_quarter", "chart.per_year"} <= set(EN)
    assert {f"about.help.{k}" for k in ("intro", "upload", "month", "plan", "search", "reminders")} <= set(EN)
    # the name of every check the engine can fail, as a title and as a word inside a sentence
    store_src = (ROOT / "hmfin" / "store.py").read_text(encoding="utf-8")
    names = set(re.findall(r'_check\("([a-z_]+)"', store_src))
    assert names and names <= set(web.CHECKS)
    assert {f"chk.{k}" for k in web.CHECKS} | {f"checkw.{k}" for k in web.CHECKS} <= set(EN)
    # the field names the forms give their errors (what.*), read from the calls
    web_src = (ROOT / "hmfin" / "web.py").read_text(encoding="utf-8")
    what = set(re.findall(r'form_(?:cents|day)\(t, [^\n]*?, "([a-z_]+)"', web_src)) | set(re.findall(r'opt\("\w+", "(\w+)"\)', web_src))
    assert what and {f"what.{w}" for w in what} <= set(EN), what
    # a country's groups, categories and tax sections are named in each language; a new country adds its own keys
    for plug in PLUGINS.values():
        assert {f"group.{g}" for g, _ in plug.GROUPS} <= set(EN)
        assert {f"cat.{slug}" for slug, _, _ in plug.CATEGORIES} <= set(EN)
        assert {f"tax.sec.{s['slug']}.{part}" for s in plug.SECTIONS for part in ("label", "note")} <= set(EN)
    assert {k for k in loans.KINDS} <= {"mortgage", "loan"}   # the form's two options are ln.mortgage and ln.loan


def test_the_page_follows_accept_language_and_says_it_varies(client):
    for path in ("/", "/plan", "/search", "/trends", "/about"):
        de = client.get(path, headers={**H, "Accept-Language": "de-DE,de;q=0.9"})
        assert '<html lang="de">' in de.text, path
        assert "accept-language" in de.headers["vary"].lower(), path
    de = client.get("/plan", headers={**H, "Accept-Language": "de-DE,de;q=0.9"})
    assert "Noch nichts Wiederkehrendes" in de.text and "Nothing recurring" not in de.text
    ru = client.get("/plan", headers={**H, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5"})
    assert '<html lang="ru">' in ru.text and "Регулярных платежей пока не найдено" in ru.text
    fr = client.get("/plan", headers={**H, "Accept-Language": "fr-FR,fr;q=0.9"})
    assert '<html lang="en">' in fr.text and "Nothing recurring" in fr.text
    none = client.get("/plan", headers=H)
    assert '<html lang="en">' in none.text and "accept-language" in none.headers["vary"].lower()


def test_the_signed_out_page_and_the_months_speak_the_readers_language(client):
    r = client.get("/", headers={"Accept": "text/html", "Accept-Language": "ru"})
    assert r.status_code == 401 and '<html lang="ru">' in r.text and "Сеанс завершён" in r.text
    assert "accept-language" in r.headers["vary"].lower()
    from hmfin import i18n, web
    de, en = i18n.translator("de"), i18n.translator("en")
    assert web.month_name(de, "2026-03") == "März 2026" and web.month_name(en, "2026-03") == "March 2026"


def test_a_refused_form_says_why_in_the_readers_language(client):
    def post(lang):
        r = client.post("/plan", content="account_id=1&counterparty=x&amount=abc&cadence=monthly&first_on=01.01.2026",
                        headers={**H, "Accept-Language": lang, "Content-Type": "application/x-www-form-urlencoded"},
                        follow_redirects=False)
        return r.headers["location"]
    assert "Choose+the+account" in post("en")
    assert "W%C3%A4hle+das+Konto" in post("de")
    assert "%D0%92%D1%8B%D0%B1%D0%B5%D1%80%D0%B8%D1%82%D0%B5+%D1%81%D1%87%D1%91%D1%82" in post("ru")


def test_the_api_keeps_its_english_whatever_the_language(client):
    r = client.put("/api/plan/999", json={"amount": "x"}, headers={**H, "Accept-Language": "de"})
    assert r.status_code in (400, 404) and "Betrag" not in r.text


def test_a_keyed_refusal_reads_the_same_in_english_on_the_page_and_in_the_api(client):
    """The form shows `t(key)`, the API the text the engine raised: for English they must be one sentence."""
    import pytest

    from hmfin import errors, i18n, loans, portfolio
    en = i18n.translator("en")
    terms = {"name": "A", "lender": "B", "principal_cents": 20_000_000, "rate_milli": 3450,
             "instalment_cents": 1000, "first_on": "2026-01-01"}
    with pytest.raises(errors.Invalid) as x:
        loans.add(client.conn, terms, "anna")
    assert x.value.key and en(x.value.key, **x.value.kw) == str(x.value)
    said = portfolio.check_trade({"kind": "buy", "isin": "XX"})
    assert said.key and en(said.key, **said.kw) == said
