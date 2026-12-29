"""The pages. Four sections: Accounts, Invest, Plan and Papers (what needs a look, the documents, a tax year); below
them a document, a booking, a loan, the sheet to send papers in, what is missing, About.
Server-rendered, working with JavaScript off; `static/app.js` only adds the confirm dialog, the busy button, the file
picker at once and the choice that sends itself.

The chrome is the kit's (hmkit design/maui.md, bars.py). The range every figure follows stands under the name and is
chosen behind the options button; Tools holds what a person adds, sending papers in first.

Nothing here asks a person to sort rows (docs/architecture.md, "Reading and acceptance"): a statement is accepted
by its checks; a person is shown only what failed, and a category is changed, if ever, in passing
on the booking's own page, which makes a counterparty rule.

Forms post and answer 303 with `?msg=` (hmkit blocks/ui.md, "Message after redirect"). A form post
is refused when the browser says it came from another site: the forms carry no token of their own,
so `Sec-Fetch-Site` is the CSRF guard (HMC's cookie is SameSite as well).

Every URL is relative to the base path (contract §2 rule 2); `<hm-bar>` is first in `<body>`,
because mounted it is what renews the 15-minute `hm_access` cookie (hmkit blocks/governance.md).
No inline script or style: the CSP forbids both, so a varying value is a class or an SVG attribute.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import budget, db, errors, i18n, loans, mount, news, portfolio, proposal, reader, runtime, series, store, tax
from .bars import Bars

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
_STATIC = Path(__file__).parent / "static"
# One reader of the file, shared with main.py: the About page and the contract state the same number.
VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()


def help_html(t) -> str:
    """About's help (hmkit design/webapp.md §7c: the instructions live in the app, the person needing them
    holds a phone). Written with docs/user.md; keep the two together. The strings carry their
    own <b> tags: a translation puts the emphasis where its word order wants it."""
    return ("<p>" + t("about.help.intro") + "</p><ul>"
            + "".join(f"<li>{t('about.help.' + k, app=html.escape(mount.DISPLAY))}</li>" for k in ("upload", "month", "plan", "search", "reminders"))
            + "</ul>")


KIT_ICONS = json.loads((_STATIC / "icons.json").read_text(encoding="utf-8"))["icons"]


def icon(name: str) -> str:
    return (f'<svg class="ico" viewBox="0 0 24 24" width="20" height="20" fill="currentColor" '
            f'aria-hidden="true" focusable="false">{KIT_ICONS[name]}</svg>')


def bars(t) -> Bars:
    return Bars(icon, {"home": "HMC", "back": t("nav.back"), "sections": t("nav.views"), "search": t("nav.search"),
                       "close": t("sr.close"), "options": t("nav.options")})


def _v(name: str) -> str:
    """A static file's URL with its hash, so a changed file is never served from a stale cache."""
    return f"static/{name}?v=" + hashlib.sha256((_STATIC / name).read_bytes()).hexdigest()[:10]


# The icon's URL carries its hash (hmkit contract §1 `icon`): HMC's tile and the phone cache it by URL.
ICON = _v("icon.svg")
# What the engine stores or the form posts is a key, never a word (the server compares and parses those);
# the words for each are in the string tables: doc.kind.*, cad.*, via.*, chk.* (hmfin/i18n/).
KINDS = ("statement", "invoice", "contract", "payslip", "tax_notice", "broker_statement", "other")
CADENCE = ("monthly", "quarterly", "yearly")
VIA = ("ingest", "ui")
CHECKS = ("account", "rows", "balance", "continuity", "awards", "pictures", "date", "amount", "accept", "trades", "positions", "lots", "total")
PAPERS = 100     # documents on a page of Papers
OUT_LIMIT = 60   # rows on a Search page: the newest; a longer list is a narrower search


def headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def _csp(request: Request, call_next):
        resp = await call_next(request)
        if resp.headers.get("content-type", "").startswith("text/html"):
            resp.headers["Content-Security-Policy"] = CSP
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Referrer-Policy"] = "same-origin"
        return resp


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def day(iso: str | None) -> str:
    """Day-first, as every date the household reads (hmkit blocks/i18n.md)."""
    try:
        return dt.date.fromisoformat(iso[:10]).strftime("%d.%m.%Y") if iso else ""
    except ValueError:
        return ""


def day_short(iso: str) -> str:
    return day(iso)[:6]


def when(ts: int | None) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else ""


def whole_euros(cents: int, plus: bool = False) -> str:
    sign = "\u2212" if cents < 0 else ("+" if plus and cents > 0 else "")
    return sign + f"{abs(cents) // 100:,}".replace(",", ".")


def eur(cents: int | None, plus: bool = False, sym: bool = True) -> str:
    """Read amounts with European separators and two decimal places."""
    if cents is None:
        return ""
    return f"{whole_euros(cents, plus)},{abs(cents) % 100:02d}" + ("\u00a0\u20ac" if sym else "")


def amount(a: str | None) -> str:
    return eur(proposal.cents(a)) if a else ""


def _paid(conn, tid: int | None) -> str:
    """The booking that paid a paper (store.link_payments), as day and name."""
    tx = conn.execute("SELECT booking_date, counterparty FROM txn WHERE id = ?", (tid,)).fetchone() if tid else None
    return " · ".join(x for x in (day(tx["booking_date"]), tx["counterparty"]) if x) if tx else ""


def _payslip_facts(conn, t, p: dict | None) -> list[tuple[str, str]]:
    """A payslip's reference figures and the salary credit it explains; nothing is summed from them."""
    if not p:
        return []
    return [(t("fact.gross"), eur(p["gross"]) if p["gross"] else ""), (t("fact.tax"), eur(p["tax"]) if p["tax"] else ""),
            (t("fact.social"), eur(p["social"]) if p["social"] else ""),
            (t("fact.paid_by"), _paid(conn, p["txn"]))]


def num(cents: int | None, plus: bool = False, cls: str = "", sym: bool = True) -> str:
    return f'<span class="num {cls}">{e(eur(cents, plus, sym))}</span>'


def translate(request: Request):
    """The reader's string table: `Accept-Language`, English otherwise. Every HTML response built with it
    says `Vary: Accept-Language`, or a shared cache serves the first reader's language to everyone."""
    return i18n.translator(i18n.pick(request.headers.get("accept-language")))


def said(t, x: Exception) -> str:
    """A refusal in the reader's language when the engine gave it a key; its own English otherwise."""
    key = getattr(x, "key", None)
    return t(key, **x.kw) if key else str(x)


def month_name(t, ym: str) -> str:
    return f"{t('month.' + str(int(ym[5:7])))} {ym[:4]}"


def shift(ym: str, n: int) -> str:
    return f"{budget.add_months(dt.date.fromisoformat(ym + '-01'), n):%Y-%m}"


# The time range picker (hmkit blocks/ui.md, "Time range picker"): Grafana's shape, in months. A preset
# is relative to today, so a bookmarked `?r=3m` moves with time; From and To pin a range.
PRESETS = ("month", "last_month", "3m", "6m", "12m", "year", "last_year", "3y", "5y", "10y")


def preset_range(r: str, cur: str) -> tuple[str, str]:
    y = cur[:4]
    return {"month": (cur, cur), "last_month": (shift(cur, -1), shift(cur, -1)), "3m": (shift(cur, -2), cur),
            "6m": (shift(cur, -5), cur), "12m": (shift(cur, -11), cur), "year": (f"{y}-01", f"{y}-12"),
            "last_year": (f"{int(y) - 1:04d}-01", f"{int(y) - 1:04d}-12"), "3y": (shift(cur, -35), cur),
            "5y": (shift(cur, -59), cur), "10y": (shift(cur, -119), cur)}[r]


def pick_range(q, cur: str, default: str = "month") -> tuple[str, str, str]:
    """(from, to, preset) from a page's query: `r` a preset, `from`/`to` a pinned range, `m` one month
    (the old links), `fm`/`fy`/`tm`/`ty` the From and To lists, in either order; a preset when none is
    given. The preset is '' for a pinned range."""
    if q.get("r") in PRESETS:
        return (*preset_range(q["r"], cur), q["r"])
    lo, hi = q.get("from") or q.get("m") or "", q.get("to") or q.get("m") or ""
    if q.get("fy") and q.get("ty"):
        lo, hi = sorted((f'{q["fy"]}-{q.get("fm") or "01"}', f'{q["ty"]}-{q.get("tm") or "12"}'))
    if lo or hi:
        lo, hi = lo or hi, hi or lo
        same = next((p for p in PRESETS if preset_range(p, cur) == (lo, hi)), "")
        return lo, hi, same
    return (*preset_range(default, cur), default)


def range_label(t, lo: str, hi: str, preset: str) -> str:
    """One month by its name (This month says less than December 2026), a longer preset by its name."""
    if lo == hi:
        return month_name(t, lo)
    if preset:
        return t("tf." + preset)
    return t("tf.span", a=month_name(t, lo), b=month_name(t, hi))


def range_query(lo: str, hi: str, preset: str, default: str) -> str:
    """The shortest link for a range: nothing for the page's default, `?r=` for a preset."""
    if preset == default:
        return ""
    return f"?r={preset}" if preset else (f"?m={lo}" if lo == hi else f"?from={lo}&to={hi}")


def month_days(lo: str, hi: str, now: dt.date) -> tuple[str, str]:
    """The first and last day of a range of months, up to today."""
    end = budget.add_months(dt.date.fromisoformat(hi + "-01"), 1) - dt.timedelta(days=1)
    return lo + "-01", max(min(end, now).isoformat(), lo + "-01")


def range_menu(t, href: str, lo: str, hi: str, preset: str, default: str, cur: str, since: int | None = None,
               dot: bool = False) -> str:
    """The options of a page of figures (P3): the usual ranges, one step earlier or later, and a From/To form. It opens
    and applies with JavaScript off; with it, a finger drawn sideways over the header's name takes the same steps.
    A step moves the range by its own length. A month is chosen from two short lists, Jan and 2026, the years from
    `since`: iOS draws `type=month` as wide as "December 2026" whatever width it is given, and Firefox has none."""
    n = (int(hi[:4]) - int(lo[:4])) * 12 + int(hi[5:7]) - int(lo[5:7]) + 1
    b = bars(t)

    def step(k: int) -> str:   # a step pins the range: it does not move with time
        to = e(href + range_query(shift(lo, k * n), shift(hi, k * n), "", default))
        return f'<a role="menuitem" data-step="{k}" href="{to}">{t("tf.prev" if k < 0 else "tf.next")}</a>'
    items = "".join(b.link(t("tf." + p), href + range_query(*preset_range(p, cur), p, default), on=p == preset) for p in PRESETS)
    years = range(min(since or int(cur[:4]), int(lo[:4])), max(int(cur[:4]), int(hi[:4])) + 1)
    option = lambda v, words, on: f'<option value="{v}"{" selected" if on else ""}>{e(words)}</option>'  # noqa: E731

    def pick(k: str, ym: str) -> str:
        ms = "".join(option(f"{m:02d}", month_name(t, f"2000-{m:02d}")[:3], m == int(ym[5:7])) for m in range(1, 13))
        ys = "".join(option(f"{y:04d}", str(y), y == int(ym[:4])) for y in years)
        word = t("tf.from") if k == "f" else t("tf.to")
        return (f'<div class="tf-pick" role="group" aria-label="{word}"><span>{word}</span>'
                f'<select name="{k}m" aria-label="{word}: {t("chart.month")}">{ms}</select>'
                f'<select name="{k}y" aria-label="{word}: {t("common.year")}">{ys}</select></div>')
    custom = (f'<form method="get" action="{e(href)}" class="tf-custom">{pick("f", lo)}{pick("t", hi)}'
              f'<button type="submit" class="btn">{t("tf.apply")}</button></form>')
    return b.menu("options", t("tf.range"), step(-1) + step(1) + b.RULE + items + b.RULE + custom, cls="range", dot=dot)


def acct_menu(t, base: str, who: str) -> str:
    """The far right of the header: exactly Account, About, App settings (admins), Reload, Sign out, in that order and
    nothing after (hmkit blocks/ui.md, "Behind the account button"). Account goes straight to HMC's account page,
    because HMFin keeps nothing per person. Reload is a script action, so it is rendered `hidden` and bars.js shows it:
    a control that does nothing is worse than none. Sign out is HMC's own form, which clears both cookies."""
    b = bars(t)
    return b.menu("account", t("acct.menu"), b.link(t("acct.account"), "/_hmc/account") + b.link(t("acct.about"), f"{base}/about")
                  + (b.link(t("acct.settings"), f"/_hmc/registry/{mount.NAME}") if runtime.is_admin(who) else "")
                  + f'<button type="button" role="menuitem" data-reload hidden>{t("acct.reload")}</button>'
                  f'<form method="post" action="/_hmc/logout" role="none"><button type="submit" role="menuitem">{t("acct.signout")}</button></form>',
                  cls="acct")


def tools_menu(t, base: str) -> str:
    """P8, the same in the three sections of figures: what a person adds, sending papers in first."""
    b = bars(t)
    return b.menu("tools", t("nav.tools"),
                  f'<a role="menuitem" href="{e(base)}/papers/new" data-upload>{t("upload.menu")}</a>' + b.RULE
                  + b.link(t("pay.add"), f"{base}/plan#add-payment") + b.link(t("loans.add"), f"{base}/plan#add-loan")
                  + b.link(t("pf.add_trade"), f"{base}/portfolio#add-trade") + b.RULE
                  + b.link(t("dc.title"), f"{base}/missing"), cls="corner")


FIRST_TEXT = 3000   # bytes of a text document on its page, about one printed page


def page(t, base: str, title: str, view: str, body: str, msg: str = "", who: str = "", back: str | None = None,
         context: str = "", options: str = "", find: str = "", wide: bool = False, status: int = 200) -> HTMLResponse:
    """The frame of every page. A section's page carries the app's name and `context` under it; `back` is the path of
    the page above, and Back and this page's title then stand there. `wide`: two columns where the window has them."""
    b, k = e(base), bars(t)
    top = back is None
    head = k.header(
        mount.PRODUCT if top else title, context, back="" if top else f"{base}/{back}",
        sections=[(t("nav." + key), f"{base}/{href}", view == key, None) for key, href in
                  (("trends", ""), ("investments", "portfolio"), ("plan", "plan"), ("papers", "papers"))] if top else (),
        options=options, find=(find or k.find(f"{base}/search", t("sr.placeholder"), close=f"{base}/")) if top else "",
        corner="" if not top else k.corner("add", t("upload.menu"), f"{base}/papers/new").replace("<a ", "<a data-upload ", 1)
        if view == "papers" else tools_menu(t, base), account=acct_menu(t, base, who)) + (uploader(t, base) if top else "")
    note = f'<p class="msg" role="status">{e(msg)}</p>' if msg else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="{t.lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{e(title)} · {e(mount.DISPLAY)}</title>
<link rel="icon" href="{b}/{ICON}">
<link rel="stylesheet" href="{b}/{_v('tokens.css')}">
<link rel="stylesheet" href="{b}/{_v('primitives.css')}">
<link rel="stylesheet" href="{b}/{_v('hm-bar.css')}">
<link rel="stylesheet" href="{b}/{_v('bars.css')}">
<link rel="stylesheet" href="{b}/{_v('app.css')}">
<script src="{b}/{_v('hm-bar.js')}" defer></script>
<script src="{b}/{_v('bars.js')}" defer></script>
<script src="{b}/{_v('app.js')}" defer></script>
</head><body data-base="{b}" data-app="{e(mount.NAME)}"{f' data-place="{view}"' if top else ""}>
<hm-bar work="{b}/api/hm/work"></hm-bar>
{head}
<main{' class="wide"' if wide else ""}>{note}{body}</main>
</body></html>""", status_code=status, headers={"Vary": "Accept-Language"})


def signed_out(t, base: str, here: str) -> HTMLResponse:
    """A session may expire while a phone sleeps; keep the route in the sign-in link."""
    b = e(base)
    login = e("/_hmc/login?next=" + quote(here, safe="/"))
    return HTMLResponse(f"""<!doctype html>
<html lang="{t.lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{t("signedout.title")} · {e(mount.DISPLAY)}</title>
<link rel="icon" href="{b}/{ICON}">
<link rel="stylesheet" href="{b}/{_v('tokens.css')}">
<link rel="stylesheet" href="{b}/{_v('primitives.css')}">
<link rel="stylesheet" href="{b}/{_v('app.css')}">
</head><body><main>
<h1 class="wordmark">{e(mount.DISPLAY)}</h1><p>{t("signedout.text")}</p>
<p><a class="btn btn-primary" href="{login}">{t("signedout.button")}</a></p>
</main></body></html>""", status_code=401, headers={"Cache-Control": "no-store", "Vary": "Accept-Language"})


ACCEPT = "application/pdf,image/jpeg,image/png,.xml,.csv,.sta,.mt940,.txt"


def uploader(t, base: str) -> str:
    """The file picker behind every link with `data-upload` (app.js): choosing files sends them. Without a script the
    link leads to the sheet that asks for them (`/papers/new`)."""
    return (f'<form id="quick" method="post" action="{e(base)}/upload" enctype="multipart/form-data" hidden>'
            f'<input id="up" type="file" name="file" accept="{ACCEPT}" multiple tabindex="-1" aria-label="{t("upload.menu")}"></form>')


def nothing(t, base: str, title: str, text: str) -> str:
    """An empty section: what to do, with the button for it."""
    return (f'<div class="nothing"><h2>{title}</h2><p>{text}</p>'
            f'<a class="btn btn-primary" href="{e(base)}/papers/new" data-upload>{t("upload.menu")}</a></div>')


def _ticks(lo: int, hi: int) -> list[int]:
    """Three round gridlines in cents across [lo, hi], zero among them when the range crosses it."""
    span = max(hi - lo, 100)
    step = 10 ** (len(str(span // 3)) - 1)
    for k in (1, 2, 5, 10):
        if span / (step * k) <= 4:
            step *= k
            break
    first = -(-lo // step) * step
    return list(range(first, hi + 1, step))


# The amount slider's stops in euros: a booking is mostly small, so the steps widen as they rise.
# The last stop is no upper bound.
AMOUNT_STOPS = (0, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000)


# What a Trends bar stands for, carried to Search: months, the way the money went, a budget group
# and the accounts the chart counted.
_YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_ACCTS = re.compile(r"^\d+(,\d+)*$")
_GROUP = re.compile(r"^[a-z0-9_-]{1,40}$")


def drill_of(params) -> dict:
    """The Trends filters among a request's fields, each kept only when well formed."""
    want = {}
    for k, ok in (("from", _YM.match), ("to", _YM.match), ("way", ("in", "out").__contains__),
                  ("group", _GROUP.match), ("acct", _ACCTS.match)):
        v = (params.get(k) or "").strip()
        if v and ok(v):
            want[k] = v
    if "from" in want and "to" in want and want["from"] > want["to"]:
        want["from"], want["to"] = want["to"], want["from"]
    return want


def _amount_word(t, i: int) -> str:
    return t("sr.any") if i == len(AMOUNT_STOPS) - 1 else whole_euros(AMOUNT_STOPS[i] * 100) + " €"


def drill_href(base: str, **f) -> str:
    return f"{base}/search?" + urlencode({k: v for k, v in f.items() if v})


def search_fields(q: str, least: int, most: int, drill: dict | None = None) -> dict:
    """A search's fields that differ from the default: the way back after a category change."""
    want: dict = {"q": q} if q else {}
    want.update(drill or {})
    if least:
        want["least"] = least
    if most < len(AMOUNT_STOPS) - 1:
        want["most"] = most
    return want


def amount_range(t, least: int, most: int) -> str:
    """Two sliders over AMOUNT_STOPS, the amount either way the money went. Each says its amount;
    app.js keeps it current while it moves, and Show sends it."""
    last = len(AMOUNT_STOPS) - 1
    say = lambda i: _amount_word(t, i)  # noqa: E731
    stops = e("|".join(say(i) for i in range(last + 1)))
    one = lambda name, i, label: (  # noqa: E731
        f'<label class="amt"><span>{label}</span><input type="range" name="{name}" min="0" max="{last}" step="1" '
        f'value="{i}" data-stops="{stops}"><output>{e(say(i))}</output></label>')
    return f'<fieldset class="amounts"><legend>{t("sr.amount")}</legend>{one("least", least, t("sr.least"))}{one("most", most, t("sr.most"))}</fieldset>'


def filter_chips(t, base: str, conn, q: str, least: int, most: int, drill: dict, groups: dict) -> str:
    """The Trends filters a search carries, one chip each; its × drops that filter and keeps the rest."""
    if not drill:
        return ""
    labels = store.short_names(store.accounts(conn))
    lo, hi = drill.get("from") or drill.get("to"), drill.get("to") or drill.get("from")
    parts = []
    if lo:
        parts.append((("from", "to"), month_name(t, lo) if lo == hi else f"{month_name(t, lo)} – {month_name(t, hi)}"))
    if "way" in drill:
        parts.append((("way",), t("chart." + drill["way"])))
    if "group" in drill:
        g = drill["group"]
        parts.append((("group",), t("sr.group", name=store.named(t, "group", g, groups.get(g, g)))))
    if "acct" in drill:
        names = [labels.get(int(a)) for a in drill["acct"].split(",")]
        parts.append((("acct",), ", ".join(n for n in names if n) or t("sr.no_account")))
    chips = []
    for keys, label in parts:
        rest = search_fields(q, least, most, {k: v for k, v in drill.items() if k not in keys})
        chips.append(f'<li><span>{e(label)}</span><a href="{e(base)}/search?{e(urlencode(rest))}" '
                     f'aria-label="{e(t("sr.drop", what=label))}">×</a></li>')
    return f'<ul class="filters" aria-label="{t("sr.filters")}">{"".join(chips)}</ul>'


def account_chips(t, base: str, accts: list[dict], shown: frozenset, query: str, names: dict[int, str],
                  path: str = "trends") -> str:
    """One chip per account of `accts`: pressed, the page counts it; pressed again, it is left out.
    A form each, so the choice works without JavaScript and is kept per person; app.js redraws the
    charts in place. `names` are store.short_names of every account."""
    chips = []
    for a in accts:
        on = a["id"] in shown
        chips.append(
            f'<form method="post" action="{e(base)}/{path}/accounts/{a["id"]}">'
            f'<input type="hidden" name="q" value="{e(query)}">'
            f'<button type="submit" class="acct-chip" aria-pressed="{"true" if on else "false"}" '
            f'title="{e(store.account_label(a))} · {e(a["name"])} · {t("role." + a["role"])}">'
            f'{e(names[a["id"]])}</button></form>')
    if not chips:
        return ""
    return f'<div class="acct-chips" role="group" aria-label="{t("tr.accounts")}">{"".join(chips)}</div>'


def completeness(t, rows: list[dict]) -> str:
    """What is missing: per account one year of months, green where statements cover the month and
    red where a day is uncovered. The years sit side by side in a track that swipes, the latest in
    view; ‹ and › step a year (app.js)."""
    cards = []
    for r in rows:
        years = []
        for y in r["years"]:
            dots = []
            for m in range(1, 13):
                ym = f"{y}-{m:02d}"
                st = r["months"].get(ym, "none")
                say = f'{month_name(t, ym)}: {t("dc." + st)}'
                dots.append(f'<li class="dc-{st}" title="{e(say)}"><span class="sr-only">{e(say)}</span>'
                            f'<span aria-hidden="true">{e(month_name(t, ym)[:1])}</span></li>')
            years.append(f'<div class="dc-year"><span class="dc-y num">{y}</span><ol class="dc-months">{"".join(dots)}</ol></div>')
        cards.append(f'<li class="dc-acct"><div class="dc-head"><span class="n" title="{e(r["label"])}">{e(r["short"])}</span>'
                     f'<span class="faint">{t("role." + r["role"])}</span>'
                     f'<button type="button" class="dc-step" data-step="-1" aria-label="{t("dc.prev")}">‹</button>'
                     f'<button type="button" class="dc-step" data-step="1" aria-label="{t("dc.next")}">›</button></div>'
                     f'<div class="dc-track" tabindex="0" aria-label="{e(t("dc.years", name=r["short"]))}">{"".join(years)}</div></li>')
    return f'<section id="completeness"><p class="faint">{t("dc.note")}</p><ul class="dc-list">{"".join(cards)}</ul></section>'


def flow_peak(cash: dict) -> int:
    """The largest month in or out, in cents, rounded up to half a gridline: the flow chart's fixed top."""
    top = max([abs(v) for l in cash["lines"] if l["currency"] == "EUR" for _, v in l["points"]] + [0])
    if not top:
        return 0
    ticks = _ticks(0, top)
    step = max((ticks[1] if len(ticks) > 1 else top) // 2, 1)
    return -(-top // step) * step


W, H, L, B = 640, 260, 80, 32   # a chart's box, and the room its axes take on the left and below


def bins(t, span: list[str]) -> list[dict]:
    """The bars of a range of months: a bar per month up to two years, per quarter up to five, per year
    beyond. `axis` is the label below it, '' where a label would crowd the next; January and a year's first
    quarter carry the year once the range is longer than twelve months."""
    n = len(span)
    grain = "month" if n <= 24 else "quarter" if n <= 60 else "year"
    out: list[dict] = []
    for ym in span:
        q = (int(ym[5:7]) + 2) // 3
        key = ym if grain == "month" else ym[:4] + (f"-{q}" if grain == "quarter" else "")
        if not out or out[-1]["key"] != key:
            name = month_name(t, ym) if grain == "month" else t("chart.quarter_of", q=q, y=ym[:4]) if grain == "quarter" else ym[:4]
            out.append({"key": key, "name": name, "grain": grain, "months": []})
        out[-1]["months"].append(ym)
    step = -(-len(out) // 11)
    for i, x in enumerate(out):
        ym = x["months"][0]
        m = int(ym[5:7])
        if grain == "month":
            x["axis"] = month_name(t, ym)[:3] if n <= 12 else ym[:4] if m == 1 else month_name(t, ym)[:3] if m % 3 == 1 else ""
        elif grain == "quarter":
            x["axis"] = ym[:4] if m <= 3 else ""
        else:
            x["axis"] = ym[:4] if i % step == 0 else ""
    return out


def month_marks(t, span: list[str]) -> list[tuple[str, str]]:
    """The time axis of a line: (month, label). Every third month up to a year; then January as its year
    with the quarters (to two years) or July (to three) between; then years alone, at most about ten."""
    n = len(span)
    if n <= 12:
        return [(ym, month_name(t, ym)[:3]) for ym in span[::3]]
    between = (4, 7, 10) if n <= 24 else (7,) if n <= 36 else ()
    step = -(-n // 132)
    return [(ym, ym[:4] if ym[5:] == "01" else month_name(t, ym)[:3]) for ym in span
            if (ym[5:] == "01" and int(ym[:4]) % step == 0) or int(ym[5:]) in between]


def plot(svg: str, words: str, tip: dict) -> str:
    """A chart's drawing with the values app.js reads for the crosshair: `tip` holds what is drawn, no more."""
    return (f'<div class="plot"><svg viewBox="0 0 {W} {H}" role="img" aria-label="{e(words)}" '
            f'data-tip="{e(json.dumps(tip, separators=(",", ":"), ensure_ascii=False))}">{svg}</svg></div>')


def flow_chart(t, cash: dict, top: int = 0, drill=None) -> str:
    """Money in and out as paired bars, out drawn upward too: a reader compares heights, not signs. A bar
    is a month, a quarter or a year (`bins`). Labels sit in the SVG with a fixed aspect, so they keep their
    size. `top` is the monthly scale: the household's largest month ever, so a bar keeps its height
    whichever range is picked; quarters and years have their own. With `drill(from, to, way)`, a bar and its
    column above lead to those months' bookings in Search."""
    span = series.months(cash["from"], cash["to"])
    got = {(l["key"], ym): v for l in cash["lines"] if l["currency"] == "EUR" for ym, v in l["points"]}
    bars = bins(t, span)
    grain = bars[0]["grain"]
    ins = [sum(got.get(("in", ym), 0) for ym in x["months"]) for x in bars]
    outs = [-sum(got.get(("out", ym), 0) for ym in x["months"]) for x in bars]
    if not max(ins + outs + [0]):
        return f'<p class="faint">{t("flow.empty")}</p>'
    top = max(ins + outs + ([top] if grain == "month" else []))
    slot = (W - L) / len(bars)
    bw = slot * 0.36
    y = lambda v: H - B - (H - B - 20) * v / top  # noqa: E731
    href = lambda i, way: drill(bars[i]["months"][0], bars[i]["months"][-1], way)  # noqa: E731
    out = []
    for tick in _ticks(0, top):
        out.append(f'<line class="grid" x1="{L}" x2="{W}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
                   f'<text class="ax" x="{L - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{e(whole_euros(tick))}</text>')
    for i, one in enumerate(bars):
        x = L + i * slot + slot * 0.12
        for j, (v, cls, way) in enumerate(((ins[i], "t-3", "in"), (outs[i], "t-0", "out"))):
            if not v:
                continue
            bar = f'<rect class="{cls}" x="{x + j * bw:.1f}" y="{y(v):.1f}" width="{bw:.1f}" height="{H - B - y(v):.1f}"/>'
            if drill:
                # the whole column is the target: a small month is still a finger wide
                say = e(f'{one["name"]}, {t("chart." + way)} {eur(v)}')
                bar = (f'<a href="{e(href(i, way))}" class="drill" data-bin="{i}" aria-label="{say}"><title>{say}</title>'
                       f'<rect class="hit" x="{x + j * bw:.1f}" y="20" width="{bw:.1f}" height="{H - B - 20}"/>{bar}</a>')
            out.append(bar)
        if one["axis"]:
            out.append(f'<text class="ax" x="{L + i * slot + slot / 2:.1f}" y="{H - 6}" text-anchor="middle">{e(one["axis"])}</text>')
    cell = lambda i, v, way: (f'<a href="{e(href(i, way))}">{e(eur(v))}</a>' if drill and v else e(eur(v)))  # noqa: E731
    rows = "".join(f'<tr><th scope="row">{e(one["name"])}</th><td class="num">{cell(i, ins[i], "in")}</td>'
                   f'<td class="num">{cell(i, outs[i], "out")}</td><td class="num">{e(eur(ins[i] - outs[i], True))}</td></tr>'
                   for i, one in enumerate(bars))
    words = t("flow.aria", a=month_name(t, span[0]), b=month_name(t, span[-1]))
    tip = {"kind": "bars", "left": L, "names": [t("chart.in"), t("chart.out"), t("chart.left")], "tones": [3, 0],
           "bins": [[one["name"], ins[i], outs[i]] + ([href(i, "in"), href(i, "out")] if drill else []) for i, one in enumerate(bars)]}
    per = f'<li class="faint">{t("chart.per_" + grain)}</li>' if grain != "month" else ""
    return (f'<figure class="chart">{plot("".join(out), words, tip)}'
            f'<ul class="legend"><li><span class="swatch t-3"></span>{t("chart.in")}</li><li><span class="swatch t-0"></span>{t("chart.out")}</li>{per}</ul>'
            f'<details><summary>{t("chart.figures")}</summary><table class="figs"><thead><tr><th>{t("chart." + grain)}</th><th>{t("chart.in")}</th><th>{t("chart.out")}</th>'
            f'<th>{t("chart.left")}</th></tr></thead><tbody>{rows}</tbody></table></details></figure>')


def balance_chart(t, bal: dict, names: dict, empty: str = "", what: str = "") -> str:
    """Each account's balance as a step line over the window: it holds its level between bookings.
    `names` are the chips' (store.short_names), so the legend and the chips call an account alike."""
    lines = [{**l, "key": names.get(l["account"], l["key"])} for l in bal["lines"] if l["currency"] == "EUR" and l["points"]]
    if not lines:
        return f'<p class="faint">{e(empty or t("bal.empty"))}</p>'
    d0, d1 = dt.date.fromisoformat(bal["from"]), dt.date.fromisoformat(bal["to"])
    days = max((d1 - d0).days, 1)
    vals = [v for l in lines for _, v in l["points"]]
    lo, hi = min(vals + [0]), max(vals + [0])
    hi = hi if hi > lo else lo + 100
    x = lambda d: L + (W - L) * (dt.date.fromisoformat(d) - d0).days / days  # noqa: E731
    y = lambda v: H - B - (H - B - 20) * (v - lo) / (hi - lo)  # noqa: E731
    out = []
    for tick in _ticks(lo, hi):
        out.append(f'<line class="grid{" zero" if tick == 0 else ""}" x1="{L}" x2="{W}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
                   f'<text class="ax" x="{L - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{e(whole_euros(tick))}</text>')
    marks = month_marks(t, series.months(bal["from"], bal["to"]))
    if (d1 - d0).days > 366:   # a rule at each labelled year
        out += [f'<line class="grid" x1="{x(ym + "-01"):.1f}" x2="{x(ym + "-01"):.1f}" y1="20" y2="{H - B}"/>'
                for ym, _ in marks if ym[5:] == "01" and ym + "-01" > bal["from"]]
    legend, dotted, tips = [], False, []
    for i, l in enumerate(lines):
        # A step from one day to the next is dotted where no statement covers it (series.balance's gaps).
        gaps = l.get("gaps") or []
        loose = lambda a, z: any(g0 <= z and a <= g1 for g0, g1 in gaps)  # noqa: E731
        runs, prev, prev_d = [], None, None
        for d, v in l["points"] + [[bal["to"], None]]:
            if prev is not None:
                gap = loose(prev_d, d)
                if not runs or runs[-1][0] != gap:
                    runs.append((gap, [f"{x(prev_d):.1f},{y(prev):.1f}"]))
                runs[-1][1].append(f"{x(d):.1f},{y(prev):.1f}")
                if v is not None:
                    runs[-1][1].append(f"{x(d):.1f},{y(v):.1f}")
            if v is not None:
                prev, prev_d = v, d
        if not runs:
            runs = [(loose(prev_d, prev_d), [f"{x(prev_d):.1f},{y(prev):.1f}", f"{W:.1f},{y(prev):.1f}"])]
        for gap, pts in runs:
            out.append(f'<polyline class="line t-{i % 5}{" gap" if gap else ""}" points="{" ".join(pts)}"/>')
            dotted |= gap
        nth = lambda d: (dt.date.fromisoformat(d) - d0).days  # noqa: E731
        tips.append({"name": l["key"], "tone": i % 5, "points": [[nth(d), v] for d, v in l["points"]],
                     "gaps": [[nth(a), nth(z)] for a, z in gaps]})
        legend.append(f'<li><span class="swatch t-{i % 5}"></span>{e(l["key"])} <span class="num">{e(eur(prev))}</span></li>')
    if dotted:
        legend.append(f'<li class="faint">{t("bal.gap")}</li>')
    for ym, word in marks:
        if x(ym + "-01") <= W - 44:   # room for the word
            out.append(f'<text class="ax" x="{x(ym + "-01"):.1f}" y="{H - 6}" text-anchor="start">{e(word)}</text>')
    words = f"{what or t('bal.what')}: " + ", ".join(f'{l["key"]} {eur(l["points"][-1][1])}' for l in lines)
    tip = {"kind": "lines", "left": L, "from": bal["from"], "days": days, "top": 20, "bottom": H - B, "lo": lo, "hi": hi,
           "gap": t("chart.no_statement"), "lines": tips}
    return (f'<figure class="chart">{plot("".join(out), words, tip)}'
            f'<ul class="legend">{"".join(legend)}</ul></figure>')


def group_bars(t, out: dict, names: dict, drill=None) -> str:
    """Money out over the window per budget group, largest first, as one bar each; with `drill(group)`
    a row leads to the group's bookings in Search."""
    tot: dict[str, int] = {}
    for l in out["lines"]:
        if l["currency"] == "EUR":
            tot[l["key"]] = -sum(v for _, v in l["points"])
    tot = {g: v for g, v in tot.items() if v > 0}
    if not tot:
        return f'<p class="faint">{t("bars.empty")}</p>'
    top = max(tot.values())
    rows = []
    for i, (g, v) in enumerate(sorted(tot.items(), key=lambda kv: -kv[1])):
        w = max(round(1000 * v / top), 4)
        inner = (f'<span class="n">{e(store.named(t, "group", g, names.get(g, g)))}</span><span class="a num">{e(eur(v))}</span>'
                 f'<svg class="hbar" viewBox="0 0 1000 8" preserveAspectRatio="none" aria-hidden="true">'
                 f'<rect class="t-{i % 5}" x="0" y="0" width="{w}" height="8"/></svg>')
        rows.append(f'<li><a class="drill-row" href="{e(drill(g))}">{inner}</a></li>' if drill else f'<li>{inner}</li>')
    return f'<ul class="groups bars">{"".join(rows)}</ul>'


KIND = ("buy", "sell", "dividend", "interest", "fee")   # a trade's kind: the form posts these words
SOURCE = ("statement", "trade", "manual", "exchange")


def fetch_note(t, r: dict) -> str:
    """The last exchange fetch in one line: how many held securities got a price, and which venue failed."""
    when = dt.datetime.fromtimestamp(r["at"]).strftime("%d.%m.%Y %H:%M")
    s = t("fetch.note", when=when, priced=len(r["priced"]), held=r["held"])
    days = sorted({p["on_date"] for p in r["priced"]})
    if days:
        s += t("fetch.day", day=day(days[-1]))
    bad = [v["venue"] for v in r["venues"] if v.get("error")]
    return s + (t("fetch.bad", venues=", ".join(bad)) if bad else ".")


def price_text(t, p: int | None) -> str:
    if p is None:
        return t("price.none")
    fraction = f"{p % 10000:04d}".rstrip("0").ljust(2, "0")
    return f"{whole_euros(p // 100)},{fraction}\u00a0€"


def holding_list(t, hs: list[dict]) -> str:
    items = []
    for h in hs:
        if not h["quantity_micro"]:
            continue
        gain = (f'<span>{t("hold.gain", gain=num(h["unrealised_cents"], True))}</span>' if h["unrealised_cents"] is not None else "")
        if h["price_e4"] is not None:
            on = f'<span class="num">{e(day(h["price_on"]))}</span>'
            src = e(t("price.src." + h["price_source"]))
            price = f'<span>{t("hold.price", price=e(price_text(t, h["price_e4"])), day=on, source=src)}</span>'
        else:
            price = f'<span>{t("hold.no_price_yet")}</span>'
        qty = f'<span class="num">{e(h["quantity"])}</span>'
        items.append(f'<li><span class="line"><span class="cp">{e(h["name"])}</span>'
                     f'{num(h["value_cents"]) if h["value_cents"] is not None else ""}</span>'
                     f'<span class="line sub"><span>{t("hold.units", qty=qty)}</span><span>{e(h["isin"] or t("hold.no_isin"))}</span>'
                     f'<span>{e(h["account"])}</span></span><span class="line sub">{price}{gain}</span></li>')
    return f'<ul class="list plan">{"".join(items)}</ul>' if items else f'<p class="empty">{t("hold.none")}</p>'


def form_cents(t, v: str | None, what: str) -> int:
    """A euro figure typed in a form ("1500", "1.500,00", "1500.00") as positive cents. `what` is the
    key of the field's name in the string table (what.*)."""
    s = (v or "").strip().replace(" ", "")
    if "," in s:   # German: 1.500,00
        s = s.replace(".", "").replace(",", ".")
    a = proposal._amount(s)
    c = abs(proposal.cents(a)) if a is not None else 0
    if not c:
        raise errors.Invalid(t("err.cents", what=t("what." + what)))
    return c


def form_day(t, v: str | None, what: str, required: bool = True) -> str | None:
    """A day typed day-first (15.11.2026, 15112026, 15/11/2026) as ISO. A text field, not a native
    date input: that one follows the device region (hmkit blocks/i18n.md, locale-check)."""
    import re
    s = (v or "").strip()
    if not s:
        if required:
            raise errors.Invalid(t("err.day", what=t("what." + what)))
        return None
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:2]}.{s[2:4]}.{s[4:]}"
    m = re.fullmatch(r"(\d{1,2})[.,/ -](\d{1,2})[.,/ -](\d{4})", s)
    try:
        if m:
            return dt.date(int(m[3]), int(m[2]), int(m[1])).isoformat()
        return dt.date.fromisoformat(s).isoformat()
    except ValueError:
        raise errors.Invalid(t("err.day", what=t("what." + what))) from None


def form_rate(t, v: str | None) -> int:
    """"3.45" or "3,45" percent as thousandths of a percent."""
    from decimal import Decimal, InvalidOperation
    try:
        r = Decimal((v or "").strip().replace(",", ".")) * 1000
    except InvalidOperation:
        raise errors.Invalid(t("err.rate")) from None
    if r != r.to_integral_value():
        raise errors.Invalid(t("err.rate_decimals"))
    return int(r)


def loan_list(t, base: str, conn) -> str:
    """The Plan page's loans: what is left today, the fixed-rate end and what is left then."""
    b = e(base)
    items = []
    for x in loans.all_loans(conn):
        if x["fixed_until"]:
            on = f'<span class="num">{e(day(x["fixed_until"]))}</span>'
            left = f'<span class="num">{e(eur(x["remaining_at_fixed_end"]))}</span>'
            fixed = f'<span>{t("loans.fixed", on=on, left=left)}</span>'
        else:
            fixed = ""
        items.append(f'<li id="l{x["id"]}"><a class="row-link" href="{b}/loans/{x["id"]}">'
                     f'<span class="line"><span class="cp">{e(x["name"])}</span>{num(-x["remaining_today"])}</span>'
                     f'<span class="line sub"><span>{e(x["lender"])}</span>{fixed}</span></a></li>')
    accts = "".join(f'<option value="{a["id"]}">{e(a["name"])}</option>'
                    for a in conn.execute("SELECT id, name FROM fin_account WHERE kind IN ('bank', 'cash') ORDER BY id"))
    field = lambda n, label, attrs="": (f'<div class="field"><label for="ln-{n}">{label}</label>'  # noqa: E731
                                        f'<input id="ln-{n}" name="{n}" {attrs}></div>')
    dd = t("form.day_ph")
    form = (f'<details class="add" id="add-loan"><summary>{t("loans.add")}</summary>'
            f'<form method="post" action="{b}/loans">'
            + field("name", t("ln.name"), f'required placeholder="{t("ln.name_ph")}"') + field("lender", t("ln.lender"), "required")
            + field("principal", t("ln.principal"), 'inputmode="decimal" required')
            + field("rate", t("ln.rate"), 'inputmode="decimal" required placeholder="3.45"')
            + field("instalment", t("ln.instalment"), 'inputmode="decimal" required')
            + field("first_on", t("ln.first"), f'inputmode="numeric" placeholder="{dd}" autocomplete="off" required')
            + field("fixed_until", t("ln.fixed_until"), f'inputmode="numeric" placeholder="{dd}" autocomplete="off"')
            + f'<div class="field"><label for="ln-acct">{t("ln.paid_from")}</label><select id="ln-acct" name="account_id">'
              f'<option value="">{t("ln.not_planned")}</option>{accts}</select></div>'
            f'<div class="field"><label for="ln-kind">{t("ln.kind")}</label><select id="ln-kind" name="kind">'
            f'<option value="mortgage">{t("ln.mortgage")}</option><option value="loan">{t("ln.loan")}</option></select></div>'
            f'<button class="btn">{t("common.add")}</button></form></details>')
    listing = f'<ul class="list plan">{"".join(items)}</ul>' if items else f'<p class="faint">{t("loans.none")}</p>'
    return f'<section id="loans"><h2>{t("loans.h")}</h2>{listing}{form}</section>'


def payment_form(t, base: str, conn) -> str:
    """A payment the history cannot show yet: a yearly insurance before its first booking, a new
    subscription. It joins the plan as the person's own row."""
    b = e(base)
    accts = "".join(f'<option value="{a["id"]}">{e(a["name"])}</option>'
                    for a in conn.execute("SELECT id, name FROM fin_account WHERE kind IN ('bank', 'cash') ORDER BY id"))
    if not accts:
        return ""
    groups = "".join(f'<option value="{g}">{e(store.named(t, "group", g, n))}</option>' for g, n in store.plugin(conn).GROUPS)
    cad = "".join(f'<option value="{k}">{t("cad." + k)}</option>' for k in CADENCE)
    return (f'<details class="add" id="add-payment"><summary>{t("pay.add")}</summary>'
            f'<form method="post" action="{b}/plan">'
            f'<div class="field"><label for="ap-cp">{t("pay.to")}</label><input id="ap-cp" name="counterparty" required></div>'
            f'<div class="field"><label for="ap-a">{t("pay.amount")}</label><input id="ap-a" name="amount" inputmode="decimal" required></div>'
            f'<div class="field"><label for="ap-c">{t("plan.how_often")}</label><select id="ap-c" name="cadence">{cad}</select></div>'
            f'<div class="field"><label for="ap-d">{t("pay.next_on")}</label><input id="ap-d" name="first_on" inputmode="numeric" placeholder="{t("form.day_ph")}" autocomplete="off" required></div>'
            f'<div class="field"><label for="ap-g">{t("pay.group")}</label><select id="ap-g" name="group">{groups}</select></div>'
            f'<div class="field"><label for="ap-acct">{t("pay.from")}</label><select id="ap-acct" name="account_id">{accts}</select></div>'
            f'<button class="btn">{t("common.add")}</button></form></details>')


def watch_list(t, items: list[dict]) -> str:
    """The Watch card: regulation news HMC routed here (news.py), newest first, each with its links.
    A model-written text says so, in the words of the note's own language."""
    rows = []
    for n in items:
        links = "".join(f'<li><a href="{e(s["url"])}" rel="noopener noreferrer">{e(s["title"] or s["url"])}</a>'
                        + (f' <span class="faint">{e(s["feed"])}</span>' if s["feed"] else "") + "</li>"
                        for s in n["sources"])
        by = f'<span class="chip quiet">{t("watch.machine")}</span>' if n["machine_written"] else ""
        rows.append(f'<li id="watch-{n["id"]}" lang="{e(n["language"])}"><h3>{e(n["headline"])}</h3>'
                    f'<p>{e(n["summary"])}</p>'
                    f'<p class="meta faint"><span class="num">{e(day(dt.datetime.fromtimestamp(n["published"]).date().isoformat()))}</span> {by}</p>'
                    f'<ul class="srcs">{links}</ul></li>')
    return (f'<section id="watch"><h2>{t("watch.h")}</h2><ul class="card watch">{"".join(rows)}</ul></section>'
            if rows else "")


def doc_state(t, d) -> str:
    """A document's state in words: accepted ones are quiet, the others say what they wait for."""
    if d["state"] == "accepted":
        return t("doc.state.accepted_auto" if d["accepted_by"] == "auto" else "doc.state.accepted")
    return t("doc.state." + d["state"])


def kind_name(t, kind: str, fallback: str) -> str:
    return t("doc.kind." + kind) if kind in KINDS else fallback


def doc_row(t, base: str, d, accounts: dict[int, str]) -> str:
    sub = " · ".join(x for x in (kind_name(t, d["kind"], t("doc.kind.other")), doc_state(t, d)) if x)
    # a label with a date in it (a statement's period, a sender and its date) needs none beside it
    shown = "" if d["doc_date"] or d["period_from"] else when(d["added_at"])[:10]
    return (f'<li><a class="row-link" href="{e(base)}/documents/{d["id"]}"><span class="line">'
            f'<span class="t">{e(store.doc_label(d, t, account=accounts.get(d["account_id"])))}</span><span class="num d">{e(shown)}</span></span>'
            f'<span class="line sub"><span>{e(sub)}</span></span></a></li>')


def routes(r: APIRouter, base: str, person, take) -> None:
    b = base
    lang = translate

    def same_site(request: Request) -> None:
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "cross-site form refused")

    def back(path: str, msg: str, frag: str = "") -> RedirectResponse:
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{b}/{path}{sep}{urlencode({'msg': msg})}{frag}", status_code=303)

    async def form_of(request: Request) -> dict:
        same_site(request)
        raw = (await request.body()).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    # --- Month ---------------------------------------------------------------------------------

    def needs(t, conn, now: dt.date) -> list[str]:
        """What needs a look, one line each, to the paper or the page it is about. A reminder inside the next
        14 days is left to the month's figures; a later one (a notice period) is listed, without a link when it
        came from no paper."""
        look = []
        horizon = (now + dt.timedelta(days=budget.DUE_DAYS)).isoformat()
        for it in store.attention(conn, now, t):
            kind, _, rest = it["id"].partition(":")
            if kind == "reminder":
                row = conn.execute("SELECT on_date FROM reminder WHERE id = ?", (int(rest),)).fetchone()
                if row and row["on_date"] <= horizon:
                    continue
            url = store.attention_url(conn, it["id"])
            href = e(url if url.startswith("/") else f"{b}/{url}") if url else None
            words = f'<span class="w">{e(it["text"])}</span>'
            look.append(f'<li><a href="{href}">{words}<span class="go" aria-hidden="true">›</span></a></li>' if href
                        else f'<li><span class="row-link">{words}</span></li>')
        return look

    def group(title: str, inner: str, extra: str = "") -> str:
        """A titled part of a list; its title follows the reader into the header (bars.js)."""
        return f'<section{extra}><h2 class="group" data-context="{e(title)}">{e(title)}</h2>{inner}</section>'

    @r.get("/papers", response_class=HTMLResponse)
    def papers_page(request: Request, kind: str = "", order: str = "", after: int = 0, msg: str = "", sub: str = Depends(person)):
        """What needs a look, then every document by month, or by sender."""
        t = lang(request)
        conn = request.app.state.conn
        kind, order, after = kind if kind in KINDS else "", "sender" if order == "sender" else "", max(0, after)
        docs = conn.execute("SELECT * FROM document WHERE state != 'discarded'").fetchall()
        held = [k for k in KINDS if any(d["kind"] == k for d in docs)]

        def on(d) -> str:
            """The day a paper belongs to: its own, the middle of its period (a June statement that closes on 3 July
            is June's), else the day it came."""
            if d["doc_date"] or not d["period_from"]:
                return d["doc_date"] or dt.date.fromtimestamp(d["added_at"]).isoformat()
            a, z = dt.date.fromisoformat(d["period_from"]), dt.date.fromisoformat(d["period_to"] or d["period_from"])
            return (a + (z - a) / 2).isoformat()
        docs = sorted((d for d in docs if not kind or d["kind"] == kind), key=lambda d: (on(d), d["id"]), reverse=True)
        if order:
            docs.sort(key=lambda d: (not d["counterparty"], (d["counterparty"] or "").casefold()))
        href = lambda **q: f"{b}/papers" + (f"?{urlencode(got)}" if (got := {k: v for k, v in {"kind": kind, "order": order, **q}.items() if v}) else "")  # noqa: E731
        groups: dict[str, list] = {}
        for d in docs[after:after + PAPERS]:
            groups.setdefault((d["counterparty"] or t("doc.no_sender")) if order else month_name(t, on(d)[:7]), []).append(d)
        look = needs(t, conn, budget.today()) if not kind and not after else []
        accounts = store.account_labels(conn)
        body = (group(t("home.needs_n", n=len(look)), f'<ul class="look">{"".join(look)}</ul>') if look else "") + "".join(
            group(name, f'<ul class="list quiet-list">{"".join(doc_row(t, b, d, accounts) for d in some)}</ul>') for name, some in groups.items())
        if len(docs) > after + PAPERS:
            body += f'<p><a class="btn" href="{e(href(after=after + PAPERS))}">{t("doc.older")}</a></p>'
        k = bars(t)
        menu = (k.link(t("doc.all"), href(kind=""), on=not kind) + "".join(k.link(t("doc.kinds." + x), href(kind=x), on=x == kind) for x in held)
                + k.RULE + k.link(t("tax.for_year"), f"{b}/tax") + k.RULE
                + k.link(t("doc.newest"), href(order=""), on=not order) + k.link(t("doc.by_sender"), href(order="sender"), on=bool(order)))
        what = t("doc.kinds." + kind) if kind else t("doc.all")
        return page(t, b, t("nav.papers"), "papers", body or nothing(t, b, t("doc.none_h"), t("home.recent_empty")), msg, who=sub,
                    context=f'{what}, {t("doc.by_sender" if order else "doc.newest").lower()}',
                    options=k.menu("options", t("nav.options"), menu, dot=bool(kind or order)))

    @r.get("/papers/new", response_class=HTMLResponse)
    def papers_new(request: Request, sub: str = Depends(person)):
        """The sheet behind the plus without a script: iOS offers its Photos, Files and Scan here as well."""
        t = lang(request)
        body = (f'<form method="post" action="{e(b)}/upload" enctype="multipart/form-data" class="send">'
                f'<div class="field"><label for="up">{t("upload.which")}</label><input id="up" type="file" name="file" accept="{ACCEPT}" multiple required></div>'
                f'<button class="btn btn-primary">{t("upload.send")}</button></form><p class="faint">{t("home.recent_empty")}</p>')
        return page(t, b, t("upload.menu"), "papers", body, who=sub, back="papers")

    @r.get("/missing", response_class=HTMLResponse)
    def missing_page(request: Request, sub: str = Depends(person)):
        t = lang(request)
        conn = request.app.state.conn
        rows = store.completeness(conn, store.accounts(conn), budget.today())
        n = store.months_missing(rows)
        return page(t, b, t("dc.title"), "trends", completeness(t, rows) if rows else nothing(t, b, t("doc.none_h"), t("home.recent_empty")),
                    who=sub, back="", context=t("dc.missing", n=n) if rows else "")

    @r.post("/upload")
    async def upload(request: Request, sub: str = Depends(person)):
        t = lang(request)
        same_site(request)
        if int(request.headers.get("content-length") or 0) > 20 * reader.MAX_BYTES:
            return back("papers", t("msg.too_much"))
        form = await request.form(max_part_size=reader.MAX_BYTES + 1)
        files = [f for f in form.getlist("file") if not isinstance(f, str) and f.filename]
        if not files:
            return back("papers", t("msg.choose_file"))
        done, dup, refused = 0, 0, []
        for f in files:
            data = await f.read()
            mime = reader.mime_of(f.content_type, data)
            if mime not in reader.ACCEPTS or len(data) > reader.MAX_BYTES or not data:
                refused.append(f.filename)
                continue
            _, was = take(sub, data, mime, f.filename, None, "ui")
            dup += was
            done += not was
        parts = [t("up.sent", n=done) if done else "", t("up.dup", n=dup) if dup else "",
                 t("up.refused", names=", ".join(refused)) if refused else ""]
        return back("papers", "; ".join(x for x in parts if x) + ".")

    # --- Document ------------------------------------------------------------------------------

    @r.get("/documents/{did}", response_class=HTMLResponse)
    def document(request: Request, did: int, rows: int = 0, msg: str = "", sub: str = Depends(person)):
        t = lang(request)
        conn = request.app.state.conn
        raw = store.document(conn, did)
        d = store.doc_json(conn, raw)
        p = d["proposal"]
        data = p["data"] if p else None
        checks = d["checks"]
        failed = [c for c in checks or [] if not c["ok"]]
        label = store.doc_label(raw, t, account=store.account_labels(conn).get(raw["account_id"]))
        # the failure text is stored with the document, as it was written: English
        state = doc_state(t, d) + (f": {d['error']}" if d["state"] == "failed" and d["error"] else "")
        chk = lambda c: store.named(t, "chk", c["name"], c["name"])  # noqa: E731

        if d["state"] in ("waiting", "reading"):
            checked = (f'<section><h2>{t("doc.checks")}</h2><p class="faint">{t("doc.checks_wait")} '
                       f'<span id="wait-auto" hidden>{t("doc.wait_auto")}</span></p>'
                       f'<p><a class="btn" id="wait" data-state="{d["state"]}" data-doc="{e(b)}/api/documents/{did}" '
                       f'href="{e(b)}/documents/{did}">{t("doc.refresh")}</a></p></section>')
        elif checks:
            glyph = lambda c: (f'<span class="mk ok" role="img" aria-label="{t("mark.ok")}">✓</span>' if c["ok"]   # noqa: E731
                               else f'<span class="mk bad" role="img" aria-label="{t("mark.bad")}">✕</span>')
            # the check's detail is stored English, as it was run (store.statement_checks); its name is not
            items = "".join(f'<li class="{"ok" if c["ok"] else "failed"}">{glyph(c)}<span class="what">'
                            f'<b>{e(chk(c))}</b>{e(c["detail"])}</span></li>' for c in checks)
            checked = f'<section><h2>{t("doc.checks")}</h2><ul class="checks">{items}</ul></section>'
        else:
            checked = f'<section><h2>{t("doc.checks")}</h2><p class="faint">{t("doc.checks_none")}</p></section>'

        verdict = ""
        if p and p["state"] == "open" and d["state"] in ("proposed", "failed"):
            if failed:
                why = t("doc.why_failed", list=", ".join(store.named(t, "checkw", c["name"], c["name"]) for c in failed))
            elif d["state"] == "failed":
                why = t("doc.why_unreadable")
            else:
                why = t("doc.why_passed")
            accept = (f'<form method="post" action="{e(b)}/documents/{did}/accept">'
                      f'<button class="btn btn-primary">{t("doc.accept_anyway" if failed else "doc.accept")}</button></form>'
                      if d["state"] != "failed" else "")
            again = (f'<form method="post" action="{e(b)}/documents/{did}/read-again">'
                     f'<button class="btn">{t("doc.read_again")}</button></form>')
            verdict = (f'<section class="verdict"><b>{t("doc.needs_person")}</b><span>{e(why)}</span>'
                       f'<div class="row">{accept}{again}<button class="btn" id="discard-open" type="button">{t("doc.discard")}</button></div>'
                       f'<dialog class="confirm" id="discard"><p><b>{t("doc.discard_q")}</b> {t("doc.discard_note")}</p>'
                       f'<form method="post" action="{e(b)}/documents/{did}/discard" class="row">'
                       f'<button class="btn" id="discard-close" formmethod="dialog">{t("doc.cancel")}</button>'
                       f'<button class="btn btn-danger">{t("doc.discard")}</button></form></dialog></section>')

        a = conn.execute("SELECT name, institution FROM fin_account WHERE id = ?", (raw["account_id"],)).fetchone()
        acc = ", ".join(x for x in (a["institution"], a["name"]) if x) if a else ""
        bal = (data or {}).get("balances") or {}
        item = (data or {}).get("item") or {}
        trans = (data or {}).get("transactions") or []
        per = d["period"]
        via = raw["via"]
        facts = [(t("fact.kind"), kind_name(t, d["kind"], d["kind"])), (t("fact.state"), state),
                 (t("fact.date"), day(d["date"])),
                 (t("fact.period"), t("fact.period_val", a=day(per["from"]), b=day(per["to"])) if per else ""),
                 (t("fact.from"), d["counterparty"]), (t("fact.account"), acc),
                 (t("fact.opening"), amount(bal.get("opening"))), (t("fact.closing"), amount(bal.get("closing"))),
                 (t("fact.rows"), str(len(trans)) if trans else ""),
                 (t("fact.amount"), eur(d["amount"])), (t("fact.due"), day(d["due_on"] or item.get("due_on"))),
                 (t("fact.paid"), "" if d["payslip"] else _paid(conn, d["txn"])),
                 *_payslip_facts(conn, t, d["payslip"]),
                 (t("fact.category"), d["category"]),
                 (t("fact.file"), t("fact.file_val", name=d["filename"], kb=f"{d['size'] / 1024:.0f}")),
                 (t("fact.added"), " · ".join(x for x in (when(d["added_at"]), d["added_by"], t("via." + via) if via in VIA else "") if x)),
                 (t("fact.read_by"), p["model"] if p and p["model"] else ""),   # the models that read it, in order (worker.trail)
                 (t("fact.accepted"), f"{when(raw['accepted_at'])} · {t('doc.automatically') if d['accepted_by'] == 'auto' else d['accepted_by']}"
                                      if d["accepted_by"] else "")]
        attrs = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in facts if v)
        opener = (f'<a class="btn" href="{e(b)}/api/documents/{did}/file" target="_blank" rel="noopener">{t("doc.open_file")}</a>')
        path = store.files_dir(request.app.state.data_dir) / raw["sha256"]
        shown = ""
        if raw["mime"] in store.PICTURED and path.exists():
            shown = (f'<a href="{e(b)}/api/documents/{did}/file" target="_blank" rel="noopener"><img class="first-page" '
                     f'src="{e(b)}/api/documents/{did}/first-page" alt="{t("doc.first_page")}"></a>')
        elif raw["mime"] == "text/plain" and path.exists():
            with path.open("rb") as f:
                shown = f'<pre class="first-page">{e(f.read(FIRST_TEXT).decode("utf-8", "replace"))}</pre>'
        first = f'<section><h2>{t("doc.first_page")}</h2>{shown}<p>{opener}</p></section>' if shown else ""
        after = store.next_document(conn, did)
        onward = f'<a class="btn btn-quiet" href="{e(b)}/documents/{after}">{t("doc.next")} ›</a>' if after else ""

        table = ""
        if trans and rows:
            lines = "".join(
                f'<li><span class="num">{e(day_short(row["booking_date"]) if row["booking_date"] else "")}</span>'
                f'<span class="cp">{e(row["counterparty"] or row["purpose"] or "")}</span>'
                f'<span class="num">{e(amount(row["amount"]))}</span>'
                + (f'<span class="p">{e((row["purpose"] or "")[:120])}</span>' if row["counterparty"] and row["purpose"] else "") + "</li>"
                for row in trans)
            table = (f'<section id="rows"><h2>{t("fact.rows")}</h2><ul class="rows">{lines}</ul>'
                     f'<p><a href="{e(b)}/documents/{did}">{t("doc.hide_rows")}</a></p></section>')
        elif trans:
            table = (f'<p><a href="{e(b)}/documents/{did}?rows=1#rows">{t("doc.show_rows", n=len(trans))}</a></p>')

        body = ((f'<p class="onward">{onward}</p>' if onward else "") + f'{checked}{verdict}{first}'
                f'<section><h2>{t("doc.read")}</h2><dl class="attrs">{attrs}</dl></section>{table}' + ("" if first else f"<p>{opener}</p>"))
        return page(t, b, label, "papers", body, msg, who=sub, back="papers",
                    context=" · ".join(x for x in (kind_name(t, d["kind"], ""), doc_state(t, d)) if x))

    retry_waiting = store.retry_waiting   # a statement accepted by a person may be the one a waiting one was missing

    def open_proposal(t, conn, did: int) -> int:
        row = conn.execute("SELECT id FROM proposal WHERE document_id = ? AND state = 'open'", (did,)).fetchone()
        if not row:
            raise errors.Conflict(t("err.nothing_waiting"))
        return row[0]

    @r.post("/documents/{did}/accept")
    async def document_accept(request: Request, did: int, sub: str = Depends(person)):
        t = lang(request)
        await form_of(request)
        conn = request.app.state.conn
        try:
            res = store.accept(conn, sub, open_proposal(t, conn, did))
        except (errors.Invalid, errors.Conflict) as x:
            return back(f"documents/{did}", said(t, x))
        retry_waiting(conn)
        return back(f"documents/{did}", t("msg.accepted", stored=res["stored"], already=res["already"]))

    @r.post("/documents/{did}/read-again")
    async def document_read_again(request: Request, did: int, sub: str = Depends(person)):
        t = lang(request)
        await form_of(request)
        conn = request.app.state.conn
        try:
            store.read_again(conn, open_proposal(t, conn, did))
        except (errors.Invalid, errors.Conflict) as x:
            return back(f"documents/{did}", said(t, x))
        if request.app.state.worker:
            request.app.state.worker.wake()
        return back(f"documents/{did}", t("msg.reading_again"))

    @r.post("/documents/{did}/discard")
    async def document_discard(request: Request, did: int, sub: str = Depends(person)):
        t = lang(request)
        await form_of(request)
        conn = request.app.state.conn
        try:
            store.discard(conn, sub, open_proposal(t, conn, did))
        except (errors.Invalid, errors.Conflict) as x:
            return back(f"documents/{did}", said(t, x))
        return back("", t("msg.discarded"))

    # --- Plan ----------------------------------------------------------------------------------

    @r.get("/plan", response_class=HTMLResponse)
    def plan_page(request: Request, msg: str = "", all: str = "", order: str = "", sub: str = Depends(person)):
        t = lang(request)
        conn = request.app.state.conn
        names = dict(store.plugin(conn).GROUPS)
        items, every = [], store.plan(conn)
        counts = [x for x in every if x["active"] and not x["ended_on"]]
        rows = every if all else counts
        if order == "amount":
            rows = sorted(rows, key=lambda x: -abs(x["amount"]))
        elif order == "next":
            rows = sorted(rows, key=lambda x: (x["next_on"] or "9", x["counterparty"]))
        for x in rows:
            paused = "" if x["active"] else f'<span class="chip paused">{t("plan.paused")}</span>'
            mine = f'<span class="faint">{t("plan.edited")}</span>' if x["edited"] else ""
            cad = "".join(f'<option value="{k}"{" selected" if k == x["cadence"] else ""}>{t("cad." + k)}</option>'
                          for k in CADENCE)
            on = "".join(f'<option value="{k}"{" selected" if (k == "1") == x["active"] else ""}>{v}</option>'
                         for k, v in (("1", t("plan.opt_counts")), ("0", t("plan.opt_paused"))))
            next_on = f'<span class="num">{e(day(x["next_on"]))}</span>'
            last_on = f'<span class="num">{e(day(x["last_on"]))}</span>'
            items.append(
                f'<li id="p{x["id"]}"{"" if x["active"] else " class=off"}>'
                f'<span class="line"><span class="cp">{e(x["counterparty"])}</span>{num(x["amount"])}</span>'
                f'<span class="line sub"><span>{e(store.named(t, "group", x["group"], names.get(x["group"], x["group"])))}</span><span>{t("cad." + x["cadence"])}</span>'
                f'<span>{t("plan.ended", day=last_on) if x["ended_on"] else t("plan.next", day=next_on)}</span>{paused}{mine}</span>'
                f'<details class="edit"><summary>{t("plan.edit")}</summary>'
                f'<form method="post" action="{e(b)}/plan/{x["id"]}">'
                f'<div class="field"><label for="a{x["id"]}">{t("plan.amount")}</label>'
                f'<input id="a{x["id"]}" name="amount" inputmode="decimal" value="{abs(x["amount"]) // 100},{abs(x["amount"]) % 100:02d}" required></div>'
                f'<div class="field"><label for="c{x["id"]}">{t("plan.how_often")}</label><select id="c{x["id"]}" name="cadence">{cad}</select></div>'
                f'<div class="field"><label for="o{x["id"]}">{t("plan.in_plan")}</label><select id="o{x["id"]}" name="active">{on}</select></div>'
                f'<button class="btn">{t("plan.save")}</button></form></details></li>')
        # a quarterly or yearly payment counts with its share of a month
        share = lambda x: round(x["amount"] / {"monthly": 1, "quarterly": 3, "yearly": 12}[x["cadence"]])  # noqa: E731
        came, went = sum(share(x) for x in counts if x["amount"] > 0), sum(share(x) for x in counts if x["amount"] < 0)
        hidden = len(every) - len(counts)
        href = lambda **q: f"{b}/plan" + (f"?{urlencode(got)}" if (got := {k: v for k, v in {"all": all and "1", "order": order, **q}.items() if v}) else "")  # noqa: E731
        k = bars(t)
        if every:
            body = (f'<section><dl class="sums"><dt>{t("plan.in")}</dt><dd>{num(came)}</dd><dt>{t("plan.out")}</dt><dd>{num(-went)}</dd>'
                    f'<dt>{t("plan.left")}</dt><dd>{num(came + went)}</dd></dl><p class="faint">{t("plan.share")}</p></section>'
                    + group(t("plan.title"), f'<ul class="list plan">{"".join(items)}</ul>'
                            + (f'<p><a href="{e(href(all="1"))}">{t("plan.hidden", n=hidden)}</a></p>' if hidden and not all else "")
                            + f'<p class="faint">{t("plan.intro")}</p>' + payment_form(t, b, conn)))
        else:
            body = f'<section><h2 class="group">{t("plan.title")}</h2><p class="empty">{t("plan.empty")}</p>{payment_form(t, b, conn)}</section>'
        body += loan_list(t, b, conn)
        menu = (k.link(t("plan.only_active"), href(all=""), on=not all) + k.link(t("plan.also_ended"), href(all="1"), on=bool(all)) + k.RULE
                + "".join(k.link(t("plan.by_" + (o or "sender")), href(order=o), on=order == o) for o in ("", "amount", "next")))
        return page(t, b, t("nav.plan"), "plan", body, msg, who=sub, context=t("plan.context"),
                    options=k.menu("options", t("nav.options"), menu, dot=bool(all or order)))

    @r.post("/plan")
    async def plan_add(request: Request, _: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        try:
            acct = int(f.get("account_id") or 0)
            if not conn.execute("SELECT 1 FROM fin_account WHERE id = ?", (acct,)).fetchone():
                raise errors.Invalid(t("err.pick_account"))
            first = form_day(t, f.get("first_on"), "date")
            grp = f.get("group") if f.get("group") in dict(store.plugin(conn).GROUPS) else "other"
            pid = loans.plan_payment(conn, acct, (f.get("counterparty") or "").strip(),
                                     -form_cents(t, f.get("amount"), "amount"), f.get("cadence") or "", first, grp)
        except errors.Invalid as x:
            return back("plan", said(t, x), "#add-payment")
        return back("plan", t("msg.plan_added"), f"#p{pid}")

    @r.post("/loans")
    async def loan_add(request: Request, sub: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        try:
            x = loans.add(conn, {"name": f.get("name"), "lender": f.get("lender"), "kind": f.get("kind"),
                                 "principal_cents": form_cents(t, f.get("principal"), "borrowed"),
                                 "rate_milli": form_rate(t, f.get("rate")),
                                 "instalment_cents": form_cents(t, f.get("instalment"), "instalment"),
                                 "first_on": form_day(t, f.get("first_on"), "first"),
                                 "fixed_until": form_day(t, f.get("fixed_until"), "fixed_end", False),
                                 "account_id": f.get("account_id") or None}, sub)
        except errors.Invalid as err:
            return back("plan", said(t, err), "#loans")
        return RedirectResponse(f"{b}/loans/{x['id']}", status_code=303)

    @r.get("/loans/{lid}", response_class=HTMLResponse)
    def loan_page(request: Request, lid: int, msg: str = "", sub: str = Depends(person)):
        t = lang(request)
        conn = request.app.state.conn
        try:
            x = loans.get(conn, lid)
        except errors.NotFound:
            raise HTTPException(404) from None
        rate = f"{x['rate_milli'] / 1000:.3f}".rstrip("0").rstrip(".")
        facts = [(t("ln.lender"), e(x["lender"])), (t("loan.borrowed"), num(x["principal_cents"])), (t("loan.rate"), f"{e(rate)} %"),
                 (t("loan.instalment"), num(x["instalment_cents"])), (t("ln.first"), e(day(x["first_on"]))),
                 (t("loan.left_today"), num(x["remaining_today"]))]
        if x["fixed_until"]:
            facts += [(t("ln.fixed_until"), e(day(x["fixed_until"]))),
                      (t("loan.left_end"), num(x["remaining_at_fixed_end"]))]
        facts += [(t("loan.paid_off"), e(day(x["paid_off_on"])) if x["paid_off_on"] else t("loan.never")),
                  (t("loan.interest"), num(x["interest_total"]))]
        dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
        ex = "".join(f'<li><span class="num">{e(day(y["on_date"]))}</span> {num(y["amount_cents"])}</li>'
                     for y in x["extras"])
        rows = "".join(f'<tr><th scope="row">{y["year"]}</th><td class="num">{e(eur(y["interest"]))}</td>'
                       f'<td class="num">{e(eur(y["principal"] + y["extra"]))}</td>'
                       f'<td class="num">{e(eur(y["remaining"]))}</td></tr>' for y in loans.years(x["schedule"]))
        body = (f'<section><dl class="attrs">{dl}</dl></section>'
                f'<section><h2>{t("loan.special")}</h2>'
                + (f'<ul class="list quiet-list">{ex}</ul>' if ex else f'<p class="faint">{t("loan.none_yet")}</p>')
                + f'<details class="add"><summary>{t("loan.add_special")}</summary>'
                  f'<form method="post" action="{e(b)}/loans/{lid}/extras">'
                  f'<div class="field"><label for="x-d">{t("loan.on")}</label><input id="x-d" name="on_date" inputmode="numeric" placeholder="{t("form.day_ph")}" autocomplete="off" required></div>'
                  f'<div class="field"><label for="x-a">{t("pay.amount")}</label><input id="x-a" name="amount" inputmode="decimal" required></div>'
                  f'<button class="btn">{t("common.add")}</button></form></details></section>'
                f'<section><h2>{t("common.per_year")}</h2><table class="figs"><thead><tr><th>{t("common.year")}</th><th>{t("loan.interest_col")}</th>'
                f'<th>{t("loan.repaid")}</th><th>{t("chart.left")}</th></tr></thead><tbody>{rows}</tbody></table></section>'
                f'<form method="post" action="{e(b)}/loans/{lid}/delete"><button class="btn">{t("loan.remove")}</button></form>')
        return page(t, b, x["name"], "plan", body, msg, who=sub, back="plan", context=x["lender"] or "")

    @r.post("/loans/{lid}/extras")
    async def loan_extra(request: Request, lid: int, sub: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        try:
            loans.add_extra(conn, lid, {"on_date": form_day(t, f.get("on_date"), "day"),
                                        "amount_cents": form_cents(t, f.get("amount"), "amount")}, sub)
        except errors.NotFound:
            raise HTTPException(404) from None
        except errors.Invalid as err:
            return back(f"loans/{lid}", said(t, err))
        return back(f"loans/{lid}", t("msg.extra_added"))

    @r.post("/loans/{lid}/delete")
    async def loan_delete(request: Request, lid: int, _: str = Depends(person)):
        t = lang(request)
        await form_of(request)
        try:
            loans.remove(request.app.state.conn, lid)
        except errors.NotFound:
            raise HTTPException(404) from None
        return back("plan", t("msg.loan_removed"), "#loans")

    @r.get("/portfolio", response_class=HTMLResponse)
    def portfolio_page(request: Request, msg: str = "", sub: str = Depends(person)):
        """The investment accounts (role `investment`), built as Accounts is: the chart on top, then the shares
        held and the ones promised, then folds: worth and cost, depot statements, figures per year, trades
        (hmfin#2). The chips narrow all of it."""
        t = lang(request)
        conn = request.app.state.conn
        now = budget.today()
        cur = f"{now:%Y-%m}"
        lo, hi, preset = pick_range(request.query_params, cur, "12m")
        try:
            store.span_check(lo, hi)
        except errors.Invalid:
            return back("portfolio", t("msg.bad_month"))
        frm, to = month_days(lo, hi, now)
        accts = store.accounts(conn)
        shown, short = frozenset(store.invest_accounts(conn, sub, accts)), store.short_names(accts)
        bal = series.get(conn, "value", frm=frm, to=to, today=now, accounts=shown)
        p = portfolio.summary(conn, now, shown)
        facts = [(t("pf.value"), num(p["value_cents"])), (t("pf.cost"), num(p["cost_cents"])),
                 (t("pf.gain"), num(p["value_cents"] - p["cost_cents"], True))]
        dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
        unpriced = (f'<p class="faint">{t("pf.unpriced", names=e(", ".join(p["unpriced"])))}</p>' if p["unpriced"] else "")
        yrs = "".join(f'<tr><th scope="row">{y["year"]}</th><td class="num">{e(eur(y["realised"], True))}</td>'
                      f'<td class="num">{e(eur(y["dividends"] + y["interest"]))}</td>'
                      f'<td class="num">{e(eur(y["tax"]))}</td></tr>' for y in p["years"] if y["currency"] == "EUR")
        ts = portfolio.trades(conn, accounts=shown)
        qty_html = lambda q: f'<span class="num">{e(portfolio.qty_text(q))}</span>'  # noqa: E731
        trows = "".join(
            f'<li><span class="line"><span class="cp">{e(t("trade." + x["kind"]))} {e(x["name"])}</span>{num(x["amount_cents"])}</span>'
            f'<span class="line sub"><span class="num">{e(day(x["on_date"]))}</span>'
            + (f'<span>{t("hold.units", qty=qty_html(x["quantity_micro"]))}</span>' if x["quantity_micro"] else "")
            + (f'<a href="{e(b)}/documents/{x["document_id"]}">{t("pf.from_doc")}</a>' if x["document_id"] else
               f'<form method="post" action="{e(b)}/portfolio/trades/{x["id"]}/delete"><button class="btn btn-link">{t("pf.remove")}</button></form>')
            + "</span></li>" for x in ts[:100])
        depots = "".join(f'<option value="{a["id"]}">{e(a["name"])}</option>'
                         for a in conn.execute("SELECT id, name FROM fin_account WHERE kind = 'depot' ORDER BY id"))
        secs = "".join(f'<option value="{s["id"]}">{e(s["name"])}{e(" (" + s["isin"] + ")") if s["isin"] else ""}</option>'
                       for s in conn.execute("SELECT id, isin, name FROM security ORDER BY name"))
        units = lambda q: f'<span class="num">{e(portfolio.qty_text(q))}</span>'  # noqa: E731
        stated = portfolio.statements(conn, shown)
        srows = "".join(
            f'<li><span class="line"><a class="cp" href="{e(b)}/documents/{x["document_id"]}">{e(x["name"])}</a>{units(x["closing_micro"])}</span>'
            f'<span class="line sub"><span class="num">{e((day(x["from"]) + " – ") if x["from"] else "")}{e(day(x["to"]))}</span>'
            f'<span>{t("pf.st_line", open=units(x["opening_micro"]), plus=units(x["in_micro"]), minus=units(x["out_micro"]))}</span>'
            f'<span>{t("pf.st_ok" if x["ok"] else "pf.st_off")}</span></span></li>' for x in stated)
        arows = "".join(
            f'<li><span class="line"><span class="cp">{e(x["name"])}</span>{num(x["value_cents"]) if x["value_cents"] is not None else ""}</span>'
            f'<span class="line sub"><span>{t("hold.units", qty=units(x["quantity_micro"]))}</span>'
            f'<span>{t("pf.vests", day=e(day(x["vests_on"]))) if x["vests_on"] else ""}</span><span class="cp">{e(short[x["account_id"]])}</span></span></li>'
            for x in portfolio.awards(conn, shown))
        promised = (f'<section><h2>{t("pf.awards")}</h2><p class="faint">{t("pf.awards_note")}</p>'
                    f'<ul class="list plan">{arows}</ul></section>') if arows else ""
        field = lambda n, label, attrs="": (f'<div class="field"><label for="pf-{n}">{label}</label>'  # noqa: E731
                                            f'<input id="pf-{n}" name="{n}" {attrs}></div>')
        kinds = "".join(f'<option value="{k}">{t("trade." + k)}</option>' for k in KIND)
        dd = t("form.day_ph")
        trade_form = (
            f'<details class="add" id="add-trade"><summary>{t("pf.add_trade")}</summary><form method="post" action="{e(b)}/portfolio/trades">'
            + (f'<div class="field"><label for="pf-acct">{t("pf.depot")}</label><select id="pf-acct" name="account_id">'
               f'<option value="">{t("pf.new_depot_opt")}</option>{depots}</select></div>')
            + field("depot", t("pf.new_depot"), f'placeholder="{t("pf.depot_ph")}"') + field("institution", t("pf.bank"))
            + f'<div class="field"><label for="pf-kind">{t("ln.kind")}</label><select id="pf-kind" name="kind">{kinds}</select></div>'
            + field("isin", "ISIN", 'required autocomplete="off" autocapitalize="characters"') + field("name", t("ln.name"))
            + field("on_date", t("pf.day"), f'inputmode="numeric" placeholder="{dd}" autocomplete="off" required')
            + field("quantity", t("pf.quantity"), 'inputmode="decimal"')
            + field("amount", t("pf.amount"), 'inputmode="decimal" required')
            + field("fee", t("pf.fee"), 'inputmode="decimal"') + field("tax", t("pf.tax"), 'inputmode="decimal"')
            + f'<button class="btn">{t("common.add")}</button></form></details>')
        price_form = (
            f'<details class="add" id="add-price"><summary>{t("pf.add_price")}</summary><form method="post" action="{e(b)}/portfolio/prices">'
            f'<div class="field"><label for="pp-isin">{t("pf.security")}</label><select id="pp-isin" name="security" required>{secs}</select></div>'
            f'<div class="field"><label for="pp-on">{t("pf.day")}</label><input id="pp-on" name="on_date" inputmode="numeric" '
            f'placeholder="{dd}" autocomplete="off" required></div>'
            f'<div class="field"><label for="pp-p">{t("pf.price")}</label><input id="pp-p" name="price" '
            f'inputmode="decimal" required></div><button class="btn">{t("common.add")}</button></form></details>') if secs else ""
        fx = request.app.state.prices
        fetch = (f'<form method="post" action="{e(b)}/portfolio/prices/fetch">'
                 f'<button class="btn btn-quiet"{" disabled" if fx.running else ""}>'
                 f'{t("pf.fetching" if fx.running else "pf.fetch")}</button></form>'
                 + (f'<p class="faint">{e(fetch_note(t, fx.last))}</p>' if fx.last else ""))
        fold = lambda fid, title, n, inner, attn=False: (  # noqa: E731
            f'<details class="foldsec" id="{fid}"><summary>{title}<span class="fold-n{" attn" if attn else ""}">{n}</span></summary>'
            f'<div class="fold-body">{inner}</div></details>')
        year_table = (f'<table class="figs"><thead><tr><th>{t("common.year")}</th><th>{t("pf.gains_real")}</th><th>{t("pf.div_int")}</th>'
                      f'<th>{t("pf.tax_w")}</th></tr></thead><tbody>{yrs}</tbody></table>' if yrs else f'<p class="faint">{t("pf.no_trade")}</p>')
        mine = [a for a in accts if store.is_investment(a)]
        trades_fold = fold("trades", t("pf.trades"), len(ts), (f'<ul class="list plan">{trows}</ul>' if trows else "") + trade_form + price_form)
        valuation = (f'<p class="faint">{t("pf.value_note")}</p>'
                     if any(a["kind"] == "depot" and a["id"] in shown for a in mine) else "")
        body = (f'{account_chips(t, b, mine, shown, request.url.query, short, "portfolio")}<div id="charts">'
                f'<section><h2>{t("pf.value")}</h2>{balance_chart(t, bal, short, t("pf.no_value"), t("pf.value"))}{valuation}{unpriced}</section>'
                f'<section><h2>{t("pf.held")}</h2>{holding_list(t, p["holdings"])}</section>{promised}'
                + fold("worth", t("pf.shares"), e(eur(p["value_cents"])), f'<dl class="attrs">{dl}</dl><p class="faint">{t("pf.intro")}</p>{fetch}')
                + (fold("statements", t("pf.statements"), len(stated), f'<ul class="list plan">{srows}</ul>',
                        any(not x["ok"] for x in stated)) if stated else "")
                + fold("per-year", t("common.per_year"), yrs.count("<tr>"), year_table) + trades_fold + '</div>')
        if not mine and not ts:
            body = nothing(t, b, t("pf.none_h"), t("pf.none")) + trades_fold
        left_out = len(mine) - len([a for a in mine if a["id"] in shown])
        return page(t, b, t("pf.title"), "investments", body, msg, who=sub, wide=bool(mine or ts), context=range_label(t, lo, hi, preset),
                    options=range_menu(t, f"{b}/portfolio", lo, hi, preset, "12m", cur, since=store.first_year(conn, now), dot=bool(left_out)))

    @r.post("/portfolio/accounts/{aid}")
    async def portfolio_account(request: Request, aid: int, sub: str = Depends(person)):
        """An account chip pressed on Investments, for this person."""
        t = lang(request)
        f = await form_of(request)
        try:
            store.toggle_invest(request.app.state.conn, sub, aid)
        except errors.NotFound:
            return back("portfolio", t("msg.account_gone"))
        q = f.get("q", "")
        return RedirectResponse(f"{b}/portfolio" + (f"?{q}" if q and "\n" not in q else ""), status_code=303)

    @r.post("/portfolio/trades")
    async def portfolio_trade_add(request: Request, sub: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        try:
            def opt(k, what):
                return form_cents(t, f[k], what) if (f.get(k) or "").strip() not in ("", "0") else 0
            portfolio.typed_trade(conn, {
                "account_id": f.get("account_id") or None, "depot": f.get("depot"), "institution": f.get("institution"),
                "kind": f.get("kind"), "isin": f.get("isin"), "name": f.get("name"),
                "on_date": form_day(t, f.get("on_date"), "day"), "quantity": (f.get("quantity") or "").replace(",", "."),
                "amount_cents": form_cents(t, f.get("amount"), "amount"), "fee_cents": opt("fee", "fees"),
                "tax_cents": opt("tax", "tax")}, sub)
        except (errors.Invalid, errors.Conflict) as x:
            return back("portfolio", said(t, x), "#add-trade")
        return back("portfolio", t("msg.trade_added"))

    @r.post("/portfolio/prices")
    async def portfolio_price_add(request: Request, _: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        try:
            portfolio.typed_price(request.app.state.conn, {"isin": f.get("isin"), "security": f.get("security"), "on_date": form_day(t, f.get("on_date"), "day"),
                                                           "price": (f.get("price") or "").replace(".", "").replace(",", ".")
                                                           if "," in (f.get("price") or "") else f.get("price")})
        except errors.Invalid as x:
            return back("portfolio", said(t, x), "#add-price")
        return back("portfolio", t("msg.price_added"))

    @r.post("/portfolio/prices/fetch")
    def portfolio_prices_fetch(request: Request, _: str = Depends(person)):
        t = lang(request)
        request.app.state.prices.wake()
        return back("portfolio", t("msg.fetching"))

    @r.post("/portfolio/trades/{tid}/delete")
    async def portfolio_trade_delete(request: Request, tid: int, _: str = Depends(person)):
        t = lang(request)
        await form_of(request)
        try:
            portfolio.remove_trade(request.app.state.conn, tid)
        except errors.NotFound:
            raise HTTPException(404) from None
        return back("portfolio", t("msg.trade_removed"))

    @r.get("/tax", response_class=HTMLResponse)
    def tax_page(request: Request, y: str = "", msg: str = "", sub: str = Depends(person)):
        """hmfin#1: the year's return, one section per form, every line linked to its document."""
        t = lang(request)
        conn = request.app.state.conn
        held = tax.years_held(conn)
        y = y or (held[1] if len(held) > 1 and held[0] == str(budget.today().year) else (held[0] if held else
                                                                                          str(budget.today().year - 1)))
        try:
            r = tax.year(conn, y)
        except errors.Invalid:
            raise HTTPException(404) from None
        k = bars(t)
        menu = (k.link(t("doc.all"), f"{b}/papers") + k.RULE
                + "".join(k.link(t("tax.title", y=v), f"{b}/tax?y={v}", on=v == y) for v in (held if y in held else [y, *held]))
                + k.RULE + k.link(t("tax.csv"), f"{b}/api/tax/{y}/csv"))
        # a section's name and note come from the jurisdiction (de.SECTIONS) in English; the tables hold them
        # per language (tax.sec.<slug>.label / .note), and a country with none keeps its own text
        sec_label = lambda s: store.named(t, "tax.sec", s["slug"] + ".label", s["label"])  # noqa: E731
        short = lambda s: sec_label(s).split(" (")[0]  # noqa: E731

        def untag(kind, iid, slug):
            return (f'<form method="post" action="{e(b)}/tax/items"><input type="hidden" name="y" value="{y}">'
                    f'<input type="hidden" name="kind" value="{kind}"><input type="hidden" name="id" value="{iid}">'
                    f'<input type="hidden" name="section" value="{slug}"><input type="hidden" name="on" value="0">'
                    f'<button class="btn btn-link">{t("tax.take_out")}</button></form>')
        out = []
        for s in r["sections"]:
            items = "".join(
                f'<li><span class="line"><span class="cp">{e(x["counterparty"] or x["purpose"] or "")}</span>'
                f'{num(x["amount"]) if x["currency"] == "EUR" else e(eur(x["amount"], sym=False) + " " + x["currency"])}</span>'
                f'<span class="line sub"><span class="num">{e(day(x["date"]))}</span>'
                + "".join(f'<a href="{e(b)}/documents/{d}">{t("tax.document")}</a>' for d in x["documents"])
                + untag(x["kind"], x["id"], s["slug"]) + "</span></li>" for x in s["lines"])
            facts = [(t("tax.paid"), num(s["paid"]))] if s["paid"] else []
            facts += [(t("tax.received"), num(s["received"]))] if s["received"] else []
            if s.get("portfolio"):
                pf = s["portfolio"]
                facts += [(t("tax.gains_pf"), num(pf["realised"], True)),
                          (t("tax.div_pf"), num(pf["dividends"] + pf["interest"])),
                          (t("tax.taxw_pf"), num(pf["tax"]))]
            facts.append((t("tax.figure"), num(s["total"])))
            if "derived" in s:
                facts.append((f'{s["rate"]} %{t("tax.at_most", cap=eur(s["cap"])) if s.get("cap") else ""}', num(s["derived"])))
            dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
            more = (f'<p class="faint">{t("tax.other_cur", n=s["other_currency"])}</p>'
                    if s["other_currency"] else "")
            note = store.named(t, "tax.sec", s["slug"] + ".note", s["note"] or "")
            out.append(f'<section id="s-{s["slug"]}" class="tax-section">'
                       f'<div class="tax-figure"><h2>{e(short(s))}</h2>{num(s["total"])}</div>'
                       f'<details class="tax-details"><summary>{t("tax.details")}<span class="sr-only">: {e(sec_label(s))}</span></summary>'
                       f'<p class="faint">{e(s["form"])}. {e(note)}</p>'
                       f'<dl class="attrs">{dl}</dl>{more}'
                       + (f'<ul class="list plan">{items}</ul>' if items else f'<p class="faint">{t("tax.nothing")}</p>')
                       + "</details></section>")
        label = {s["slug"]: short(s) for s in r["sections"]}
        cand = "".join(
            f'<li><span class="line"><span class="cp">{e(c["counterparty"] or c["purpose"] or "")}</span>{num(c["amount"])}</span>'
            f'<span class="line sub"><span class="num">{e(day(c["date"]))}</span>'
            f'<form method="post" action="{e(b)}/tax/items"><input type="hidden" name="y" value="{y}">'
            f'<input type="hidden" name="kind" value="txn"><input type="hidden" name="id" value="{c["id"]}">'
            f'<input type="hidden" name="section" value="{c["section"]}"><input type="hidden" name="on" value="1">'
            f'<button class="btn btn-link">{t("tax.counts", section=e(label[c["section"]]))}</button></form></span></li>'
            for c in r["candidates"][:300])
        body = (f'<p class="faint">{t("tax.nothing_submitted")}</p>'
                + f'<p class="faint"><a href="{e(b)}/api/tax/{e(y)}/csv">{t("tax.csv")}</a> · {t("tax.print")}</p>'
                + "".join(out)
                + (f'<section id="candidates" class="noprint"><h2>{t("tax.might")}</h2>'
                   f'<p class="faint">{t("tax.include")}</p>'
                   f'<ul class="list plan">{cand}</ul></section>' if cand else ""))
        return page(t, b, t("tax.title", y=y), "papers", body, msg, who=sub, context=t("tax.title", y=y),
                    options=k.menu("options", t("nav.options"), menu, dot=True))

    @r.post("/tax/items")
    async def tax_item(request: Request, sub: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        y = f.get("y") if (f.get("y") or "").isdigit() else ""
        try:
            with db.tx(conn):
                tax.set_tag(conn, sub, f.get("kind") or "", int(f.get("id") or 0), f.get("section") or "", f.get("on") == "1")
        except (errors.Invalid, errors.NotFound) as x:
            return back(f"tax?y={y}", said(t, x))
        return back(f"tax?y={y}", t("msg.put_in" if f.get("on") == "1" else "msg.taken_out"),
                    "#candidates" if f.get("on") == "1" else f'#s-{f.get("section")}')

    @r.get("/", response_class=HTMLResponse)
    @r.get("/trends", response_class=HTMLResponse)
    def trends_page(request: Request, msg: str = "", sub: str = Depends(person)):
        """hmfin#4: the money series as charts, drawn here behind hmfin's own sign-in (docs/architecture.md, "Quality rules").
        The range is the time range picker's, the last twelve months unless chosen."""
        t = lang(request)
        conn = request.app.state.conn
        now = budget.today()
        cur = f"{now:%Y-%m}"
        lo, hi, preset = pick_range(request.query_params, cur, "12m")
        try:
            store.span_check(lo, hi)
        except errors.Invalid:
            return back("", t("msg.bad_month"))
        frm, to = month_days(lo, hi, now)
        accts = store.accounts(conn)
        shown, short = frozenset(store.shown_accounts(conn, sub, accts)), store.short_names(accts)
        win = {"frm": frm, "to": to, "today": now, "accounts": shown}
        cash = series.get(conn, "cashflow", **win)
        first = conn.execute("SELECT MIN(booking_date) FROM txn").fetchone()[0]
        peak = flow_peak(series.get(conn, "cashflow", frm=first[:8] + "01", to=now.isoformat(), today=now,
                                    accounts=shown)) if first else 0
        bal = series.get(conn, "balance", **win)
        out = series.get(conn, "group", **win)
        look = len(needs(t, conn, now))
        names = dict(store.plugin(conn).GROUPS)
        acct = ",".join(str(a) for a in sorted(shown)) or "0"
        month_drill = lambda ym, end, way: drill_href(b, **{"from": ym, "to": end, "way": way, "acct": acct})  # noqa: E731
        group_drill = lambda g: drill_href(b, **{"from": lo, "to": hi, "way": "out", "group": g, "acct": acct})  # noqa: E731
        used = [a for a in accts if a["n"]]
        waits = (f'<a class="looks" href="{e(b)}/papers">{icon("warning")}<span>{t("home.needs_n", n=look)}</span>'
                 f'<span class="go">{t("nav.papers")} ›</span></a>') if look else ""
        body = (f'{account_chips(t, b, used, shown, request.url.query, short)}{waits}<div id="charts">'
                f'<section><h2>{t("tr.balances")}</h2>{balance_chart(t, bal, short)}</section>'
                f'<section><h2>{t("tr.in_out")}</h2>{flow_chart(t, cash, peak, month_drill)}</section>'
                f'<section><h2>{t("tr.out_group")}</h2>{group_bars(t, out, names, group_drill)}</section></div>'
                f'{watch_list(t, news.notes(conn))}')
        if not used:
            body = waits + nothing(t, b, t("doc.none_h"), t("home.recent_empty")) + watch_list(t, news.notes(conn))
        left_out = len([a for a in used if a["id"] not in shown])
        return page(t, b, t("tr.title"), "trends", body, msg, who=sub, wide=bool(used), context=range_label(t, lo, hi, preset),
                    options=range_menu(t, f"{b}/", lo, hi, preset, "12m", cur, since=store.first_year(conn, now), dot=bool(left_out)))

    @r.post("/trends/accounts/{aid}")
    async def trends_account(request: Request, aid: int, sub: str = Depends(person)):
        """An account chip pressed: Trends shows it or leaves it out, for this person."""
        t = lang(request)
        f = await form_of(request)
        try:
            store.toggle_account(request.app.state.conn, sub, aid)
        except errors.NotFound:
            return back("", t("msg.account_gone"))
        q = f.get("q", "")
        return RedirectResponse(f"{b}/" + (f"?{q}" if q and "\n" not in q else ""), status_code=303)

    @r.post("/plan/{pid}")
    async def plan_edit(request: Request, pid: int, _: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        try:
            row = store.plan_edit(conn, pid, {"amount": f.get("amount", "").replace(",", "."),
                                              "cadence": f.get("cadence"), "active": f.get("active") == "1"})
        except (errors.Invalid, errors.NotFound) as x:
            return back("plan", said(t, x) if isinstance(x, errors.Invalid) else t("msg.payment_gone"),
                        f"#p{pid}")
        return back("plan" + ("" if row["active"] else "?all=1"), t("msg.saved", name=row["counterparty"], day=day(row["next_on"])), f"#p{pid}")

    # --- Search --------------------------------------------------------------------------------

    def categories(t, conn) -> tuple[dict, dict]:
        """(the budget groups by name, each group's categories as (slug, name) in the reader's own alphabet)."""
        groups, cats = dict(store.plugin(conn).GROUPS), {}
        for c in conn.execute("SELECT slug, name, COALESCE(grp, 'other') AS g FROM category ORDER BY name"):
            cats.setdefault(c["g"], []).append((c["slug"], store.named(t, "cat", c["slug"], c["name"])))
        return groups, {g: sorted(rows, key=lambda sn: sn[1]) for g, rows in cats.items()}

    def category_options(t, conn, current: str | None) -> str:
        groups, cats = categories(t, conn)
        out = f'<option value="" disabled selected>{t("sr.no_category")}</option>' if not current else ""
        for g, label in groups.items():
            opts = "".join(f'<option value="{e(s)}"{" selected" if s == current else ""}>{e(n)}</option>' for s, n in cats.get(g, []))
            if opts:
                out += f'<optgroup label="{e(store.named(t, "group", g, label))}">{opts}</optgroup>'
        return out

    @r.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, q: str = "", least: int = 0, most: int = len(AMOUNT_STOPS) - 1,
                    msg: str = "", sub: str = Depends(person)):
        t = lang(request)
        conn = request.app.state.conn
        q = q.strip()
        last = len(AMOUNT_STOPS) - 1
        least, most = sorted((max(0, min(least, last)), max(0, min(most, last))))
        drill = drill_of(request.query_params)
        lo_m, hi_m = drill.get("from") or drill.get("to"), drill.get("to") or drill.get("from")
        until = (f'{budget.add_months(dt.date.fromisoformat(hi_m + "-01"), 1) - dt.timedelta(days=1)}' if hi_m else None)
        found = store.transactions(conn, q, limit=OUT_LIMIT, least=AMOUNT_STOPS[least] * 100 if least else None,
                                   most=AMOUNT_STOPS[most] * 100 if most < last else None,
                                   since=lo_m + "-01" if lo_m else None, until=until,
                                   accounts=[int(a) for a in drill["acct"].split(",")] if "acct" in drill else None,
                                   way=drill.get("way"), group=drill.get("group"))
        groups = dict(store.plugin(conn).GROUPS)
        cats = categories(t, conn)[1]
        called = {slug: name for rows in cats.values() for slug, name in rows}
        kept = search_fields(q, least, most, drill)
        rows = []
        for row in found:
            who = row["counterparty"] or row["purpose"] or row["reference"] or t("sr.booking")
            detail = " · ".join(x for x in (called.get(row["category"]) or t("sr.no_category"), row["purpose"] if row["counterparty"] else "", row["reference"]) if x)
            rows.append(
                f'<li id="t{row["id"]}"><a class="row-link" href="{e(b)}/transactions/{row["id"]}{e("?" + urlencode(kept) if kept else "")}">'
                f'<span class="line"><span class="t">{e(who)}</span>{num(row["amount"], False)}</span>'
                f'<span class="line sub"><span class="num">{e(day(row["booking_date"]))}</span><span>{e(detail[:90])}</span></span></a></li>')
        bounds = least or most < last
        papers = store.find_documents(conn, q, t) if q and not drill and not bounds else []
        limits = (f'<details class="foldsec" id="amounts"{" open" if bounds else ""}><summary>{t("sr.amount")}<span class="fold-n">'
                  f'{e(_amount_word(t, least))} – {e(_amount_word(t, most))}</span></summary><form class="fold-body" method="get" action="{e(b)}/search">'
                  + "".join(f'<input type="hidden" name="{k}" value="{e(v)}">' for k, v in search_fields(q, 0, last, drill).items())
                  + f'{amount_range(t, least, most)}<button class="btn">{t("sr.find")}</button></form></details>')
        body = filter_chips(t, b, conn, q, least, most, drill, groups) + limits
        if rows:
            total = (f'<p class="sr-total">{t("sr.total", n=len(found), sum=eur(sum(r["amount"] for r in found), True))}</p>'
                     if drill and len(found) < OUT_LIMIT else "")
            body += group(t("sr.payments", n=len(found)) if len(found) < OUT_LIMIT else t("sr.newest", n=OUT_LIMIT),
                          f'{total}<ul class="list">{"".join(rows)}</ul>')
        if papers:
            accounts = store.account_labels(conn)
            body += group(t("sr.papers", n=len(papers)), f'<ul class="list quiet-list">{"".join(doc_row(t, b, d, accounts) for d in papers)}</ul>')
        if not rows and not papers:
            body += f'<p class="empty">{t("sr.no_match" if q or bounds or drill else "sr.none")}</p>'
        find = bars(t).find(f"{b}/search", t("sr.placeholder"), q=q, close=f"{b}/", hidden=list(search_fields("", least, most, drill).items()), open_=True)
        return page(t, b, t("nav.search"), "search", body, msg, who=sub, context=t("sr.context"), find=find)

    @r.get("/transactions/{tid}", response_class=HTMLResponse)
    def booking_page(request: Request, tid: int, q: str = "", least: int = 0, most: int = len(AMOUNT_STOPS) - 1, sub: str = Depends(person)):
        """One booking and its category. The search it was opened from comes along, and Back leads there."""
        t = lang(request)
        conn = request.app.state.conn
        x = conn.execute("SELECT * FROM txn WHERE id = ?", (tid,)).fetchone()
        if not x:
            raise errors.NotFound()
        who = x["counterparty"] or x["purpose"] or x["reference"] or t("sr.booking")
        kept = search_fields(q, max(0, least), min(max(0, most), len(AMOUNT_STOPS) - 1), drill_of(request.query_params)) or {"q": who}
        facts = [(t("fact.date"), e(day(x["booking_date"]))),
                 (t("fact.account"), e(store.short_names(store.accounts(conn)).get(x["account_id"], ""))),
                 (t("sr.purpose"), e(x["purpose"]) if x["counterparty"] else ""), (t("sr.reference"), e(x["reference"]))]
        papers = conn.execute("SELECT * FROM document WHERE txn_id = ? AND state != 'discarded'", (tid,)).fetchall()
        accounts = store.account_labels(conn) if papers else {}
        document_rows = "".join(doc_row(t, b, d, accounts) for d in papers)
        body = (f'<p class="big-sum">{num(x["amount_cents"])}</p><dl class="attrs">{"".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts if v)}</dl>'
                f'<form class="cat" method="post" action="{e(b)}/transactions/{tid}/category">'
                + "".join(f'<input type="hidden" name="{k}" value="{e(v)}">' for k, v in kept.items())
                + f'<div class="field"><label for="cat">{t("fact.category")}</label><select id="cat" name="category" class="autosubmit" '
                f'aria-label="{e(t("sr.cat_of", who=who))}">{category_options(t, conn, x["category"])}</select></div>'
                f'<button class="btn nojs">{t("sr.set")}</button></form><p class="faint">{t("sr.note")}</p>'
                + (group(t("nav.papers"), f'<ul class="list quiet-list">{document_rows}</ul>') if document_rows else ""))
        return page(t, b, who, "search", body, who=sub, back=f"search?{urlencode(kept)}#t{tid}", context=t("sr.booking"))

    @r.post("/transactions/{tid}/category")
    async def txn_category(request: Request, tid: int, sub: str = Depends(person)):
        t = lang(request)
        f = await form_of(request)
        conn = request.app.state.conn
        index = lambda k, d: int(f[k]) if (f.get(k) or "").isdigit() else d  # noqa: E731
        keep = urlencode(search_fields((f.get("q") or "").strip(), index("least", 0), index("most", len(AMOUNT_STOPS) - 1),
                                       drill_of(f)))
        path = "search" + (f"?{keep}" if keep else "")
        try:
            res = store.set_category(conn, sub, tid, f.get("category"))
        except errors.Invalid as x:
            return back(path, said(t, x), f"#t{tid}")
        except errors.NotFound:
            return back(path, t("msg.booking_gone"))
        booking, rule = res["transaction"], res["rule"]
        row = conn.execute("SELECT slug, name FROM category WHERE slug = ?", (booking["category"],)).fetchone()
        name = store.named(t, "cat", row["slug"], row["name"])
        said_ = (t("msg.cat_rule", name=name, who=booking["counterparty"]) if rule
                 else t("msg.cat_set", name=name))
        return back(path, said_, f"#t{tid}")

    @r.get("/about", response_class=HTMLResponse)
    def about_page(request: Request, sub: str = Depends(person)):
        """About (hmkit design/webapp.md §7c): what this is, which build, installed or in a browser, and how
        to use it. The version is the server's own, and app.js reads it again `no-store` from `healthz` (the
        unauthenticated version route), so a stale page cannot state the number a report opens with. The
        installed-copy wording is the server's too (`data-installed`), so the script keeps no words of its own
        to translate."""
        t = lang(request)
        body = (f'<dl class="facts about"><dt>{t("about.version")}</dt><dd id="about-version">{e(VERSION)}</dd>'
                f'<dt>{t("about.running")}</dt><dd id="about-mode" data-installed="{t("about.installed")}">{t("about.browser")}</dd></dl>'
                f'<h2>{t("about.how")}</h2><div class="help">{help_html(t)}</div>')
        resp = page(t, b, t("about.title", app=mount.DISPLAY), "about", body, who=sub, back="")
        resp.headers["Cache-Control"] = "no-store"
        return resp
