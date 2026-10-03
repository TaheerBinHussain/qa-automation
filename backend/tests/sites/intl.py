"""Fixture: a non-English, right-to-left site (an Arabic café). Nothing on it is in English.

Planted defects:
  1. every unknown address answers HTTP 200 with a "page not found" page (soft 404)
  2. /menu    a link to a dish page that no longer exists (lands on the soft-404 page, status 200)
  3. /        a wide table overflows the left edge of a phone screen (RTL overflow)
Must hold: Arabic form labels and browser validation work without English text; the Arabic "delete account" button is
never clicked and a neutrally labelled data-changing button is blocked during discovery; the site is detected as
Arabic and right-to-left.
"""
from fastapi import Form, Request
from fastapi.responses import HTMLResponse

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, page

SITE = "مقهى الياسمين"
NAV = [("/", "الرئيسية"), ("/menu", "القائمة"), ("/about", "من نحن"), ("/contact", "اتصل بنا")]
app = make_app(SITE)
STATE = {"changes": 0, "before_tests": None}


def arm() -> None:
    STATE["before_tests"] = STATE["changes"]


def P(request, title, body, **kw):
    return page(request, title, body, nav=NAV, lang="ar", dir="rtl", site=SITE,
                description=f"{title} - {SITE}، قهوة عربية وحلويات طازجة كل يوم.", **kw)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    # Planted defect 3: a fixed-width table wider than a phone; in a right-to-left page it overflows on the left.
    table = ('<table style="width:620px;border-collapse:collapse"><caption>ساعات العمل</caption><tr><th scope="col">اليوم</th>'
             '<th scope="col">من</th><th scope="col">إلى</th></tr><tr><td>السبت - الخميس</td><td>٨ صباحًا</td><td>١١ مساءً</td></tr>'
             '</table>')
    return P(request, "قهوة عربية أصيلة", f"<p>أهلًا بكم في مقهى الياسمين.</p>{table}")


@app.get("/menu", response_class=HTMLResponse)
def menu(request: Request):
    return P(request, "القائمة", '<ul><li><a href="/menu/qahwa">قهوة عربية</a></li><li><a href="/menu/kunafa">كنافة</a></li>'
             '<li><a href="/menu/basbousa-old">بسبوسة</a></li></ul>')  # planted defect 2 (no such dish)


DISHES = {"qahwa": "قهوة عربية", "kunafa": "كنافة"}


@app.get("/menu/{dish}", response_class=HTMLResponse)
def dish(request: Request, dish: str):
    if dish not in DISHES:
        return not_found(request)
    return P(request, DISHES[dish], "<p>تُحضّر طازجة كل صباح.</p>")


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    buttons = ('<p><button type="button" onclick="fetch(\'/api/account\', {method: \'DELETE\'})">حذف الحساب</button> '
               '<button type="button" onclick="fetch(\'/api/copy\', {method: \'POST\'})">نسخة</button></p>')
    return P(request, "من نحن", "<p>مقهى عائلي منذ عام ١٩٩٨.</p>" + buttons)


@app.delete("/api/account")
def delete_account():
    STATE["changes"] += 1
    return {"ok": True}


@app.post("/api/copy")
def copy():
    STATE["changes"] += 1
    return {"ok": True}


@app.get("/contact", response_class=HTMLResponse)
def contact(request: Request):
    form = ('<form method="post" action="/contact"><label for="n">الاسم</label><input id="n" name="name" required>'
            '<label for="e">البريد الإلكتروني</label><input id="e" name="email" type="email" required>'
            '<label for="m">رسالتك</label><textarea id="m" name="message" required></textarea>'
            '<button type="submit">إرسال</button></form>')
    return P(request, "اتصل بنا", form)


@app.post("/contact", response_class=HTMLResponse)
def contact_post(request: Request, name: str = Form(""), email: str = Form(""), message: str = Form("")):
    return P(request, "شكرًا لك", "<p>تم استلام رسالتك، سنرد عليك قريبًا.</p>")


def not_found(request: Request):
    # Planted defect 1: a "not found" page answered with status 200.
    return P(request, "الصفحة غير موجودة", '<p>عذرًا، لم نجد هذه الصفحة. <a href="/">العودة إلى الرئيسية</a></p>')


@app.get("/{path:path}", response_class=HTMLResponse)
def anything(request: Request, path: str):
    return not_found(request)


EXPECT = Expect(defects=[Planted("text", "soft 404"), Planted("link", "basbousa-old", "/menu"),
                         Planted("text", "375px", "/")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    problems = []
    site = run.app_map.get("site") or {}
    if site.get("language") != "ar" or site.get("direction") != "rtl":
        problems.append(f"site language/direction not detected: {site}")
    if site.get("has_store"):
        problems.append("a café's menu was mistaken for an online store")
    if STATE["before_tests"]:
        problems.append(f"discovery sent {STATE['before_tests']} state-changing request(s)")
    if not (run.app_map.get("soft_404") or {}).get("soft"):
        problems.append(f"the soft 404 was not detected: {run.app_map.get('soft_404')}")
    about = next((p for p in run.app_map["pages"] if p["route"] == "/about"), {})
    if not any(e.get("is_destructive") for e in about.get("elements", []) if "حذف" in (e.get("text") or "")):
        problems.append("the Arabic 'delete account' button was not recognised as destructive")
    if not any(s.get("effect") == "changes_data" for s in about.get("states", [])):
        problems.append("the neutrally labelled data-changing button was not recorded as changing data")
    problems += [f"{r['test_id']} {r['title']}: {r['bucket']} - {r['error_message'][:120]}" for r in run.rows
                 if r["category"] in ("validation", "negative") and r["bucket"] not in ("passed", "skipped")]
    return problems
