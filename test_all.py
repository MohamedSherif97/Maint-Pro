# -*- coding: utf-8 -*-
"""اختبار شامل لـ MaintPro: القاعدة، العزل، الباقات، العقود، الفواتير، الـPDF، والـAPI.

بيشتغل على قاعدة مؤقتة، مش بيلمس maintpro.db.
    python3 test_all.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("MAINTPRO_ARABIC_FONT", str(HERE / "NotoNaskhArabic-Regular.ttf"))

import MaintPro_Arabic as m

TMP = Path(tempfile.gettempdir())
DB = TMP / "maintpro_test_all.db"
if DB.exists():
    DB.unlink()
m.DB_NAME = DB
m.init_db()

results = []


def check(name, ok, extra=""):
    results.append((name, bool(ok)))
    print(("  OK   " if ok else "  FAIL ") + name + (("  " + str(extra)) if (extra and not ok) else ""))


def section(title):
    print("\n" + title)


class FakeMsg:
    def __init__(self, text=None):
        self.text = text
        self.sent = []

    async def reply_text(self, text, **kw):
        self.sent.append(text)
        return FakeMsg()


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeUpdate:
    def __init__(self, uid, text=None):
        self.effective_user = FakeUser(uid)
        self.message = FakeMsg(text)
        self.effective_message = self.message


class FakeContext:
    def __init__(self, args=None):
        self.user_data = {}
        self.args = args or []
        self.bot = None


# ---------------- 1) التهيئة ----------------
section("1) التهيئة والجداول")
with m.db() as conn:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
required = {"customers", "quotes", "quote_headers", "quote_items", "maintenance_reports", "invoices",
            "invoice_payments", "expenses", "consultations", "parts", "contracts", "plans",
            "subscriptions", "platform_settings", "settings", "app_codes", "app_sessions",
            "platform_admins", "activation_codes", "workspace_members"}
missing = required - tables
check("كل الجداول المطلوبة موجودة", not missing, missing)
m.init_db()
check("تشغيل التهيئة مرتين بدون مشاكل", True)


# ---------------- 2) شركتين + عزل ----------------
section("2) عزل بيانات الشركات")
A_OWNER, B_OWNER = 1001, 2002
# مسؤول المنصة في التست من البيئة بس (زي أي تنصيبة حقيقية)،
# مش «أول حساب» ومش «صاحب مساحة العمل 1» — قرار .120.
os.environ["MAINTPRO_PLATFORM_ADMIN_IDS"] = str(A_OWNER)
WS_A = m.claim_or_create_workspace(A_OWNER, "شركة أ")
WS_B = m.claim_or_create_workspace(B_OWNER, "شركة ب")


def seed(ws, owner, tag):
    m.CURRENT_TENANT.set(ws)
    # Existing invoice fixtures represent registered tax sellers.
    with m.db() as conn:
        conn.execute("UPDATE workspaces SET tax_id=?, address=?, company_phone=? WHERE id=?",
                     ("123-456-789", "عنوان الشركة " + tag, "01001234567", ws))
    m.add_customer("شركة " + tag, "عميل " + tag, "0100000000" + tag, "عنوان " + tag)
    cid = m.get_customers()[0][0]
    qid, _ = m.save_quote(cid, [{"description": "بند " + tag, "quantity": 2, "unit_price": 100}], "2026-12-12")
    m.add_maintenance_report(cid, "معدة " + tag, "عطل", "إصلاح", "لا يوجد", "فني", "2026-12-12")
    m.add_contract(cid, "موقع " + tag, "معدات " + tag, 30, "2027-01-01", 500)
    m.upsert_part("قطعة " + tag, 5, 10, 1)
    inv, _ = m.create_invoice_from_quote(qid, owner)
    return {"customer": cid, "quote": qid, "invoice": inv}


DA = seed(WS_A, A_OWNER, "أ")
DB_ = seed(WS_B, B_OWNER, "ب")

m.CURRENT_TENANT.set(WS_A)
check("العملاء", len(m.get_customers()) == 1 and "أ" in m.get_customers()[0][1])
check("بنود عرض السعر", [r[0] for r in m.get_quote_items(DA["quote"])] == ["بند أ"])
check("العقود", len(m.list_contracts()) == 1 and "أ" in m._contract_who(m.list_contracts()[0]))
check("قطع الغيار", len(m.list_parts()) == 1)
check("get_customer لشركة تانية", m.get_customer(DB_["customer"]) is None)
check("get_quote_items لعرض شركة تانية", m.get_quote_items(DB_["quote"]) == [])
check("contracts_for_customer لشركة تانية", m.contracts_for_customer(DB_["customer"]) == [])
check("get_maintenance_reports لشركة تانية", m.get_maintenance_reports(DB_["customer"]) == [])
m.set_setting("company_note", "خاص بأ")
m.CURRENT_TENANT.set(WS_B)
check("إعدادات الشركة معزولة", m.get_setting("company_note", "") == "")
with m.db() as conn:
    orphans = conn.execute("SELECT COUNT(*) FROM quote_items WHERE tenant_id IS NULL").fetchone()[0]
check("كل بنود العروض مختومة بـ tenant_id", orphans == 0, orphans)


# ---------------- 3) الباقات ----------------
section("3) الباقات والاشتراكات")
WS_C = m.claim_or_create_workspace(4004, "شركة ج")
check("التجريبية بتقفل العقود", m.plan_allows(WS_C, "contracts") is False)
check("التجريبية بتسمح بالذكاء الاصطناعي", m.plan_allows(WS_C, "ai") is True)
check("شركة صاحب البرنامج مفتوحة بالكامل", m.plan_allows(WS_A, "contracts") is True)
check("صاحب البرنامج مش محدود بعدد العروض", m.can_create_quote(WS_A) is True)
check("عدد الباقات 4 (تجريبية + ٣ مدفوعة)", len(m.list_plans()) == 4, [p["code"] for p in m.list_plans()])
_PLANS = {p["code"]: p for p in m.list_plans()}
check("ورشة: 449 و٣ مستخدمين", _PLANS.get("workshop", {}).get("price") == 449
      and _PLANS["workshop"]["max_users"] == 3, _PLANS.get("workshop"))
check("شركة: 899 و١٠ مستخدمين", _PLANS.get("company", {}).get("price") == 899
      and _PLANS["company"]["max_users"] == 10, _PLANS.get("company"))
check("مقاول: 1490 و٢٥ مستخدم", _PLANS.get("contractor", {}).get("price") == 1490
      and _PLANS["contractor"]["max_users"] == 25, _PLANS.get("contractor"))
check("الفواتير غير محدودة في التلاتة",
      all(not _PLANS[c]["max_quotes"] for c in ("workshop", "company", "contractor")),
      {c: _PLANS[c]["max_quotes"] for c in ("workshop", "company", "contractor")})
check("السنوي = ١٠ شهور (ورشة ٤٤٩٠)",
      m.plan_price_for(_PLANS["workshop"], "year") == 4490.0, m.plan_price_for(_PLANS["workshop"], "year"))
check("السنوي = ١٠ شهور (شركة ٨٩٩٠)",
      m.plan_price_for(_PLANS["company"], "year") == 8990.0, m.plan_price_for(_PLANS["company"], "year"))
check("السنوي = ١٠ شهور (مقاول ١٤٩٠٠)",
      m.plan_price_for(_PLANS["contractor"], "year") == 14900.0, m.plan_price_for(_PLANS["contractor"], "year"))
check("السنة ٣٦٥ يوم والشهر ٣٠", m.plan_period_days("year") == 365 and m.plan_period_days("month") == 30)
check("التجربة ١٤ يوم", _PLANS.get("trial", {}).get("duration_days") == 14
      and m.TRIAL_DAYS == 14, _PLANS.get("trial"))
check("التجربة ٣ مستخدمين", _PLANS.get("trial", {}).get("max_users") == 3, _PLANS.get("trial"))
check("التجربة بلا حد للعروض", not _PLANS.get("trial", {}).get("max_quotes"), _PLANS.get("trial"))
until = m.grant_subscription(WS_C, "company", 30, source="test")
check("تفعيل company", until and until > datetime.now().strftime("%Y-%m-%d"), until)
check("الباقة بقت company", m.workspace_plan(WS_C)["plan"] == "company")
check("العقود اتفتحت للعميل المدفوع", m.plan_allows(WS_C, "contracts") is True)
m.CURRENT_TENANT.set(WS_A)
until = m.grant_subscription(WS_A, "company", 30, source="test")
codes = m.create_activation_codes(30, 1, None, A_OWNER, "workshop")
ok, code_until = m.redeem_code(codes[0], WS_A, A_OWNER)
check("كود تفعيل", ok, code_until)
ok2, _ = m.redeem_code(codes[0], WS_A, A_OWNER)
check("نفس الكود مرفوض تاني", ok2 is False)
check("الباقة الأعلى بتفضل شغالة", m.workspace_plan(WS_A)["plan"] == "company", m.workspace_plan(WS_A)["plan"])

m.CURRENT_TENANT.set(WS_B)
for i in range(10):
    m.save_quote(DB_["customer"], [{"description": "بند %d" % i, "quantity": 1, "unit_price": 10}], "2026-12-12")
check("التجربة مفتوحة في عدد العروض (مفيش حد)", m.can_create_quote(WS_B) is True)
for i in range(5):
    m.save_quote(DB_["customer"], [{"description": "بند زيادة %d" % i, "quantity": 1, "unit_price": 10}], "2026-12-12")
check("١٥ عرض على التجربة عادي", m.can_create_quote(WS_B) is True)


# ---------------- 4) العقود ----------------
section("4) العقود والصيانة الدورية")
m.CURRENT_TENANT.set(WS_A)
cid = DA["customer"]
overdue_id = m.add_contract(cid, "خط 1", "موتور", 30, (datetime.now().date() - timedelta(days=5)).strftime("%Y-%m-%d"), 700)
soon_id = m.add_contract(cid, "خط 2", "لوحة", 90, (datetime.now().date() + timedelta(days=2)).strftime("%Y-%m-%d"), 0)
far_id = m.add_contract(cid, "خط 3", "كمبروسور", 180, (datetime.now().date() + timedelta(days=40)).strftime("%Y-%m-%d"), 0)
rows = m.contracts_by_workspace(WS_A)
check("عدد العقود", len(rows) == 4, len(rows))
overdue, soon = m.contracts_split(rows, 7)
check("عقد متأخر واحد", len(overdue) == 1, [r[0] for r in overdue])
check("تنبيه فيه المتأخر", "متأخر" in m.contract_alert_text(rows, 7))
old_due = m.get_contract(overdue_id)[5]
new_due = m.advance_contract(overdue_id)
check("ترحيل العقد", new_due and new_due > old_due, new_due)
check("الترحيل بيحافظ على الدورية (30 يوم)",
      (m._parse_day(new_due) - m._parse_day(old_due)).days == 30, (old_due, new_due))
check("عقد بعيد مش في التنبيه", ("#%d |" % far_id) not in m.contract_alert_text(rows, 7))

due_today = m.add_contract(cid, "خط 9", "طلمبة", 90, m._today_day().strftime("%Y-%m-%d"), 0)
ctx = FakeContext()
ctx.user_data = {"maint_customer": m.get_customer(cid), "maint_equipment": "موتور", "maint_problem": "عطل",
                 "maint_solution": "إصلاح", "maint_parts": "لا يوجد", "maint_stock": []}
up = FakeUpdate(A_OWNER, "فني")
asyncio.run(m.maintenance_technician(up, ctx))
check("تقرير صيانة اتحفظ", "تم حفظ تقرير الصيانة" in up.message.sent[-1])
check("العقد المستحق اترحّل تلقائيًا", "اترحّل تلقائيًا" in up.message.sent[-1], up.message.sent[-1][:160])
check("العقد اتحرك للزيارة الجاية", m.get_contract(due_today)[5] > m._today_day().strftime("%Y-%m-%d"))


# ---------------- 5) الفواتير والتحصيل ----------------
section("5) الفواتير والتحصيل")
m.CURRENT_TENANT.set(WS_A)
qid2, total2 = m.save_quote(cid, [{"description": "بند فاتورة", "quantity": 1, "unit_price": 1000}], "2026-12-12")
inv2, note = m.create_invoice_from_quote(qid2, A_OWNER)
check("فاتورة من عرض", inv2 is not None, note)
inv2_again, note2 = m.create_invoice_from_quote(qid2, A_OWNER)
check("مفيش فاتورة مكررة", inv2_again == inv2, note2)
ok, msg = m.record_payment(inv2, Decimal("400"), A_OWNER, "نقدي")
check("تحصيل جزئي", ok, msg)
ok_over, msg_over = m.record_payment(inv2, Decimal("9999"), A_OWNER, "نقدي")
check("تحصيل أكبر من المتبقي مرفوض", ok_over is False, msg_over)
with m.db() as conn:
    paid = conn.execute("SELECT COALESCE(SUM(amount),0) FROM invoice_payments WHERE invoice_id=? AND tenant_id=?",
                        (inv2, WS_A)).fetchone()[0]
check("المحصّل = 400", float(paid) == 400.0, paid)
check("المتأخرات بتظهر", any(r["id"] == inv2 for r in m.overdue_invoices()))


# ---------------- 6) ملفات PDF ----------------
section("6) توليد الـPDF")
customer = m.get_customer(cid)
pdfs = {}
pdfs["عرض سعر"] = m.create_quote_pdf(customer, qid2, [{"description": "بند", "quantity": 1, "unit_price": 1000}],
                                      "2026-12-12", 1000)
pdfs["فاتورة"] = m.create_invoice_pdf(customer, inv2, qid2, [{"description": "بند", "quantity": 1, "unit_price": 1000}],
                                      "2026-12-12", 1000)
pdfs["ملف العميل"] = m.create_customer_profile_pdf(customer)
report = m.get_maintenance_reports(cid)[0]
pdfs["تقرير صيانة"] = m.create_maintenance_pdf(customer, report)
for label, buffer in pdfs.items():
    raw = buffer.getvalue()
    check("PDF " + label, raw[:4] == b"%PDF" and len(raw) > 4000, len(raw))


# ---------------- 7) الصلاحيات ----------------
section("7) الصلاحيات")
with m.db() as conn:
    conn.execute("INSERT OR IGNORE INTO workspace_members(workspace_id,telegram_user_id,role,joined_at) VALUES(?,?,'staff',?)",
                 (WS_A, 3003, "2026-12-12"))
m.CURRENT_TENANT.set(WS_A)
check("صاحب الشغل بيشوف الهوامش", asyncio.run(m.owner_only(FakeUpdate(A_OWNER), FakeContext())) is True)
staff_update = FakeUpdate(3003)
check("الموظف ممنوع من الهوامش", asyncio.run(m.owner_only(staff_update, FakeContext())) is False)
check("الموظف بياخد رسالة واضحة", "صاحب مساحة العمل" in staff_update.message.sent[-1])
check("مسؤول المنصة معرّف من البيئة بس", m.is_bot_admin(A_OWNER) is True)
check("صاحب شركة تانية مش مسؤول منصة", m.is_bot_admin(B_OWNER) is False)
check("حساب عادي مش مسؤول منصة", m.is_bot_admin(3003) is False)


# ---------------- 8) أكواد دخول التطبيق ----------------
section("8) دخول التطبيق")
code = m.create_app_code(A_OWNER, WS_A)
check("كود من 6 أرقام", len(code) == 6 and code.isdigit(), code)
with m.db() as conn:
    row = conn.execute("SELECT telegram_user_id, workspace_id FROM app_codes WHERE code=?", (code,)).fetchone()
check("الكود مربوط بالمستخدم والشركة", row == (A_OWNER, WS_A), row)
old_code = m.create_app_code(A_OWNER, WS_A)
with m.db() as conn:
    conn.execute("UPDATE app_codes SET expires_at='2020-01-01 00:00:00' WHERE code=?", (old_code,))
with m.db() as conn:
    expired = conn.execute("SELECT expires_at FROM app_codes WHERE code=?", (old_code,)).fetchone()[0]
check("الكود ليه صلاحية", expired.startswith("2020"), expired)


# ---------------- 9) سجل الأخطاء ----------------
section("9) سجل الأخطاء")
boom = ValueError("قيمة غلط في الحساب")
err_id = m.log_error("message", boom, tenant=WS_A, user_id=A_OWNER)
check("الخطأ اتسجل", bool(err_id) and any(r[0] == err_id for r in m.recent_errors(10)), err_id)
check("الخطأ بيظهر في التجميع", any("قيمة غلط" in (r[2] or "") for r in m.error_stats(10)))
check("التنبيه بيطلع أول مرة", m.should_notify_error("message", boom) is True)
m.mark_error_notified(err_id)
check("مفيش تنبيه تاني في نفس الساعة", m.should_notify_error("message", boom) is False)
m.log_error("api GET /api/x", RuntimeError("انفجار تجريبي"), tenant=WS_A)
check("خطأ مختلف بيتسجل لوحده", len(m.error_stats(20)) >= 2, m.error_stats(20))
check("التنبيه بيطلع لنوع خطأ جديد", m.should_notify_error("api GET /api/x", RuntimeError("انفجار تجريبي")) is True)


# ---------------- 10) الـAPI ----------------
section("10) واجهة الـAPI")
PORT = int(os.getenv("MAINTPRO_TEST_PORT", "8091"))
env = dict(os.environ, MAINTPRO_APP_PORT=str(PORT), MAINTPRO_DB=str(DB))
server = subprocess.Popen([sys.executable, str(HERE / "api_server.py")], env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(2.0)
BASE = "http://127.0.0.1:%d" % PORT


def call(path, data=None, token=None, raw=False):
    request = urllib.request.Request(BASE + path, method="POST" if data is not None else "GET")
    body = None
    if data is not None:
        request.add_header("Content-Type", "application/json")
        body = json.dumps(data).encode()
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, body, timeout=10) as response:
            payload = response.read()
            return response.status, (payload if raw else json.loads(payload.decode()))
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            return error.code, json.loads(payload.decode())
        except Exception:
            return error.code, payload[:120]


try:
    status, page = call("/", raw=True)
    check("الصفحة بتتحمل", status == 200 and b"MaintPro" in page, status)
    check("فحص الصحة", call("/api/health")[1].get("ok") is True)

    status, manifest = call("/manifest.json", raw=True)
    try:
        manifest_json = json.loads(manifest.decode())
    except Exception:
        manifest_json = {}
    check("manifest موجود", status == 200 and manifest_json.get("display") == "standalone", status)
    check("manifest فيه أيقونات", len(manifest_json.get("icons") or []) >= 2,
          manifest_json.get("icons"))
    status, sw = call("/sw.js", raw=True)
    check("service worker متقدم", status == 200 and b"addEventListener" in sw, status)
    check("service worker بيكاشي الأيقونات", all(x.encode() in sw for x in
          ("/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png")), sw[:300])
    status, icon = call("/icon-192.png", raw=True)
    check("أيقونة 192", status == 200 and icon[:8] == b"\x89PNG\r\n\x1a\n", status)
    for _route, _file, _size in [
            ("/icon-192.png", "icon-192.png", (192, 192)),
            ("/icon-512.png", "icon-512.png", (512, 512)),
            ("/icon-maskable-512.png", "icon-maskable-512.png", (512, 512)),
            ("/apple-touch-icon.png", "apple-touch-icon.png", (192, 192))]:
        _r = urllib.request.urlopen(BASE + _route, timeout=10)
        _body = _r.read()
        if _route == "/apple-touch-icon.png":
            _expected = (HERE / "icon-192.png").read_bytes()
        else:
            _expected = (HERE / _file).read_bytes()
        check("%s 200 image/png exact" % _route,
              _r.status == 200 and _r.headers.get_content_type() == "image/png"
              and _body == _expected and _body[:8] == b"\x89PNG\r\n\x1a\n", _r.headers)
    _icons = manifest_json.get("icons") or []
    check("manifest maskable منفصل",
          any(x.get("src") == "/icon-maskable-512.png" and x.get("purpose") == "maskable"
              for x in _icons)
          and not any(x.get("src") == "/icon-512.png" and x.get("purpose") == "maskable"
                      for x in _icons), _icons)
    check("ملف مش موجود 404", call("/icon-999.png")[0] == 404)
    check("كود غلط مرفوض", call("/api/login", {"code": "000000"})[0] == 401)

    login_code = m.create_app_code(A_OWNER, WS_A)
    status, out = call("/api/login", {"code": login_code})
    token = out.get("token")
    check("تسجيل دخول", status == 200 and token, out)
    check("نفس كود الدخول مرفوض تاني", call("/api/login", {"code": login_code})[0] == 401)

    status, me = call("/api/me", token=token)
    check("/api/me", status == 200 and me["workspace"] == "شركة أ", me)
    check("عدد العملاء في me", me["counts"]["customers"] >= 1, me["counts"])

    check("من غير توكن مرفوض", call("/api/me")[0] == 401)
    check("توكن غلط مرفوض", call("/api/me", token="bogus")[0] == 401)

    status, added = call("/api/customers", {"company": "عميل API", "name": "تجربة", "phone": "01001234567"}, token=token)
    check("إضافة عميل من الـAPI", status == 200, added)
    status, customers = call("/api/customers", token=token)
    check("قائمة العملاء", status == 200 and len(customers["items"]) >= 2, len(customers.get("items", [])))

    api_customer = customers["items"][-1]["id"]
    status, quote = call("/api/quotes", {"customer_id": api_customer,
                                         "items": [{"description": "بند API", "quantity": 3, "unit_price": 250}]},
                         token=token)
    check("إنشاء عرض سعر", status == 200 and quote["total"] == 750.0, quote)
    status, quote_list = call("/api/quotes?customer_id=%d" % api_customer, token=token)
    check("قائمة عروض العميل", status == 200 and len(quote_list["items"]) == 1, quote_list)
    status, pdf = call("/api/quotes/%d/pdf" % quote["id"], token=token, raw=True)
    check("PDF عرض السعر من الـAPI", status == 200 and pdf[:4] == b"%PDF", status)

    status, invoice = call("/api/invoices", {"quote_id": quote["id"]}, token=token)
    check("فاتورة من عرض عبر الـAPI", status == 200 and invoice["id"], invoice)
    status, invoice_list = call("/api/invoices", token=token)
    check("قائمة الفواتير", status == 200 and invoice_list["items"], len(invoice_list.get("items", [])))
    status, pay = call("/api/payments", {"invoice_id": invoice["id"], "amount": 250, "method": "إنستاباي"}, token=token)
    check("تحصيل عبر الـAPI", status == 200, pay)
    status, pay_bad = call("/api/payments", {"invoice_id": invoice["id"], "amount": 99999}, token=token)
    check("تحصيل أكبر من المتبقي مرفوض", status == 400, pay_bad)
    status, inv_pdf = call("/api/invoices/%d/pdf" % invoice["id"], token=token, raw=True)
    check("PDF الفاتورة من الـAPI", status == 200 and inv_pdf[:4] == b"%PDF", status)

    status, share_q = call("/api/quotes/%d/share" % quote["id"], token=token)
    check("مشاركة عرض السعر", status == 200 and share_q["wa_url"].startswith("https://wa.me/20"),
          share_q)
    check("رسالة العرض فيها الرقم والإجمالي",
          ("عرض سعر رقم %d" % quote["id"]) in share_q["text"] and "750.00" in share_q["text"],
          share_q.get("text", "")[:120])
    check("رقم الواتساب اتظبط", share_q["wa_phone"] == "201001234567", share_q.get("wa_phone"))
    status, share_i = call("/api/invoices/%d/share" % invoice["id"], token=token)
    check("مشاركة الفاتورة", status == 200 and "المتبقي" in share_i["text"], share_i.get("text", "")[:120])
    check("مشاركة من غير توكن مرفوضة", call("/api/quotes/%d/share" % quote["id"])[0] == 401)
    check("مشاركة عرض مش موجود 404", call("/api/quotes/999999/share", token=token)[0] == 404)

    # إشعار دائن بيقلل المتبقي، والدفع الزيادة بيترفض (على فاتورة منفصلة عشان مانأثرش على التدفق)
    _cq, _ct = m.save_quote(api_customer, [{"description": "بند إشعار", "quantity": 1,
                                                     "unit_price": 1000}], "2026-12-12")
    status, _cinv = call("/api/invoices", {"quote_id": _cq}, token=token)
    check("فاتورة لاختبار الإشعار", status == 200 and _cinv.get("id"), _cinv)
    _iid = _cinv["id"]
    _row = [i for i in call("/api/invoices", token=token)[1]["items"] if i["id"] == _iid][0]
    _before = float(_row["remaining"])
    status, _cn = call("/api/credit-notes", {"invoice_id": _iid, "amount": 100,
                                             "reason": "خصم اختبار"}, token=token)
    check("إشعار دائن", status == 200, _cn)
    _row2 = [i for i in call("/api/invoices", token=token)[1]["items"] if i["id"] == _iid][0]
    check("المتبقي نزل بقيمة الإشعار", abs(float(_row2["remaining"]) - (_before - 100)) < 0.01,
          (_before, _row2.get("remaining")))
    check("الفاتورة بتورّي الإشعار", abs(float(_row2.get("credited") or 0) - 100.0) < 0.01,
          _row2.get("credited"))
    status, over = call("/api/payments", {"invoice_id": _iid,
                                          "amount": float(_row2["remaining"]) + 10,
                                          "method": "نقدي"}, token=token)
    check("دفع أكبر من المتبقي بعد الإشعار مرفوض", status == 400, over)

    m.add_customer("عميل بدون رقم", "تجربة", "", "عنوان")
    no_phone = [row[0] for row in m.get_customers() if row[1] == "عميل بدون رقم"][0]
    nq_id, _nq_total = m.save_quote(no_phone, [{"description": "بند", "quantity": 1, "unit_price": 50}], "2026-12-12")
    status, share_np = call("/api/quotes/%d/share" % nq_id, token=token)
    check("عميل بدون رقم: مفيش رابط واتساب", status == 200 and share_np["wa_url"] == "", share_np)

    status, staff = call("/api/staff", token=token)
    check("/api/staff", status == 200 and staff["is_owner"] is True and len(staff["items"]) >= 2, staff)
    check("صاحب الشغل مبيتشالش", m.remove_workspace_member(WS_A, A_OWNER)[0] is False)
    check("مينفعش ينزل موظف وهو صاحب وحيد",
          m.set_member_role(WS_A, A_OWNER, "staff")[0] is False)

    status, invite = call("/api/staff/invite", {}, token=token)
    check("كود دعوة من التطبيق", status == 200 and len(invite.get("code", "")) == 8, invite)
    check("كود الدعوة شغال في البوت", m.join_workspace(5005, invite["code"]) is True)

    staff_code = m.create_app_code(3003, WS_A)
    status, staff_login = call("/api/login", {"code": staff_code})
    staff_token = staff_login.get("token")
    check("دخول الموظف", status == 200 and staff_token, staff_login)
    status, staff_view = call("/api/staff", token=staff_token)
    check("الموظف بيشوف الفريق بس مش بيعدل", staff_view["is_owner"] is False, staff_view.get("is_owner"))
    check("الموظف ممنوع يعمل كود دعوة", call("/api/staff/invite", {}, token=staff_token)[0] == 403)
    check("الموظف ممنوع يشيل حد",
          call("/api/staff/remove", {"user_id": A_OWNER}, token=staff_token)[0] == 403)

    status, promoted = call("/api/staff/role", {"user_id": 3003, "role": "owner"}, token=token)
    check("ترقية موظف لصاحب", status == 200 and promoted["role"] == "owner", promoted)
    status, removed = call("/api/staff/remove", {"user_id": 3003}, token=token)
    check("شيل عضو", status == 200, removed)
    # الشيل بقى «إيقاف» مش حذف: البيانات التاريخية تفضل صح والرجوع ممكن.
    check("العضو بقى موقوف", m.member_status(WS_A, 3003) == "suspended", m.member_status(WS_A, 3003))
    check("العضو الموقوف مش قادر يدخل",
          m.login_app_account("01000003003", "staffpass123") is None)
    status, restored = call("/api/staff/status", {"user_id": 3003, "status": "active"}, token=token)
    check("إرجاع العضو الموقوف", status == 200 and m.member_status(WS_A, 3003) == "active",
          [status, m.member_status(WS_A, 3003)])
    import datetime as _dt
    _invs = call("/api/invoices", token=token)[1].get("items") or []
    _inv_id = (_invs[0]["id"] if _invs else None)
    _invs = call("/api/invoices", token=token)[1].get("items") or []
    _inv_id = (_invs[0]["id"] if _invs else None)
    _cl = call("/api/customers", token=token)[1].get("items") or []
    _cust_id = _cl[0]["id"] if _cl else None
    # الإشعار الدائن: بيرفض أكبر من المتبقي، وبيقبل الصح
    status, over = call("/api/credit-notes", {"invoice_id": _inv_id, "amount": 999999, "reason": "خصم"}, token=token)
    check("الإشعار أكبر من المتبقي مرفوض", status == 400, over)
    status, cn = call("/api/credit-notes", {"invoice_id": _inv_id, "amount": 100, "reason": "مرتجع"}, token=token)
    check("إشعار دائن بمبلغ صح", status == 200 and cn.get("id"), cn)
    status, cn_list = call("/api/invoices/%s/credit-notes" % _inv_id, token=token)
    check("قائمة الإشعارات الدائنة", status == 200 and len(cn_list.get("items", [])) >= 1, status)

    # إعادة جدولة العقد
    status, con = call("/api/contracts", {"customer_id": _cust_id, "equipment": "Elevator",
        "site": "Main", "frequency_days": 30,
        "next_date": (_dt.date.today() + _dt.timedelta(days=5)).isoformat()}, token=token)
    check("إنشاء عقد للجدولة", status == 200, con)
    status, rs = call("/api/contracts/reschedule", {"contract_id": con.get("id"), "date": "2027-03-01",
                                                    "reason": "طلب العميل"}, token=token)
    check("إعادة جدولة العقد", status == 200 and rs.get("new") == "2027-03-01", rs)
    status, bad = call("/api/contracts/reschedule", {"contract_id": con.get("id"), "date": "not-a-date"}, token=token)
    check("تاريخ جدولة غلط مرفوض", status == 400, bad)

    # الأرشفة: عميل عليه حركة بيتأرشف مش يتحذف، والرجوع شغال
    status, arch = call("/api/customers/%s/archive" % _cust_id, {"archived": True}, token=token)
    check("أرشفة عميل", status == 200, arch)
    status, listed = call("/api/customers", token=token)
    check("المؤرشف اختفى من القائمة", all(str(c["id"]) != str(_cust_id) for c in listed.get("items", [])), status)
    status, arch_list = call("/api/customers?archived=1", token=token)
    check("المؤرشف بيظهر في قائمة المؤرشفين",
          any(str(c["id"]) == str(_cust_id) for c in arch_list.get("items", [])), status)
    status, dele = call("/api/customers/%s/delete" % _cust_id, {}, token=token)
    check("حذف عميل عليه حركة مرفوض", status == 400, dele)
    status, back = call("/api/customers/%s/archive" % _cust_id, {"archived": False}, token=token)
    check("إرجاع المؤرشف", status == 200, back)
    status, listed2 = call("/api/customers", token=token)
    check("المرجّع رجع للقائمة", any(str(c["id"]) == str(_cust_id) for c in listed2.get("items", [])), status)

    # الفواتير المتكررة: فاتورة واحدة لكل دورة، مفيش تكرار
    import datetime as _dt
    past = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
    _cust_id = (added or {}).get("id") or (customers.get("items") or [{}])[0].get("id")
    status, rec = call("/api/recurring", {"customer_id": _cust_id, "title": "Monthly visit",
        "items": [{"description": "Monthly visit", "quantity": 1, "unit_price": 1800}],
        "frequency_days": 30, "next_date": past}, token=token)
    check("إنشاء قالب متكرر", status == 200 and rec.get("id"), rec)
    status, run1 = call("/api/recurring/run", {}, token=token)
    check("المتكررة ولّدت فاتورة", status == 200 and run1.get("ran") == 1, run1)
    status, run2 = call("/api/recurring/run", {}, token=token)
    check("المتكررة مش بتتكرر", status == 200 and run2.get("ran") == 0, run2)
    status, bk = call("/api/backup/workspace", token=token)
    check("نسخة احتياطية لصاحب الشركة", status == 200, status)

    check("مينفعش توقف نفسك",
          call("/api/staff/status", {"user_id": A_OWNER, "status": "suspended"}, token=token)[0] == 400)
    # نرجّعه موظف تاني عشان باقي الفحوصات تفترض إنه عضو محدود مش صاحب.
    call("/api/staff/role", {"user_id": 3003, "role": "staff"}, token=token)
    check("صلاحية غير معروفة مرفوضة",
          call("/api/staff/role", {"user_id": A_OWNER, "role": "boss"}, token=token)[0] == 400)

    m.CURRENT_TENANT.set(WS_A)
    m.add_maintenance_report(api_customer, "موتور المصعد", "صوت غريب", "شد السير وتغيير رولمان",
                             "رولمان بلي", "م. سيد", "2026-12-12")
    status, reps = call("/api/reports?customer_id=%d" % api_customer, token=token)
    check("تقارير الصيانة", status == 200 and len(reps["items"]) == 1, reps)
    check("التقرير فيه المعدة والعطل",
          reps["items"][0]["equipment"] == "موتور المصعد" and "صوت غريب" in reps["items"][0]["problem"],
          reps["items"])
    status, rpdf = call("/api/reports/%d/pdf" % reps["items"][0]["id"], token=token, raw=True)
    check("PDF تقرير الصيانة", status == 200 and rpdf[:4] == b"%PDF", status)
    check("تقرير مش موجود 404", call("/api/reports/999999/pdf", token=token)[0] == 404)
    check("تقارير من غير عميل مرفوضة", call("/api/reports", token=token)[0] == 400)
    check("عدد التقارير في me", call("/api/me", token=token)[1]["counts"]["reports"] >= 1)

    status, fin = call("/api/finance", token=token)
    check("/api/finance", status == 200 and "all_time" in fin, list(fin)[:5])
    check("الفواتير والمحصّل أرقام", fin["all_time"]["invoices_total"] > 0 and fin["all_time"]["collected"] >= 250,
          fin["all_time"])
    check("الصافي = محصّل - مصروفات",
          abs(fin["all_time"]["net"] - (fin["all_time"]["collected"] - fin["all_time"]["expenses"])) < 0.01,
          fin["all_time"])
    check("على الحساب = فواتير - محصّل",
          abs(fin["all_time"]["outstanding"] - (fin["all_time"]["invoices_total"] - fin["all_time"]["collected"])) < 0.01,
          fin["all_time"])
    check("٦ شهور في الرسم", len(fin["monthly"]) == 6, len(fin["monthly"]))
    check("الشهور من الأحدث للأقدم",
          fin["monthly"][0]["month"] == datetime.now().strftime("%Y-%m")
          and fin["monthly"][1]["month"] < fin["monthly"][0]["month"], fin["monthly"][0])
    check("أكبر العملاء", len(fin["top_customers"]) >= 1, fin["top_customers"])
    check("ملخص آخر 30 يوم", fin["period"]["quotes_count"] >= 1, fin["period"])

    status, newrep = call("/api/reports", {"customer_id": api_customer, "equipment": "طلمبة مياه",
                                           "problem": "تسريب", "solution": "تغيير جوان",
                                           "parts": "جوان", "technician": "م. حسن"}, token=token)
    check("تسجيل تقرير من التطبيق", status == 200 and newrep.get("id"), newrep)
    status, reps2 = call("/api/reports?customer_id=%d" % api_customer, token=token)
    check("التقرير الجديد ظهر في القائمة",
          any(r["id"] == newrep["id"] for r in reps2["items"]), [r["id"] for r in reps2["items"]])
    check("التقرير الجديد ليه PDF", call(newrep["pdf"], token=token, raw=True)[1][:4] == b"%PDF")
    check("تقرير ناقص مرفوض",
          call("/api/reports", {"customer_id": api_customer, "equipment": "x"}, token=token)[0] == 400)
    check("تقرير لعميل مش موجود 404",
          call("/api/reports", {"customer_id": 999999, "equipment": "x", "problem": "y", "solution": "z"},
               token=token)[0] == 404)

    import base64 as _b64
    import struct as _struct
    import zlib as _zlib

    def _make_png(width=200, height=120):
        rows = b"".join(b"\x00" + bytes((x * 7 + y * 13) % 256 for x in range(width * 3))
                        for y in range(height))

        def chunk(tag, data):
            body = _struct.pack(">I", len(data)) + tag + data
            return body + _struct.pack(">I", _zlib.crc32(tag + data) & 0xFFFFFFFF)

        header = _struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IDAT", _zlib.compress(rows)) + chunk(b"IEND", b""))

    png = _b64.b64encode(_make_png()).decode()
    status, signed = call("/api/reports/%d/signature" % newrep["id"],
                          {"image": "data:image/png;base64," + png}, token=token)
    check("حفظ توقيع العميل", status == 200 and signed.get("signed") is True, signed)
    check("التوقيع اتخزن في القاعدة",
          bool(m.get_report_signature(newrep["id"])), m.get_report_signature(newrep["id"]))
    status, reps3 = call("/api/reports?customer_id=%d" % api_customer, token=token)
    check("التقرير اتعلّم إنه موقّع",
          any(r["id"] == newrep["id"] and r["signed"] for r in reps3["items"]), reps3["items"])
    check("توقيع فاضي مرفوض",
          call("/api/reports/%d/signature" % newrep["id"], {"image": "data:image/png;base64,AAAA"},
               token=token)[0] == 400)
    check("توقيع صغير أوي مرفوض",
          call("/api/reports/%d/signature" % newrep["id"],
               {"image": "data:image/png;base64," + _b64.b64encode(_make_png(10, 10)).decode()},
               token=token)[0] == 400)
    check("توقيع مش PNG مرفوض",
          call("/api/reports/%d/signature" % newrep["id"],
               {"image": "data:image/png;base64," + _b64.b64encode(b"x" * 400).decode()},
               token=token)[0] == 400)
    check("توقيع لتقرير مش موجود 404",
          call("/api/reports/999999/signature", {"image": "data:image/png;base64," + png},
               token=token)[0] == 404)
    status, signed_pdf = call("/api/reports/%d/pdf" % newrep["id"], token=token, raw=True)
    check("PDF بعد التوقيع", status == 200 and signed_pdf[:4] == b"%PDF" and len(signed_pdf) > 4000, status)

    status, exp_before = call("/api/expenses", token=token)
    check("قائمة المصروفات", status == 200 and isinstance(exp_before["items"], list), exp_before.get("count"))
    base_total = exp_before["month_total"]
    status, added_exp = call("/api/expenses", {"description": "قطع غيار من الوكيل", "amount": 350,
                                              "category": "خامات"}, token=token)
    check("تسجيل مصروف", status == 200 and added_exp.get("id"), added_exp)
    check("إجمالي الشهر زاد",
          abs(added_exp["month_total"] - (base_total + 350)) < 0.01, (base_total, added_exp["month_total"]))
    status, exp_after = call("/api/expenses", token=token)
    check("المصروف ظهر في القائمة",
          any(x["id"] == added_exp["id"] for x in exp_after["items"]), [x["id"] for x in exp_after["items"]])
    check("مصروف بدون وصف مرفوض",
          call("/api/expenses", {"amount": 10}, token=token)[0] == 400)
    check("مصروف بمبلغ صفر مرفوض",
          call("/api/expenses", {"description": "x", "amount": 0}, token=token)[0] == 400)
    check("مصروف بعميل شركة تانية مرفوض (هجوم .120)",
          call("/api/expenses", {"description": "x", "amount": 10,
                                 "customer_id": DB_["customer"]}, token=token)[0] == 400)
    check("مصروف بخزنة مش بتاعة الشركة مرفوض (هجوم .120)",
          call("/api/expenses", {"description": "x", "amount": 10, "box_id": 999999},
               token=token)[0] == 400)
    status, exp_c = call("/api/expenses", {"description": "مصروف على عميل الشركة", "amount": 50,
                                           "customer_id": DA["customer"]}, token=token)
    check("مصروف على عميل شركته شغال", status == 200 and exp_c.get("id"), exp_c)
    check("مصروف بمبلغ غلط مرفوض",
          call("/api/expenses", {"description": "x", "amount": "abc"}, token=token)[0] == 400)

    m.CURRENT_TENANT.set(WS_A)
    status, parts0 = call("/api/parts", token=token)
    check("قائمة المخزون", status == 200 and isinstance(parts0["items"], list), parts0.get("count"))
    status, added_part = call("/api/parts", {"name": "رولمان بلي 6205", "quantity": 10,
                                             "unit_cost": 75, "min_quantity": 3}, token=token)
    check("إضافة قطعة", status == 200 and added_part["quantity"] == 10, added_part)
    status, again = call("/api/parts", {"name": "رولمان بلي 6205", "quantity": 5}, token=token)
    check("توريد بيزوّد الكمية", status == 200 and again["quantity"] == 15, again)
    status, used = call("/api/parts/use", {"name": "رولمان بلي 6205", "quantity": 12}, token=token)
    check("صرف من المخزون", status == 200 and used["quantity"] == 3, used)
    status, parts1 = call("/api/parts", token=token)
    check("القطعة بقت تحت حد التنبيه",
          any(x["name"] == "رولمان بلي 6205" and x["low"] for x in parts1["items"]), parts1["items"])
    check("قيمة المخزون بتتحسب", parts1["stock_value"] > 0, parts1["stock_value"])
    check("صرف أكبر من المتاح مرفوض",
          call("/api/parts/use", {"name": "رولمان بلي 6205", "quantity": 99}, token=token)[0] == 400)
    check("صرف قطعة مش موجودة 404",
          call("/api/parts/use", {"name": "حاجة مش موجودة", "quantity": 1}, token=token)[0] == 404)
    check("قطعة بدون اسم مرفوض", call("/api/parts", {"quantity": 5}, token=token)[0] == 400)
    check("كمية صفر مرفوضة", call("/api/parts", {"name": "x", "quantity": 0}, token=token)[0] == 400)

    status, arr = call("/api/arrears", token=token)
    check("قائمة المتأخرات", status == 200 and isinstance(arr["items"], list), arr.get("count"))
    check("إجمالي المتأخرات رقم", arr["total"] >= 0, arr["total"])
    open_inv = next((x for x in arr["items"] if x["id"] == invoice["id"]), None)
    check("الفاتورة المفتوحة في المتأخرات", open_inv is not None, [x["id"] for x in arr["items"]])
    if open_inv:
        check("المتبقي صح", abs(open_inv["remaining"] - (750.0 - 250.0)) < 0.01, open_inv)
        status, rem = call("/api/invoices/%d/remind" % invoice["id"], token=token)
        check("رسالة تذكير جاهزة", status == 200 and rem["wa_url"].startswith("https://wa.me/20"), rem)
        check("التذكير فيه المتبقي", "500.00" in rem["text"], rem.get("text", "")[:120])
    check("تذكير لفاتورة مش موجودة 404",
          call("/api/invoices/999999/remind", token=token)[0] == 404)

    status, one_cust = call("/api/customers/%d" % api_customer, token=token)
    check("بيانات عميل واحد", status == 200 and one_cust["id"] == api_customer, one_cust)
    status, edited = call("/api/customers/%d" % api_customer,
                          {"phone": "01112223344", "address": "سموحة - شارع فؤاد"}, token=token)
    check("تعديل بيانات العميل", status == 200 and "phone" in edited["changed"], edited)
    check("التعديل اتخزن", call("/api/customers/%d" % api_customer, token=token)[1]["phone"] == "01112223344")
    status, searched = call("/api/customers?q=0111222", token=token)
    check("البحث في العملاء", status == 200 and any(c["id"] == api_customer for c in searched["items"]),
          searched.get("count"))
    check("تعديل باسم فاضي مرفوض",
          call("/api/customers/%d" % api_customer, {"name": " "}, token=token)[0] == 400)
    check("تعديل عميل مش موجود 404",
          call("/api/customers/999999", {"phone": "0100"}, token=token)[0] == 404)

    status, csv_bytes = call("/api/export/customers.csv", token=token, raw=True)
    text = csv_bytes.decode("utf-8", "ignore")
    check("تصدير العملاء CSV", status == 200 and text.startswith("\ufeffid,company"), text[:60])
    check("التصدير فيه العميل", "عميل API" in text, text[:120])
    status, csv_inv = call("/api/export/invoices.csv", token=token, raw=True)
    check("تصدير الفواتير CSV", status == 200 and b"invoice_date" in csv_inv, status)
    status, csv_exp = call("/api/export/expenses.csv", token=token, raw=True)
    check("تصدير المصروفات CSV", status == 200 and "قطع غيار من الوكيل".encode() in csv_exp, status)
    check("تصدير نوع غلط 404", call("/api/export/nothing.csv", token=token)[0] == 404)
    data_staff_code = m.create_app_code(3003, WS_A)
    data_staff_token = call("/api/login", {"code": data_staff_code})[1].get("token")
    check("التصدير للموظف ممنوع", call("/api/export/customers.csv", token=data_staff_token)[0] == 403)

    status, backup = call("/api/backup", token=token, raw=True)
    check("نسخة احتياطية", status == 200 and backup[:2] == b"PK", status)
    check("النسخة فيها البيان والقاعدة",
          b"manifest.json" in backup and b"maintpro.db" in backup, len(backup))
    check("النسخة للموظف ممنوعة", call("/api/backup", token=data_staff_token)[0] == 403)
    other_owner_code = m.create_app_code(4004, WS_C)
    other_owner_token = call("/api/login", {"code": other_owner_code})[1].get("token")
    check("النسخة الكاملة لصاحب شركة تانية ممنوعة",
          call("/api/backup", token=other_owner_token)[0] == 403)
    check("التصدير لصاحب شركة تانية شغال",
          call("/api/export/customers.csv", token=other_owner_token, raw=True)[0] == 200)

    status, errs = call("/api/errors", token=token)
    check("/api/errors", status == 200 and len(errs["items"]) >= 2, errs.get("items"))
    check("الخطأ فيه عدد المرات", any(i["times"] >= 1 for i in errs["items"]), errs.get("items"))

    member_code = m.create_app_code(5005, WS_A)
    member_login = call("/api/login", {"code": member_code})[1]
    member_token = member_login.get("token")
    check("الموظف ممنوع من شاشة الأخطاء", call("/api/errors", token=member_token)[0] == 403)
    check("الموظف ممنوع من الأرباح", call("/api/finance", token=member_token)[0] == 403)
    check("الموظف ممنوع يمسح السجل",
          call("/api/errors/clear", {}, token=member_token)[0] == 403)
    check("صاحب شركة تانية ممنوع من سجل الأخطاء",
          call("/api/errors", token=other_owner_token)[0] == 403)
    check("صاحب شركة تانية ممنوع من مسح السجل",
          call("/api/errors/clear", {}, token=other_owner_token)[0] == 403)

    status, contracts = call("/api/contracts", token=token)
    check("/api/contracts", status == 200 and isinstance(contracts.get("items"), list), contracts)

    status, made = call("/api/contracts", {"customer_id": api_customer, "equipment": "موتور تجربة",
                                           "site": "فرع API", "frequency_days": 60,
                                           "next_due": "2026-12-20"}, token=token)
    check("إضافة عقد من الـAPI", status == 200 and made["id"], made)
    check("الدورية اتسجلت", made["frequency_days"] == 60, made)
    check("عقد بدون معدة مرفوض",
          call("/api/contracts", {"customer_id": api_customer, "equipment": " "}, token=token)[0] == 400)
    check("عقد بعميل غلط مرفوض",
          call("/api/contracts", {"customer_id": 999999, "equipment": "x"}, token=token)[0] == 400)

    status, done = call("/api/contracts/%d/done" % made["id"], {}, token=token)
    check("تمت الزيارة عبر الـAPI", status == 200 and done["next_due"] > "2026-12-20", done)
    check("عقد مش موجود 404", call("/api/contracts/999999/done", {}, token=token)[0] == 404)
    status, all_contracts = call("/api/contracts?all=1", token=token)
    check("قائمة العقود كلها", status == 200 and any(c["id"] == made["id"] for c in all_contracts["items"]),
          len(all_contracts.get("items", [])))

    section("شاشة الفني")
    check("شاشة الفني محتاجة تسجيل دخول", call("/api/field")[0] == 401)
    status, late = call("/api/contracts", {"customer_id": api_customer, "equipment": "مضخة متأخرة",
                                           "site": "فرع API", "frequency_days": 30,
                                           "next_due": "2026-12-01"}, token=token)
    check("عقد متأخر للتجربة", status == 200 and late["id"], late)
    status, field = call("/api/field", token=token)
    mine = [v for v in field.get("visits", []) if v["contract_id"] == late["id"]]
    check("زيارة متأخرة ظاهرة للفني",
          status == 200 and mine and mine[0]["equipment"] == "مضخة متأخرة"
          and mine[0]["late_days"] >= 1, field.get("visits"))
    check("شاشة الفني بتعد تقارير النهاردة", isinstance(field.get("reports_today"), int), field)
    status, field_report = call("/api/reports", {"customer_id": api_customer, "equipment": "مضخة متأخرة",
                                                 "problem": "تسريب", "solution": "تغيير الجوان",
                                                 "technician": "فني الميدان"}, token=token)
    check("تقرير من شاشة الفني اتحفظ", status == 200 and field_report["id"], field_report)
    call("/api/contracts/%d/done" % late["id"], {}, token=token)
    status, field2 = call("/api/field", token=token)
    check("الزيارة اختفت بعد التتميم",
          not any(v["contract_id"] == late["id"] for v in field2.get("visits", [])), field2.get("visits"))
    check("زرار زيارات النهاردة في الواجهة", b'id="goField"' in page)

    section("تعيين الزيارة للفني")
    check("حفظ اسم الفني", call("/api/me/name", {"name": "فني الميدان"}, token=member_token)[0] == 200)
    check("اسم فاضي مرفوض", call("/api/me/name", {"name": " "}, token=member_token)[0] == 400)
    status, field_owner = call("/api/field", token=token)
    check("صاحب الشغل شايف الفريق بأسماء",
          status == 200 and any(m.get("name") == "فني الميدان" for m in field_owner.get("team", [])),
          field_owner.get("team"))
    status, late2 = call("/api/contracts", {"customer_id": api_customer, "equipment": "مضخة تعيين",
                                            "site": "فرع API", "frequency_days": 30,
                                            "next_due": "2026-12-02"}, token=token)
    check("عقد للتعيين", status == 200 and late2["id"], late2)
    member_id = None
    status, staff_list = call("/api/staff", token=token)
    for item in staff_list.get("items", []):
        if item.get("name") == "فني الميدان":
            member_id = item["user_id"]
    check("الموظف ظاهر في الفريق باسمه", member_id is not None, staff_list.get("items"))
    check("الموظف ممنوع يعيّن زيارة",
          call("/api/contracts/%d/assign" % late2["id"], {"technician_id": member_id}, token=member_token)[0] == 403)
    status, assigned = call("/api/contracts/%d/assign" % late2["id"], {"technician_id": member_id}, token=token)
    check("التعيين اتحفظ", status == 200 and assigned["technician"] == "فني الميدان", assigned)
    with m.db() as conn:
        queued = conn.execute("SELECT COUNT(*) FROM notify_queue WHERE user_id=?", (member_id,)).fetchone()[0]
    check("الفني وصله إشعار تعيين", queued >= 1, queued)
    check("رسالة الصبح فيها زياراته", "زياراتك" in m.staff_visits_text(WS_A, member_id),
          m.staff_visits_text(WS_A, member_id))
    status, field_staff = call("/api/field", token=member_token)
    check("الفني شايف الزيارة المعيّنة له",
          any(v["contract_id"] == late2["id"] and v["technician"] == "فني الميدان"
              for v in field_staff.get("visits", [])), field_staff.get("visits"))
    status, other = call("/api/contracts", {"customer_id": api_customer, "equipment": "زيارة مش معيّنة",
                                            "site": "فرع API", "frequency_days": 30,
                                            "next_due": "2026-12-03"}, token=token)
    status, field_staff2 = call("/api/field", token=member_token)
    check("الزيارة مش المعيّنة كمان ظاهرة للفني",
          any(v["contract_id"] == other["id"] for v in field_staff2.get("visits", [])), field_staff2.get("visits"))
    check("الفني مش شايف فريق التعيين", field_staff2.get("team") == [], field_staff2.get("team"))
    check("إلغاء التعيين", call("/api/contracts/%d/assign" % late2["id"], {"technician_id": None},
                               token=token)[1].get("technician") == "")
    check("زرار حفظ الاسم في الواجهة", b'id="saveName"' in page)
    check("اختيار الفني في الواجهة", b'data-saveassign' in page)
    check("شريط التنبيه السريع موجود", b'id="toast"' in page)
    check("حركة دخول الشاشات", b"screenIn" in page)
    check("هياكل تحميل متحركة", b"skeleton" in page)
    check("زرار الرجوع بيرجع لصفحة قبلها", b"popstate" in page and b"pushState" in page)
    env_no_tg = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    probe = subprocess.run([sys.executable, "-c",
                            "import MaintPro_Arabic as m; print('OK' if m.TELEGRAM_AVAILABLE is False else 'HAS')"],
                           cwd=str(HERE), env=env_no_tg, capture_output=True, text=True)
    check("البوت بيشغّل الواجهة معاه", hasattr(m, "start_web_server") and callable(m.start_web_server))
    check("البرنامج بيفتح من غير مكتبة تلجرام", probe.stdout.strip() == "OK",
          (probe.stdout + probe.stderr)[-200:])
    check("تاريخ اليوم في الرئيسية", b'id="todayLine"' in page)

    section("حساب من التطبيق من غير تلجرام")
    status, reg = call("/api/register", {"company": "شركة التطبيق", "name": "صاحب الحساب",
                                         "phone": "01555000111", "password": "app12345"})
    check("إنشاء حساب من التطبيق", status == 200 and reg.get("token"), reg)
    app_token = reg.get("token")
    check("الحساب الجديد بيفتح الواجهة", call("/api/me", token=app_token)[0] == 200)
    status, login_ok = call("/api/login", {"phone": "01555000111", "password": "app12345"})
    check("دخول بكلمة السر", status == 200 and login_ok.get("token"), login_ok)
    check("كلمة سر غلط مرفوض",
          call("/api/login", {"phone": "01555000111", "password": "غلط"})[0] == 401)
    check("نفس الرقم ميتسجلش مرتين",
          call("/api/register", {"company": "تاني", "name": "تاني",
                                 "phone": "01555000111", "password": "app12345"})[0] == 400)
    check("كلمة سر قصيرة مرفوضة",
          call("/api/register", {"company": "شركة", "name": "اسم",
                                 "phone": "01555000222", "password": "123"})[0] == 400)
    check("شاشة الدخول فيها حساب جديد", b'id="regCompany"' in page)
    check("شاشة ربط المساحة القديمة", b'id="claimCode"' in page)
    claim_code = m.ensure_claim_code()
    check("كود الربط بيتولد", bool(claim_code) and len(claim_code) == 6, claim_code)
    check("كود ربط غلط مرفوض",
          call("/api/claim", {"code": "XXXXXX", "phone": "01555000333", "password": "app12345"})[0] == 400)
    status, claimed = call("/api/claim", {"code": claim_code, "phone": "01555000333", "password": "app12345"})
    check("الربط بمساحة عمل موجودة شغال", status == 200 and claimed.get("token"), claimed)
    check("بعد الربط الكود بيتلغي",
          call("/api/claim", {"code": claim_code, "phone": "01555000444", "password": "app12345"})[0] == 400)
    check("الدخول بعد الربط بكلمة السر",
          call("/api/login", {"phone": "01555000333", "password": "app12345"})[0] == 200)
    # ---- هجوم .120: التسجيل ما ياخدش مساحة موجودة ولا صلاحية المنصة ----
    atk_db = str(HERE / "attack_test.db")
    for _f in (atk_db, atk_db + "-wal", atk_db + "-shm"):
        if os.path.exists(_f):
            os.remove(_f)
    atk_code = (
        "import json,os,sys; sys.path.insert(0,'.')\n"
        "import MaintPro_Arabic as m\n"
        "m.init_db()\n"
        "with m.db() as c:\n"
        "    c.execute(\"INSERT OR IGNORE INTO workspaces(id,name,created_at) VALUES(1,'شركة المالك','2026-12-01 10:00:00')\")\n"
        "    c.execute(\"INSERT OR IGNORE INTO workspace_members(workspace_id,telegram_user_id,role,joined_at,name,phone,password_hash) VALUES(1,555001,'owner','2026-12-01 10:00:00','المالك','','')\")\n"
        "    c.execute(\"INSERT OR IGNORE INTO platform_admins(telegram_user_id,note,created_at) VALUES(555001,'op','2026-12-01 10:00:00')\")\n"
        "res, err = m.register_app_account('شركة المهاجم','مهاجم','01200000000','secret123')\n"
        "with m.db() as c:\n"
        "    ph = c.execute('SELECT phone FROM workspace_members WHERE telegram_user_id=555001').fetchone()[0]\n"
        "    adm = c.execute('SELECT COUNT(*) FROM platform_admins WHERE telegram_user_id=?',(res['user_id'],)).fetchone()[0]\n"
        "    nws = c.execute('SELECT COUNT(*) FROM workspaces').fetchone()[0]\n"
        "print(json.dumps({'ws':res['workspace_id'],'uid':res['user_id'],'phone':ph or '',"
        "'adm':adm,'nws':nws,'admin':m.is_bot_admin(res['user_id'])}))\n"
    )
    atk_env = dict(env_no_tg, MAINTPRO_DB=atk_db)
    atk_env.pop("MAINTPRO_PLATFORM_ADMIN_IDS", None)
    atk_out = subprocess.run([sys.executable, "-c", atk_code], cwd=str(HERE),
                             env=atk_env, capture_output=True, text=True)
    try:
        atk = json.loads(atk_out.stdout.strip().splitlines()[-1])
    except Exception:
        atk = {}
    check("التسجيل ما استولاش على مساحة العمل 1 (هجوم .120)",
          atk.get("ws") not in (None, 1), (atk_out.stdout + atk_out.stderr)[-200:])
    check("التسجيل ما خدش حساب مسؤول منصة موجود",
          atk.get("uid") not in (None, 555001) and atk.get("adm") == 0, atk)
    check("صف المالك القديم ما اتلمسش", atk.get("phone") == "", atk)
    check("التسجيل عمل مساحة جديدة", atk.get("nws") == 2, atk)
    check("المسجّل الجديد مش مسؤول منصة", atk.get("admin") is False, atk)
    for _f in (atk_db, atk_db + "-wal", atk_db + "-shm"):
        if os.path.exists(_f):
            os.remove(_f)

    section("البحث بالـ AI")
    check("البحث بالـAI محتاج تسجيل دخول",
          call("/api/ai/product", {"query": "موتور مصعد"})[0] == 401)
    check("البحث بالـAI بيرفض سؤال فاضي",
          call("/api/ai/product", {"query": ""}, token=token)[0] == 400)
    status, ai_out = call("/api/ai/product", {"query": "موتور مصعد 6 حصان"}, token=token)
    check("البحث بالـAI بيقول إن مفتاح Gemini ناقص",
          status == 400 and "Gemini" in (ai_out.get("error") or ""), ai_out)
    check("زر بحث AI موجود في الواجهة", b'id="goAi"' in page)
    status, img_out = call("/api/ai/product", {"query": "", "image": "AAAA"}, token=token)
    check("البحث بالصورة من غير كلام شغال", status == 400 and "Gemini" in (img_out.get("error") or ""), img_out)
    check("صورة كبيرة مرفوضة",
          call("/api/ai/product", {"query": "x", "image": "A" * 6000001}, token=token)[0] == 400)
    check("زرار صورة المنتج في الواجهة", b'id="aiPhoto"' in page)
    check("زرار ضيف للمخزون جنب نتيجة البحث", b'id="aiAddPart"' in page)

    check("مسار غلط 404", call("/api/nothing-here")[0] == 404)
    status, cleared = call("/api/errors/clear", {}, token=token)
    check("مسح سجل الأخطاء", status == 200 and call("/api/errors", token=token)[1]["items"] == [])

    # ---- الباقات الجديدة + الأيقونة ----
    status, _pl = call("/api/plans", token=token)
    _codes = {x["code"]: x for x in (_pl.get("items") or [])}
    check("API الباقات فيه التلاتة",
          status == 200 and {"workshop", "company", "contractor"} <= set(_codes), list(_codes))
    check("API: مقاول 1490 شهري / 14900 سنوي",
          _codes.get("contractor", {}).get("price") == 1490
          and _codes["contractor"].get("price_year") == 14900, _codes.get("contractor"))
    check("API: التجربة ١٤ يوم", _pl.get("trial_days") == 14, _pl.get("trial_days"))
    status, _fav = call("/favicon.ico", raw=True)
    check("favicon.ico بيرجع أيقونة", status == 200 and _fav[:8] == b"\x89PNG\r\n\x1a\n", status)
    check("favicon.ico زي .122", status == 200 and _fav == (HERE / "icon-192.png").read_bytes(), len(_fav))
    status, _ati = call("/apple-touch-icon.png", raw=True)
    check("apple-touch-icon بيرجع أيقونة", status == 200 and _ati[:4] == b"\x89PNG", status)

    # ---- حدود المستخدمين: ورشة ترفض الرابع، مقاول يقبل العشرين ويرفض الـ٢٦ ----
    def _new_workspace(phone, company):
        st, out = call("/api/register", {"company": company, "name": "مالك", "phone": phone,
                                         "password": "Test123456"})
        return out.get("token")

    def _owner_id(ws):
        with m.db() as _c:
            _row = _c.execute("""SELECT telegram_user_id FROM workspace_members
                                 WHERE workspace_id=? AND role='owner' LIMIT 1""", (ws,)).fetchone()
        return _row[0] if _row else None

    def _fill_core(ws, start, count):
        """انضمام بكود دعوة على نفس مسار /api/join (من غير حد الـIP في التست)."""
        _owner = _owner_id(ws)
        _made, _rej, _last = 0, 0, ""
        for i in range(count):
            _code = m.create_invite(_owner)
            if not _code:
                _rej += 1
                _last = "مفيش كود"
                continue
            _out, _err = m.join_workspace_with_account(_code, "موظف %d" % i,
                                                       "0100777%04d" % (start + i), "Tech123456")
            if _out:
                _made += 1
            else:
                _rej += 1
                _last = _err or ""
        return _made, _rej, _last

    def _members(ws):
        with m.db() as _c:
            return _c.execute("SELECT COUNT(*) FROM workspace_members WHERE workspace_id=?",
                              (ws,)).fetchone()[0]

    _tok_ws = _new_workspace("01007770001", "ورشة اختبار الحد")
    _ws_id = call("/api/me", token=_tok_ws)[1]["workspace_id"]
    check("مساحة اختبار الحد على التجربة (٣ مستخدمين)",
          call("/api/staff", token=_tok_ws)[1].get("max_users") == 3,
          call("/api/staff", token=_tok_ws)[1].get("max_users"))

    import pro6 as _pro6
    with m.db() as _conn:
        _o, _e = _pro6.set_plan(_conn, _ws_id, "workshop", period="month")
    check("تحويل المساحة لباقة ورشة", not _e, _e)
    check("ورشة: الحد ٣ مستخدمين",
          call("/api/staff", token=_tok_ws)[1].get("max_users") == 3,
          call("/api/staff", token=_tok_ws)[1].get("max_users"))

    # مسار الـAPI الحقيقي: كودين يدخلوا، والتالت يترفض
    _c1 = call("/api/staff/invite", {}, token=_tok_ws)[1].get("code")
    _c2 = call("/api/staff/invite", {}, token=_tok_ws)[1].get("code")
    _c3 = call("/api/staff/invite", {}, token=_tok_ws)[1].get("code")
    _j1 = call("/api/join", {"code": _c1, "name": "موظف أول", "phone": "01007771001",
                             "password": "Tech123456"})[0]
    _j2 = call("/api/join", {"code": _c2, "name": "موظف تاني", "phone": "01007771002",
                             "password": "Tech123456"})[0]
    _j3s, _j3 = call("/api/join", {"code": _c3, "name": "موظف تالت", "phone": "01007771003",
                                   "password": "Tech123456"})
    check("ورشة: أول اتنين دخلوا من الـAPI", _j1 == 200 and _j2 == 200, (_j1, _j2))
    check("ورشة: الرابع مرفوض من الـAPI",
          _j3s == 400 and "3" in (_j3.get("error") or ""), (_j3s, _j3))
    check("ورشة: العدد وقف على ٣", _members(_ws_id) == 3, _members(_ws_id))

    with m.db() as _conn:
        _o, _e = _pro6.set_plan(_conn, _ws_id, "contractor", period="year")
    check("تحويل المساحة لباقة مقاول", not _e, _e)
    check("مقاول: الحد بقى ٢٥",
          call("/api/staff", token=_tok_ws)[1].get("max_users") == 25,
          call("/api/staff", token=_tok_ws)[1].get("max_users"))
    _made2, _rej2, _err2 = _fill_core(_ws_id, 2001, 23)
    _mem2 = _members(_ws_id)
    check("مقاول: العضو الـ٢٠ دخل", _mem2 >= 20, _mem2)
    check("مقاول: الـ٢٦ مرفوض", _mem2 == 25 and _rej2 >= 1, (_mem2, _rej2, _err2))
    check("مقاول: رسالة الرفض بتقول الحد", "25" in _err2, _err2)

    # ---- جولة السيناريوهات الحقيقية: حذف تحصيل، قطعة من المخزون، إقرار الضريبة، ملف المحاسب ----
    call("/api/customers", {"company": "عميل جولة", "name": "سيناريو", "phone": "01009998877"}, token=token)
    _cust = [c for c in call("/api/customers", token=token)[1]["items"] if c["company"] == "عميل جولة"][0]["id"]
    status, _q = call("/api/quotes", {"customer_id": _cust,
                                      "items": [{"description": "خدمة", "quantity": 1, "unit_price": 3000}]},
                      token=token)
    status, _inv = call("/api/invoices", {"quote_id": _q["id"]}, token=token)
    _iid = _inv.get("id")
    check("فاتورة للجولة", status == 200 and _iid, _inv)
    check("تحصيل 2000", call("/api/payments", {"invoice_id": _iid, "amount": 2000}, token=token)[0] == 200)
    _row = [i for i in call("/api/invoices", token=token)[1]["items"] if i["id"] == _iid][0]
    check("المتبقي بعد التحصيل", _row["remaining"] == 1000, _row)
    check("التحصيل ظاهر على الفاتورة", len(_row.get("payments") or []) == 1, _row.get("payments"))
    _pid = ((_row.get("payments") or [{}])[0] or {}).get("id")
    check("حذف التحصيل", call("/api/payments/delete", {"payment_id": _pid}, token=token)[0] == 200)
    _row = [i for i in call("/api/invoices", token=token)[1]["items"] if i["id"] == _iid][0]
    check("الرصيد رجع بعد حذف التحصيل", _row["remaining"] == 3000 and _row["paid"] == 0, _row)
    check("حذف تحصيل مش موجود مرفوض", call("/api/payments/delete", {"payment_id": 999999}, token=token)[0] == 404)

    check("توريد قطعة", call("/api/parts", {"name": "رولمان اختبار", "quantity": 5,
                                            "unit_cost": 100}, token=token)[0] == 200)
    status, _rep = call("/api/reports", {"customer_id": _cust, "equipment": "موتور", "problem": "صوت",
                                         "solution": "تغيير", "technician": "فني",
                                         "date": datetime.now().strftime("%Y-%m-%d"),
                                         "part_name": "رولمان اختبار", "part_qty": 2}, token=token)
    check("زيارة بتصرف قطعة من المخزون", status == 200 and _rep.get("id"), _rep)
    _parts = {x["name"]: x["quantity"] for x in call("/api/parts", token=token)[1]["items"]}
    check("المخزون نقص بعد الزيارة", _parts.get("رولمان اختبار") == 3, _parts)
    status, _over = call("/api/reports", {"customer_id": _cust, "equipment": "موتور", "problem": "صوت",
                                          "solution": "تغيير", "part_name": "رولمان اختبار",
                                          "part_qty": 99}, token=token)
    check("زيارة بكمية أكبر من المخزون مرفوضة", status == 400, _over)
    _parts2 = {x["name"]: x["quantity"] for x in call("/api/parts", token=token)[1]["items"]}
    check("المخزون ما اتلمسش وقت الرفض", _parts2.get("رولمان اختبار") == 3, _parts2)

    _month = datetime.now().strftime("%Y-%m")
    _y, _mth = _month[:4], int(_month[5:])
    status, _vatpdf = call("/api/vat-return/pdf?year=%s&month=%d" % (_y, _mth), token=token, raw=True)
    check("تحميل إقرار الضريبة PDF", status == 200 and _vatpdf[:4] == b"%PDF", status)
    status, _eta = call("/api/eta-export?year=%s&month=%d" % (_y, _mth), token=token)
    check("ملف المحاسب JSON", status == 200 and bool(_eta.get("documents")),
          _eta if status != 200 else len(_eta.get("documents") or []))
    # ---- كاش صور الزيارة: private + ساعة + ETag و304 ----
    import urllib.parse as _uparse
    _rep = call("/api/reports", {"customer_id": _cust, "equipment": "مضخة", "problem": "تسريب",
                                 "solution": "تم الضبط", "technician": "فني",
                                 "date": datetime.now().strftime("%Y-%m-%d")}, token=token)[1]
    _png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    _st, _up = call("/api/reports/%d/photos" % _rep["id"],
                    {"name": "t.png", "mime": "image/png",
                     "data": "data:image/png;base64," + _png}, token=token)
    check("رفع صورة زيارة للتست", _st == 200 and bool(_up.get("items")), _up)
    _fname = ((_up.get("items") or [{}])[0] or {}).get("file") or ""
    _cc = _et = ""
    _st = 0
    try:
        _rq = urllib.request.Request(BASE + "/api/photos/" + _uparse.quote(_fname))
        _rq.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(_rq, timeout=10) as _r:
            _cc = _r.headers.get("Cache-Control") or ""
            _et = _r.headers.get("ETag") or ""
            _st = _r.status
    except urllib.error.HTTPError as _he:
        _st = _he.code
    check("صور الزيارة: كاش private لمدة ساعة", _cc == "private, max-age=3600", _cc)
    check("صور الزيارة: ETag موجود", _st == 200 and bool(_et), (_st, _et))
    _st2 = 0
    try:
        _rq2 = urllib.request.Request(BASE + "/api/photos/" + _uparse.quote(_fname))
        _rq2.add_header("Authorization", "Bearer " + token)
        _rq2.add_header("If-None-Match", _et)
        with urllib.request.urlopen(_rq2, timeout=10) as _r2:
            _st2 = _r2.status
    except urllib.error.HTTPError as _he2:
        _st2 = _he2.code
    check("صور الزيارة: 304 لو مفيش تغيير", _st2 == 304, _st2)

    # ---- Vary: Authorization على صور الزيارة + راوت أصول صفحة الهبوط ----
    _vary = ""
    try:
        _rq3 = urllib.request.Request(BASE + "/api/photos/" + _uparse.quote(_fname))
        _rq3.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(_rq3, timeout=10) as _r3:
            _vary = _r3.headers.get("Vary") or ""
    except urllib.error.HTTPError as _he3:
        _vary = "HTTP %s" % _he3.code
    check("صور الزيارة: Vary: Authorization", "Authorization" in _vary, _vary)
    _no_tok = 0
    try:
        with urllib.request.urlopen(BASE + "/api/photos/" + _uparse.quote(_fname), timeout=10) as _r4:
            _no_tok = _r4.status
    except urllib.error.HTTPError as _he4:
        _no_tok = _he4.code
    check("صورة بتوكن تاني/من غير توكن = 401", _no_tok == 401, _no_tok)

    import http.client as _http
    _host = BASE.split("//")[1].split(":")[0]
    _port = int(BASE.rsplit(":", 1)[1])
    def _raw_get(raw_path):
        _c = _http.HTTPConnection(_host, _port, timeout=10)
        _c.request("GET", raw_path)
        _resp = _c.getresponse()
        _code = _resp.status
        _resp.read()
        _c.close()
        return _code
    for _bad in ("/assets/../../etc/passwd", "/assets/../api_server.py",
                 "/assets/brand/../../pro.py", "/assets/%2e%2e/%2e%2e/etc/passwd",
                 "/assets/not-in-list.png", "/assets/"):
        check("أصول: %s = 404" % _bad, _raw_get(_bad) == 404, _raw_get(_bad))
    _assets = __import__("api_server").Handler.ASSET_FILES
    _missing = [k for k, v in _assets.items() if not (HERE / v[0]).is_file()]
    for _key, (_rel, _ctype) in _assets.items():
        if _key in _missing:
            continue
        _code, _got = 0, ""
        try:
            _rq6 = urllib.request.Request(BASE + _key)
            with urllib.request.urlopen(_rq6, timeout=10) as _r6:
                _code = _r6.status
                _got = (_r6.headers.get("Content-Type") or "").split(";")[0].strip()
                _cache = _r6.headers.get("Cache-Control") or ""
        except urllib.error.HTTPError as _he6:
            _code, _got, _cache = _he6.code, "", ""
        check("أصل %s = 200 %s" % (_key, _ctype), _code == 200 and _got == _ctype, (_code, _got))
    check("أصول صفحة الهبوط: %d/%d موجودة" % (len(_assets) - len(_missing), len(_assets)),
          not _missing, _missing)
    _cc_offer = ""
    try:
        _rq5 = urllib.request.Request(BASE + "/offer")
        with urllib.request.urlopen(_rq5, timeout=10) as _r5:
            _cc_offer = _r5.headers.get("Cache-Control") or ""
    except urllib.error.HTTPError:
        pass
    check("/offer بـno-cache", "no-cache" in _cc_offer, _cc_offer)
    _offer_body = b""
    try:
        with urllib.request.urlopen(BASE + "/offer", timeout=10) as _r7:
            _offer_body = _r7.read()
    except urllib.error.HTTPError:
        pass
    check(".125 /offer بيطلع الزرار المخفي وبديله على التسجيل",
          b"data-demo-only" in _offer_body and b"data-signup-fallback" in _offer_body)

    # ---- نسبة الضريبة: الشركة اللي على ٥٪ لازم الإقرار والفاتورة يطلعوا ٥٪ ----
    status, _co = call("/api/company", {"name": "شركة ٥٪", "vat_rate": 5, "tax_id": "111",
                                        "address": "القاهرة", "phone": "01000000000"}, token=token)
    check("حفظ نسبة ضريبة ٥٪", status == 200 and _co.get("vat_rate") == 5, _co)
    call("/api/customers", {"company": "عميل ٥٪", "name": "تست", "phone": "01008887776"}, token=token)
    _c5 = [x for x in call("/api/customers", token=token)[1]["items"] if x["company"] == "عميل ٥٪"][0]["id"]
    status, _q5 = call("/api/quotes", {"customer_id": _c5,
                                       "items": [{"description": "خدمة", "quantity": 1, "unit_price": 1050}]},
                       token=token)
    status, _i5 = call("/api/invoices", {"quote_id": _q5["id"]}, token=token)
    check("فاتورة شركة ٥٪", status == 200 and _i5.get("id"), _i5)
    status, _vr5 = call("/api/vat-return?year=%s&month=%d" % (_y, _mth), token=token)
    check("الإقرار بياخد نسبة الشركة (٥٪)", _vr5.get("rate") == 5, _vr5.get("rate"))
    _gross5 = _vr5.get("sales_gross") or 0
    _want5 = round(_gross5 - round(_gross5 * 100.0 / 105.0, 2), 2)
    check("ضريبة الإقرار اتحسبت على ٥٪", abs((_vr5.get("sales_vat") or 0) - _want5) < 0.02,
          (_vr5.get("sales_vat"), _want5))
    status, _yr5 = call("/api/vat-report", token=token)
    check("التقرير السنوي بنفس النسبة", status == 200 and _yr5.get("rate") == 5, _yr5.get("rate"))
    status, _eta5 = call("/api/eta-export?year=%s&month=%d" % (_y, _mth), token=token)
    _doc5 = [d for d in (_eta5.get("documents") or []) if d.get("documentNumber") == str(_i5.get("id"))]
    check("ملف المحاسب: ضريبة الفاتورة ٥٠ جنيه",
          bool(_doc5) and abs((_doc5[0].get("totalTax") or 0) - 50.0) < 0.02,
          _doc5[0].get("totalTax") if _doc5 else _eta5)
    status, _pdf5 = call("/api/vat-return/pdf?year=%s&month=%d" % (_y, _mth), token=token, raw=True)
    check("إقرار الـPDF بيطلع بنسبة ٥٪", status == 200 and _pdf5[:4] == b"%PDF", status)
    call("/api/company", {"name": "شركة أ", "vat_rate": 14}, token=token)

    try:
        import api_server as _api_mod
        check("خيط الفواتير المتكررة معاه time (مايموتش)", hasattr(_api_mod, "time"))
    except Exception as _exc:
        check("خيط الفواتير المتكررة معاه time (مايموتش)", False, _exc)
    # ---- تستات هجوم .120 على السيرفر الشغال ----
    section("تستات هجوم .120 (صلاحيات وأعداد وحدود)")
    check("الديمو مقفول افتراضيًا", call("/api/demo", {})[0] == 403)
    st, h_owner = call("/api/health", token=other_owner_token)
    check("أعداد الشركات مقفولة على صاحب شركة",
          isinstance(h_owner, dict) and "counts" not in h_owner and "db_size" not in h_owner, h_owner)
    st, h_anon = call("/api/health")
    check("فحص الصحة للزائر: ok و time بس",
          isinstance(h_anon, dict) and h_anon.get("ok") is True and "counts" not in h_anon, h_anon)
    check(".124 /api/health بيقول الديمو مقفول", isinstance(h_anon, dict) and h_anon.get("demo") is False,
          h_anon)
    st, h_adm = call("/api/health", token=token)
    check("أعداد الشركات بتظهر لمسؤول المنصة", isinstance(h_adm, dict) and "counts" in h_adm, h_adm)
    _bad = [call("/api/register", {"company": "x", "name": "y", "phone": "0111000%04d" % _i,
                                   "password": "1"})[0] for _i in range(6)]
    check("محاولات التسجيل بتتقفل بعد ٥", 429 in _bad, _bad)
    with m.db() as _c:
        _c.execute("DELETE FROM login_throttle WHERE key LIKE 'register|%'")
        _c.commit()
    _badc = [call("/api/claim", {"code": "ZZZZZ%d" % _i, "phone": "0111000%04d" % _i,
                                 "password": "abcd1234"})[0] for _i in range(6)]
    check("محاولات كود الربط بتتقفل بعد ٥", 429 in _badc, _badc)
    with m.db() as _c:
        _c.execute("DELETE FROM login_throttle WHERE key LIKE 'claim|%'")
        _c.commit()

    section(".121: التسجيل وتجربة الباقة وبيانات الفاتورة والنسخ الاحتياطي")
    _signup = {"company": "شركة تجربة الباقة", "name": "فني الاختبار", "phone": "01000089121",
               "password": "test-pass-121", "plan": "company", "company_phone": "01000099121"}
    _st, _reg = call("/api/register", _signup)
    check("تسجيل مباشر يرجع جلسة", _st == 200 and _reg.get("token"), _st)
    _newtok, _newws = _reg["token"], _reg["workspace_id"]
    _me = call("/api/me", token=_newtok)[1]
    check("اختيار الباقة محفوظ على الحساب", _me["plan"] == "company" and _me["trial_active"], _me)
    with m.db() as _conn:
        _sub = _conn.execute("SELECT plan_code, starts_at, expires_at, source FROM subscriptions WHERE workspace_id=?",
                             (_newws,)).fetchone()
    check("التجربة ١٤ يوم مش اشتراك مدفوع", _sub[0] == "company" and _sub[3] == "signup_trial"
          and (m.datetime.fromisoformat(_sub[2]) - m.datetime.fromisoformat(_sub[1])).days == 14
          and _sub[2] == _me["trial_ends"], _sub)
    check("أول دخول يشوف الاسم والبيانات الناقصة", _me["name"] == _signup["name"]
          and _me["company_profile_incomplete"], _me)
    check("تليفون الشركة اختياري ومستقل عن موبايل التسجيل",
          call("/api/company", token=_newtok)[1]["phone"] == _signup["company_phone"])
    _st, _newcust = call("/api/customers", {"company": "عميل التجربة"}, token=_newtok)
    check("حساب جديد يقدر يضيف عميل", _st == 200, _newcust)
    _st, _newq = call("/api/quotes", {"customer_id": _newcust["id"],
                                      "items": [{"description": "صيانة", "quantity": 1, "unit_price": 114}]},
                     token=_newtok)
    check("بيانات الشركة مش شرط لإنشاء عرض", _st == 200, _newq)
    _st, _blocked = call("/api/invoices", {"quote_id": _newq["id"]}, token=_newtok)
    check("الفاتورة الناقصة تترفض قبل الحفظ", _st == 409 and _blocked.get("code") == "invoice_company_required"
          and not call("/api/invoices", token=_newtok)[1]["items"], _blocked)
    _details = {"tax_id": "555-777-999", "address": "شارع المحطة، الإسكندرية", "company_phone": ""}
    check("الرقم الضريبي أو العنوان الفاضي مرفوض", call("/api/company/invoice-details", dict(_details, tax_id="  "),
          token=_newtok)[0] == 400 and call("/api/company/invoice-details", dict(_details, address="  "),
          token=_newtok)[0] == 400)
    check("استكمال بيانات الفاتورة يحفظ من نفس مكان العميل",
          call("/api/company/invoice-details", _details, token=_newtok)[0] == 200)
    _profile = call("/api/company", token=_newtok)[1]
    check("استكمال البيانات ما يغيرش الضريبة ولا الاسم ولا تليفون موجود", _profile["vat_rate"] == 14
          and _profile["name"] == _signup["company"] and _profile["phone"] == _signup["company_phone"], _profile)
    _st, _newinv = call("/api/invoices", {"quote_id": _newq["id"]}, token=_newtok)
    check("إصدار الفاتورة بعد استكمال البيانات", _st == 200 and _newinv.get("id"), _newinv)
    _st, _newpdf = call("/api/invoices/%d/pdf" % _newinv["id"], token=_newtok, raw=True)
    check("الـPDF شغال بعد الاستكمال", _st == 200 and _newpdf.startswith(b"%PDF"))
    _st, _prebk = call("/api/backup/workspace/status", token=_newtok)
    check("مفيش وقت نسخة قبل أول تنزيل", _st == 200 and _prebk["last_backup"] == "", _prebk)
    _st, _bk = call("/api/backup/workspace", token=_newtok)
    _st2, _bkstatus = call("/api/backup/workspace/status", token=_newtok)
    check("النسخة والتاريخ خاصين بمساحة العمل", _st == 200 and _bk["workspace_id"] == _newws
          and _st2 == 200 and _bkstatus["last_backup"] == _bk["exported_at"]
          and call("/api/backup/workspace/status")[0] == 401, _bkstatus)
    with m.db() as _conn:
        _conn.execute("UPDATE subscriptions SET expires_at=? WHERE workspace_id=?", (m.datetime.now().date().isoformat(), _newws))
    _me = call("/api/me", token=_newtok)[1]
    check("مدة التجربة بتقف فعلا عند تاريخ الانتهاء", not _me["trial_active"]
          and not m.can_create_quote(_newws), _me)
    check("التسجيل يرفض باقة مش ضمن الكروت",
          call("/api/register", dict(_signup, phone="01000089122", plan="anything"))[0] == 400)
    section(".122: أول عميل، بيانات الفاتورة، والتوقيع")
    _h122 = (HERE / "index.html").read_text(encoding="utf-8")
    check("شاشة أول عميل بتبعت company كاسم العميل",
          'JSON.stringify({company: name, phone})' in _h122)
    _styles122 = m.getSampleStyleSheet()
    _hdr122 = m._doc_header(_styles122, "INV-2026-0001", "فاتورة ضريبية", "2026-12-13",
                            (1, "مؤسسة الشروق للتكييف", "", "", ""),
                            {"net": 100, "vat": 14, "gross": 114, "rate": 14}, qr=False)
    _lines122 = [f.text for f in _hdr122 if hasattr(f, "text")]
    check("اسم العميل بيتطبع تحت «العميل:»",
          any(t.startswith("العميل:") and "مؤسسة الشروق" in t for t in _lines122), _lines122)
    check("سطر العنوان والمسؤول بيتشالوا لما فاضيين",
          not any(("العنوان" in t) or ("المسؤول" in t) for t in _lines122), _lines122)
    check("مفيش «غير مسجل» في ترويسة مستند بعميل",
          not any("غير مسجل" in t for t in _lines122), _lines122)

    with m.db() as _conn:
        _conn.execute("UPDATE workspaces SET tax_id='', address='', company_phone='' WHERE id=?",
                      (_newws,))
        _conn.commit()
    check("من غير رقم ضريبي وعنوان: البيانات ناقصة",
          call("/api/me", token=_newtok)[1]["company_profile_incomplete"] is True)
    check("استكمال الرقم الضريبي والعنوان من غير تليفون",
          call("/api/company/invoice-details",
               {"tax_id": "123-456-789", "address": "شارع المحطة، الإسكندرية", "company_phone": ""},
               token=_newtok)[0] == 200)
    _me122 = call("/api/me", token=_newtok)[1]
    check("البانر بيختفي والتليفون لسه فاضي", _me122["company_profile_incomplete"] is False, _me122)
    _prof122 = call("/api/company", token=_newtok)[1]
    _hdr122b = m._doc_header(_styles122, "INV-2026-0002", "فاتورة ضريبية", "2026-12-13",
                             (1, "مؤسسة الشروق للتكييف", "", "01000000000", ""),
                             {"net": 100, "vat": 14, "gross": 114, "rate": 14}, qr=False,
                             profile=dict(_prof122, phone=""))
    _lines122b = [f.text for f in _hdr122b if hasattr(f, "text")]
    check("تليفون الشركة الفاضي مش بيطبع في الـPDF",
          not any(t.startswith("ت:") for t in _lines122b), _lines122b)

    from PIL import Image as _PILImage, ImageDraw as _PILDraw
    _sigpng = Path(TMP) / "sig_122.png"
    _im = _PILImage.new("RGB", (362, 572), "white")
    _PILDraw.Draw(_im).line([(60, 300), (110, 250), (160, 330), (210, 260), (300, 300)],
                            fill=(17, 24, 39), width=3)
    _im.save(_sigpng)
    _sigflow = m.signature_flowable(str(_sigpng))
    check("التوقيع بارتفاع ٩٠ نقطة أو أقل", _sigflow.drawHeight <= 90.5, _sigflow.drawHeight)
    check("التوقيع مقصوص على الرسم الفعلي (مش اللوحة كلها)",
          (_sigflow.drawWidth / _sigflow.drawHeight) > 1.5,
          (_sigflow.drawWidth, _sigflow.drawHeight))
    _cust122 = (1, "مؤسسة الشروق للتكييف", "", "01000000000", "")
    _rep122 = ("12", "مكيف", "مش ببرد", "تنظيف", "فريون", "أحمد", "2026-12-13")
    _pages122 = lambda _b: len(__import__("re").findall(rb"/Type\s*/Page[^s]", _b))
    _p_no = _pages122(m.create_maintenance_pdf(_cust122, _rep122).getvalue())
    _p_sig = _pages122(m.create_maintenance_pdf(_cust122, _rep122,
                                                signature_path=str(_sigpng)).getvalue())
    check("التوقيع مش بينط لصفحة لوحده", _p_no == _p_sig == 1, (_p_no, _p_sig))

    check("زرار إنشاء الحساب قبل الخانات الاختيارية",
          _h122.index('id="doLogin"') < _h122.index('id="regExtra"')
          and 'id="regTax"' in _h122[_h122.index('id="regExtra"'):])
    check("بيانات الشركة في قسم مطوي", '<details id="regExtra"' in _h122)
    _adv122 = _h122.split('<details class="advtools">', 1)[-1]
    check("«متقدم» مطوي وفيه الجلسات والماليات والإقرار وبحث AI",
          all(k in _adv122 for k in ('data-tab2="sessions"', 'data-tab2="money"',
                                     'data-tab2="vatreturn"', 'data-tab2="activity"', 'goAi')))
    check("شاشة الزيارات بمصطلح واحد",
          "مفيش زيارات متأخرة" not in _h122 and "مفيش زيارات مستحقة. تمام." in _h122
          and '<div class="title">زيارات مستحقة</div>' in _h122)
    check("شاشة الدخول بلغة صاحب الورشة",
          "مساحة عمل قديمة" not in _h122 and "معايا كود من صاحب الورشة" in _h122)
    check("ترويسة عرض السعر زي الفاتورة (MAINTPRO في سطر لوحده)",
          'make_pdf("Quotation" if english else "عرض سعر"' in
          (HERE / "MaintPro_Arabic.py").read_text(encoding="utf-8"))
    check("خروج", call("/api/logout", {}, token=token)[0] == 200)
    check("بعد الخروج الجلسة مرفوضة", call("/api/me", token=token)[0] == 401)
finally:
    server.terminate()
    try:
        server.wait(timeout=5)
    except Exception:
        pass


# ---------------- تحويل أرقام الواتساب ----------------
try:
    import api_server as _api
    for _raw, _want in [("01001112233", "201001112233"),
                        ("1001112233", "201001112233"),
                        ("+20 100 111 2233", "201001112233"),
                        ("00201001112233", "201001112233"),
                        ("12345", "")]:
        check("رقم واتساب: %s" % _raw, _api.Handler._wa_phone(_raw) == _want,
              _api.Handler._wa_phone(_raw))
except Exception as _exc:
    check("تحويل أرقام الواتساب", False, _exc)

# ---------------- النسخ الاحتياطي والاسترجاع ----------------
import pro as pro_features
_tmp_bk = Path(tempfile.mkdtemp(prefix="mpbk-"))
_old_env = os.environ.get("MAINTPRO_BACKUP_DIR")
os.environ["MAINTPRO_BACKUP_DIR"] = str(_tmp_bk)
try:
    _src = Path(tempfile.mkdtemp(prefix="mpdb-")) / "live.db"
    _c = __import__("sqlite3").connect(str(_src))
    _c.execute("CREATE TABLE t(x INTEGER)")
    for _extra in ("a", "b", "c", "d"):
        _c.execute("CREATE TABLE %s(x INTEGER)" % _extra)
    _c.execute("INSERT INTO t VALUES(1)")
    _c.commit(); _c.close()

    _p1, _e1 = pro_features.make_backup(_src, keep=10)
    _p2, _e2 = pro_features.make_backup(_src, keep=10)
    check("النسخة الاحتياطية بتتكتب في المجلد المحدد", bool(_p1) and _p1.parent == _tmp_bk, (_p1, _e1))
    check("نسختين في نفس الثانية مابيدوسوش على بعض", bool(_p2) and _p1.name != _p2.name, (_p1, _p2))

    _c = __import__("sqlite3").connect(str(_src))
    _c.execute("INSERT INTO t VALUES(2)")
    _c.commit(); _c.close()
    _live = __import__("sqlite3").connect(str(_src))
    check("البيانات اتغيرت قبل الاسترجاع", _live.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2)
    _live.close()

    _safety, _err, _info = pro_features.restore_backup(_src, _p1.name)
    _back = __import__("sqlite3").connect(str(_src))
    _rows = _back.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    _back.close()
    check("الاسترجاع بيرجّع البيانات فعلاً (مش بس بيقول تمام)",
          _err is None and _rows == 1, (_err, _rows))
    check("الاسترجاع بيعمل نسخة أمان قبل ما يلمس حاجة", bool(_safety) and _safety.is_file())
finally:
    if _old_env is None:
        os.environ.pop("MAINTPRO_BACKUP_DIR", None)
    else:
        os.environ["MAINTPRO_BACKUP_DIR"] = _old_env

# ---------------- موزّع شيت «كل الأدوات» ----------------
section("موزّع شيت «كل الأدوات»")
try:
    import re as _re
    _html = (HERE / "index.html").read_text(encoding="utf-8")
    _sheet = _html.split('id="moreSheet"', 1)[1].split("</div></div>", 1)[0]
    _tabs = _re.findall(r'data-tab2="([a-z]+)"', _sheet)
    check("شيت الأدوات فيه أزرار", len(_tabs) >= 9, _tabs)
    _map_block = _html.split("var MORE_TABS = {", 1)[1].split("};", 1)[0] if "var MORE_TABS = {" in _html else ""
    check("خريطة الموزّع موجودة", bool(_map_block))
    for _tab in _tabs:
        check("الزرار «%s» له دالة في الخريطة" % _tab, ("%s:" % _tab) in _map_block)
    check("مفيش else openActivity تاني",
          "else window.openActivity()" not in _html)
    for _fn in ("openMoney", "openCalendar", "openSearch", "openAdmin",
                "openRecurring", "openVatReturn", "openSessions", "openActivity", "openSettings"):
        check("الدالة %s موجودة" % _fn,
              ("window.%s = " % _fn) in _html or ("function %s(" % _fn) in _html)
    for _fn in ("loadMoney", "loadCalendar", "runSearch", "loadAdmin"):
        check("الدالة %s موجودة" % _fn, ("function %s(" % _fn) in _html)
    for _id in ("treasuryCard", "agingBox", "balancesBox", "calGrid", "searchInput",
                "searchOut", "adminStats", "adminList", "healthBox", "codeList"):
        check("عنصر الشاشة %s موجود" % _id, ('id="%s"' % _id) in _html)
except Exception as _exc:
    check("فحص موزّع شيت الأدوات", False, _exc)

# ---------------- النوافذ والتنزيلات (من جولة الكليك) ----------------
section("النوافذ والتنزيلات")
try:
    import re as _re2
    _h = (HERE / "index.html").read_text(encoding="utf-8")
    _modal = _re2.search(r'id="mpModal"[^>]*z-index:(\d+)', _h)
    _tabs = _re2.search(r'#tabs\{[^}]*z-index:(\d+)', _h)
    check("نافذة التأكيد فوق شريط التابات",
          bool(_modal) and bool(_tabs) and int(_modal.group(1)) > int(_tabs.group(1)),
          (_modal and _modal.group(1), _tabs and _tabs.group(1)))
    _sign = _re2.search(r'id="signPad"[^>]*z-index:(\d+)', _h)
    check("لوحة التوقيع فوق شريط التابات",
          bool(_sign) and bool(_tabs) and int(_sign.group(1)) > int(_tabs.group(1)))
    _bare = [m for m in _re2.findall(r'<a[^>]+href="(/api/[^"]+)"[^>]*>', _h)]
    _wired = ("payCsvLink" in _h) and ("allDataLink" in _h) and ("etaLink" in _h)
    check("روابط /api المحمية بتمر بالتوكن", _wired and len(_bare) >= 2, _bare)
    check("مفيش زرار في الشيت من غير دالة",
          "else window.openActivity()" not in _h)
except Exception as _exc2:
    check("فحص النوافذ والتنزيلات", False, _exc2)

# ---------------- صور الزيارة في الواجهة ----------------
section("صور الزيارة في الواجهة")
try:
    _h = (HERE / "index.html").read_text(encoding="utf-8")
    check("مفيش <img> على راوت محمي", 'src="/api' not in _h)
    check("الصور بتتعرض بـblob URL", "createObjectURL" in _h and "photoBlobUrl" in _h)
    check("الـblob بيتفك لما الشاشة تتقفل", "revokePhotoUrls" in _h and "revokeAllPhotoUrls" in _h)
    check("مفيش توكن في الرابط", "?token=" not in _h)
except Exception as _exc3:
    check("فحص صور الزيارة", False, _exc3)

# ---------------- .123 EN and PWA icon assertions ----------------
section(".123 English and PWA icons")
_page = (HERE / "index.html").read_text(encoding="utf-8")
for _text in ("\"الباقة للتجربة\": \"Trial plan\"", "\"اسم الشركة\": \"Company name\"",
              "\"اسمك\": \"Your name\"", "\"تجربة ١٤ يوم من غير بطاقة.\": \"14-day trial, no card required.\"",
              "\"تقدر تكمّلها بعدين: بيانات الشركة للفاتورة الضريبية\": \"You can fill these in later: company details for the tax invoice\"",
              "\"كل الأدوات\": \"All tools\"", "\"متقدم\": \"Advanced\"",
              "\"سجل تقرير الزيارة\": \"Log a visit report\"", "\"زيارات مستحقة\": \"Visits due\""):
    check(".123 ترجمة EN: " + _text[:30], _text in _page)
check(".123 المصطلح القانوني ض.ق.م محفوظ", '"إقرار ض.ق.م": "إقرار ض.ق.م"' in _page)
check(".131 identity build", 'BUILD = "2026-12-12.131"' in (HERE / "MaintPro_Arabic.py").read_text(encoding="utf-8"))
check(".124 أيقونة maskable ملف حقيقي مش base64",
      "MASKABLE_ICON_PNG_B64" not in (HERE / "api_server.py").read_text(encoding="utf-8")
      and (HERE / "icon-maskable-512.png").is_file())

# ---------------- .125 صفحة البيع + CHANGELOG + START-HERE ----------------
section(".125 offer CTA, CHANGELOG, START-HERE")
try:
    _offer = (HERE / "offer.html").read_text(encoding="utf-8")
    check(".125 زرار الديمو في /offer مخفي افتراضيًا",
          'href="/#demo" data-demo-only style="display:none"' in _offer)
    check(".125 زرار الديمو بيظهر على demo: true بس",
          "h.demo === true" in _offer and "/api/health" in _offer)
    check(".125 بديل زرار الديمو رايح على التسجيل (فوق وتحت)",
          _offer.count('href="/#signup" data-signup-fallback') == 2,
          _offer.count('href="/#signup" data-signup-fallback'))
    check(".125 كل رابط /#demo في الصفحة وراه بوابة ديمو",
          _offer.count('href="/#demo"') == 2
          and _offer.count('href="/#demo" data-demo-only') == 2)
    check(".125 نصوص الديمو بتختفي مع الزرار (مفيش وعد فاضي)",
          _offer.count("data-demo-only") >= 4 and "البيانات الجاهزة مش محتاجة تسجيل" in _offer)
except Exception as _exc4:
    check(".125 فحص صفحة البيع", False, _exc4)

try:
    import pro6 as _pro6
    _versions = [v for v, _n in _pro6.CHANGELOG]
    check(".125 CHANGELOG فيه .123 و.124 و.125",
          all(v in _versions for v in ("2026-12-12.123", "2026-12-12.124", "2026-12-12.125")),
          _versions[:4])
    check(".128 أحدث سطر في CHANGELOG = البيلد الحالي", _versions[0] == m.BUILD, (_versions[0], m.BUILD))
    check(".125 سطور .123/.124/.125 عربي ومكتوبة",
          all(len(n.strip()) > 40 and any("\u0600" <= ch <= "\u06ff" for ch in n)
              for _v, n in _pro6.CHANGELOG if _v in ("2026-12-12.123", "2026-12-12.124", "2026-12-12.125")))
except Exception as _exc5:
    check(".125 فحص CHANGELOG", False, _exc5)

try:
    import re as _re
    _sh = (HERE / "START-HERE.md").read_text(encoding="utf-8")
    _row = _re.search(r"\| `MAINTPRO_DEMO` \| `(\d)` \|", _sh)
    check(".125 START-HERE: افتراضي MAINTPRO_DEMO زي الكود (0)",
          bool(_row) and _row.group(1) == "0"
          and 'os.getenv("MAINTPRO_DEMO", "0")' in (HERE / "api_server.py").read_text(encoding="utf-8"),
          _row.group(1) if _row else "no row")
    check(".128 START-HERE بيقول إصدار البيلد", m.BUILD in _sh)
except Exception as _exc6:
    check(".125 فحص START-HERE", False, _exc6)

# ---------------- .126 صلاحية المنصة واستعادة الحساب ----------------
section(".126 local admin, login recovery, and JSON account isolation")
from contextlib import contextmanager
import socket


@contextmanager
def _start_126(path):
    global BASE
    old_base = BASE
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    BASE = "http://127.0.0.1:%d" % port
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([sys.executable, str(HERE / "api_server.py")],
                                env=dict(path, MAINTPRO_APP_PORT=str(port)), stdout=log, stderr=log)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    break
                try:
                    if call("/api/health")[0] == 200:
                        yield
                        return
                except (OSError, urllib.error.URLError):
                    time.sleep(.05)
            log.seek(0)
            raise RuntimeError(log.read().decode(errors="replace")[-2000:])
        finally:
            BASE = old_base
            proc.terminate()
            proc.wait(timeout=5)


def _setup_126(env126, args):
    return subprocess.run([sys.executable, str(HERE / "api_server.py"), "--provision-platform-admin"],
                          input=args["password"] + "\n", capture_output=True, text=True, timeout=15,
                          env=dict(env126, MAINTPRO_ADMIN_COMPANY=args["company"],
                                   MAINTPRO_ADMIN_NAME=args["name"], MAINTPRO_ADMIN_PHONE=args["phone"]))


# ---------------- .128 safety regression through real API + browser ----------------
def _test_rendering_128(browser_page, api_call, admin_token, db_path):
    marker = "Marker <mp-probe>literal</mp-probe> & \"Q\" 'A'"
    note = "Payment " + marker

    def seed(path, data, token=admin_token):
        status, body = api_call(path, data, token=token)
        if status != 200:
            raise AssertionError((path, status, body))
        return body

    def literal(label, selector, expected=marker):
        target = browser_page.locator(selector)
        from playwright.sync_api import expect
        expect(target).to_contain_text(expected, use_inner_text=False)
        expect(target).to_be_visible()
        check(".128 " + label, target.locator("mp-probe").count() == 0
              and expected in (target.text_content() or ""))

    def open_screen(section, method):
        browser_page.evaluate(f"show({json.dumps(section)}); void ({method});")

    cust = seed("/api/customers", {"company": marker, "name": "Contact " + marker,
                                  "phone": "01555260123"})["id"]
    archived = seed("/api/customers", {"company": "Archive " + marker})["id"]
    unused = seed("/api/customers", {"company": "Unused " + marker})["id"]
    seed(f"/api/customers/{archived}/archive", {"archived": True})
    seed("/api/company/invoice-details", {"tax_id": "123456789", "address": "Fixture Address", "company_phone": ""})
    item = {"description": marker, "quantity": 1, "unit_price": 100}
    quote = seed("/api/quotes", {"customer_id": cust, "items": [item]})["id"]
    inv = seed("/api/invoices", {"quote_id": quote})["id"]
    token = seed("/api/share", {"kind": "invoice", "id": inv})["token"]
    seed("/api/public/claim", {"token": token, "name": "Test Client", "amount": 20, "note": note}, None)
    report = seed("/api/reports", {"customer_id": cust, "equipment": "Report " + marker,
                                   "problem": "Problem " + marker, "solution": "Solution " + marker,
                                   "parts": "Part " + marker, "technician": "Tech " + marker})["id"]
    seed(f"/api/reports/{report}/checks", {"items": [{"label": "Check " + marker, "note": note, "ok": True}]})
    day = (datetime.now() - timedelta(days=4)).date().isoformat()
    seed("/api/contracts", {"customer_id": cust, "equipment": "Contract " + marker,
                            "site": "Site " + marker, "next_due": day})
    seed("/api/expenses", {"description": "Expense " + marker, "category": "Category " + marker, "amount": 5})
    seed("/api/parts", {"name": "Stock " + marker, "quantity": 2, "min_quantity": 3})
    seed("/api/services", {"name": "Service " + marker, "unit": "Unit " + marker, "price": 10})
    seed("/api/recurring", {"customer_id": cust, "title": "Recurring " + marker, "frequency_days": 30,
                             "items": [item], "next_date": (datetime.now() + timedelta(days=5)).date().isoformat()})
    invite = seed("/api/staff/invite", {})["code"]
    team = seed("/api/join", {"code": invite, "name": "Team " + marker, "phone": "01555260124",
                               "password": "TeamFixture128!"}, None)["token"]
    seed("/api/me/name", {"name": "Team " + marker}, team)
    # Cash-box creation is not exposed by this API. Use a persisted fixture for that display field.
    import sqlite3
    ws = api_call("/api/me", token=admin_token)[1]["workspace_id"]
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO treasury(tenant_id,name,created_at) VALUES(?,?,?)", (ws, "Cash " + marker, day))
    open_screen("today", "loadToday()")
    literal("public payment note, daily plan", "#todayBody", note)
    if os.getenv("MAINTPRO_TEST_RENDER_SHOT"):
        browser_page.evaluate("document.fonts.ready")
        browser_page.locator("#todayBody .row").filter(has_text=note).screenshot(
            path=os.environ["MAINTPRO_TEST_RENDER_SHOT"], animations="disabled")
    literal("daily plan contract equipment", "#todayBody", "Contract " + marker)
    literal("daily plan low stock", "#todayBody", "Stock " + marker)
    open_screen("invoices", "loadInvoices()")
    literal("invoice customer", "#invoiceList")
    open_screen("arrears", "loadArrears()")
    literal("arrears customer", "#arrearsList")
    open_screen("reports", f"loadReports({cust})")
    for field in ("Report", "Problem", "Solution", "Part", "Tech"):
        literal("visit report " + field, "#reportList", field + " " + marker)
    from playwright.sync_api import expect
    expect(browser_page.locator("#rStockPart option").last).to_have_attribute("value", "Stock " + marker)
    check(".128 stock selector preserves literal attribute and text", browser_page.locator("#rStockPart mp-probe").count() == 0
          and "Stock " + marker in browser_page.locator("#rStockPart option").last.text_content())
    open_screen("contracts", "[loadContracts(), fillContractCustomers()]")
    literal("contract equipment", "#contractList", "Contract " + marker)
    literal("contract site", "#contractList", "Site " + marker)
    select_c = browser_page.locator(f'#cCustomer option[value="{cust}"]')
    expect(select_c).to_contain_text(marker)
    check(".128 contract customer selector literal", select_c.locator("mp-probe").count() == 0)
    open_screen("customers", "loadCustomers()")
    literal("customer list", "#customerList")
    browser_page.locator("#showArchived").click()
    literal("archived customers", "#archivedBox", "Archive " + marker)
    open_screen("newquote", f"openNewQuote({cust})")
    select_q = browser_page.locator(f'#qCustSel option[value="{cust}"]')
    expect(select_q).to_contain_text(marker)
    check(".128 quote customer selector literal", select_q.locator("mp-probe").count() == 0)
    literal("quote service chip", "#qChips", "Service " + marker)
    open_screen("services", "loadServices()")
    literal("services", "#svcList", "Service " + marker)
    open_screen("parts", "loadParts()")
    literal("stock", "#partList", "Stock " + marker)
    expect(browser_page.locator("#partList [data-use]")).to_have_attribute("data-use", "Stock " + marker)
    open_screen("expenses", "loadExpenses()")
    literal("expenses", "#expenseList", "Expense " + marker)
    literal("expense category", "#expenseList", "Category " + marker)
    open_screen("staff", "loadStaff()")
    literal("staff", "#staffList", "Team " + marker)
    browser_page.evaluate("openSettings(); void loadPerms();")
    literal("member permissions", "#permList", "Team " + marker)
    browser_page.evaluate("openActivity()")
    literal("activity log", "#activityList", "Team " + marker)
    browser_page.evaluate("openSessions()")
    literal("sessions", "#sessionList", "Team " + marker)
    browser_page.evaluate("openRecurring()")
    literal("recurring invoices", "#recList", "Recurring " + marker)
    select_rec = browser_page.locator(f'#recCustomer option[value="{cust}"]')
    expect(select_rec).to_contain_text(marker)
    check(".128 recurring customer selector literal", select_rec.locator("mp-probe").count() == 0)
    browser_page.evaluate(f"openChecks({report})")
    literal("visit checklist", "#checksList", "Check " + marker)
    expect(browser_page.locator("#checksList [data-check-note]")).to_have_value(note)
    browser_page.evaluate("openMoney()")
    literal("cash box", "#treasuryCard", "Cash " + marker)
    literal("balances", "#balancesBox")
    open_screen("finance", "loadFinance()")
    literal("finance top customers", "#financeBody")
    browser_page.evaluate("openSearch()")
    browser_page.locator("#searchInput").fill("Marker")
    literal("search results", "#searchOut")
    open_screen("home", "[loadHome(), paintAlerts()]")
    literal("dashboard due list", "#dueList", "Contract " + marker)
    literal("dashboard alerts", "#alertBar", "Stock " + marker)
    browser_page.evaluate(f"void openCustomer({cust})")
    browser_page.locator("#archiveCustomerBtn").click()
    literal("archive confirmation name", "#mpModalBody")
    browser_page.locator("#mpModalCancel").click()
    browser_page.evaluate(f"void openCustomer({unused})")
    expect(browser_page.locator("#custTitle")).to_contain_text("Unused " + marker)
    browser_page.locator("#archiveCustomerBtn").click()
    literal("delete confirmation name", "#mpModalBody", "Unused " + marker)
    expect(browser_page.locator("#delConfirm")).to_have_attribute("placeholder", "Unused " + marker)
    browser_page.locator("#mpModalCancel").click()


try:
    with tempfile.TemporaryDirectory(prefix="mp126-") as d126:
        env126 = dict(os.environ, MAINTPRO_PLATFORM_ADMIN_IDS="", MAINTPRO_DEMO="0",
                      MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="", MAINTPRO_DATA_DIR=d126,
                      MAINTPRO_BACKUP_DIR=str(Path(d126) / "backups"),
                      MAINTPRO_DB=str(Path(d126) / "admin.db"))
        no_admin = dict(env126, MAINTPRO_DB=str(Path(d126) / "no-admin.db"))
        admin = {"company": "شركة إدارة", "name": "مسؤول", "phone": "+201555260001", "password": "FixturePass126!"}
        client = dict(admin, company="شركة عميل", phone="01555260002")
        _setup = _setup_126(env126, admin)
        check(".126 التنصيب المحلي بيعمل المسؤول", _setup.returncode == 0, _setup.stderr)
        _again = _setup_126(env126, dict(admin, password="DifferentPass126!"))
        check(".126 إعادة التنصيب لا تغيّر الحساب أو كلمة السر", _again.returncode == 0
              and "already exists" in _again.stdout)
        with _start_126(env126):
            status, out = call("/api/login", {k: admin[k] for k in ("phone", "password")})
            a_token = out["token"]
            a_me = call("/api/me", token=a_token)[1]
            check(".126 دخول المسؤول وفتح لوحة الإدارة", status == 200 and a_me["owner_unlimited"]
                  and a_me["platform_admin"] and call("/api/admin/overview", token=a_token)[0] == 200)
            check(".126 النسخة الكاملة للمسؤول شغالة", call("/api/backup", token=a_token, raw=True)[0] == 200)
            status, dupe = call("/api/register", dict(admin, phone="20 1555 260 001"))
            check(".126 الموبايل بتاع المسؤول ما يتسجلش من الويب", status == 400
                  and "متسجل قبل كده" in dupe["error"])
            # Inert text with all five HTML metacharacters; contains no script or handler.
            name_probe = "Workshop <span>text</span> & \"double\" 'single'"
            probe = dict(client, company=name_probe, phone="01555260004")
            check(".127 بيانات اختبار الاسم بتتسجل وبترجع بالحروف الأصلية",
                  call("/api/register", probe)[0] == 200 and any(w["name"] == name_probe for w in
                      call("/api/admin/overview", token=a_token)[1]["items"]))
            admin_source = _page.split("async function loadAdmin(){", 1)[1].split("window.openAdmin", 1)[0]
            check(".127 اسم الشركة بيتعيّن كنص في لوحة الإدارة",
                  "name.textContent = w.name" in admin_source and "list.innerHTML" not in admin_source)
            # Optional real browser check: pip install playwright, then set MAINTPRO_TEST_CHROME.
            if os.getenv("MAINTPRO_TEST_CHROME"):
                from playwright.sync_api import expect, sync_playwright
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ["MAINTPRO_TEST_CHROME"],
                                                 headless=True, args=["--no-sandbox"])
                    browser_page = browser.new_page()
                    browser_page.goto(BASE)
                    browser_page.locator("#toLogin").click()
                    browser_page.locator("#phone").fill(admin["phone"])
                    browser_page.locator("#password").fill(admin["password"])
                    browser_page.locator("#doLogin").click()
                    browser_page.locator("button[data-tab=more]").click()
                    browser_page.locator("#moreAdmin").click()
                    node = browser_page.locator("#adminList .who").get_by_text(name_probe, exact=True)
                    expect(node).to_be_visible()
                    check(".127 المتصفح بيعرض اسم الشركة كنص من غير عناصر HTML",
                          node.text_content() == name_probe and node.evaluate(
                              "el => el.childNodes.length === 1 && el.firstChild.nodeType === Node.TEXT_NODE"))
                    _test_rendering_128(browser_page, call, a_token, env126["MAINTPRO_DB"])
                    browser.close()
            c_token = call("/api/register", client)[1]["token"]
            c_me = call("/api/me", token=c_token)[1]
            check(".126 صاحب شركة ثانية مش مسؤول", not c_me["owner_unlimited"] and not c_me["platform_admin"]
                  and call("/api/admin/overview", token=c_token)[0] == 403)
            invite = call("/api/staff/invite", {}, token=a_token)[1]["code"]
            staff = {"code": invite, "name": "موظف", "phone": "01555260003", "password": "StaffFixture126!"}
            s_token = call("/api/join", staff)[1]["token"]
            s_me = call("/api/me", token=s_token)[1]
            check(".126 موظف نفس المساحة يستفيد من الباقة ولا يدخل لوحة الإدارة", s_me["owner_unlimited"]
                  and not s_me["platform_admin"] and call("/api/admin/overview", token=s_token)[0] == 403
                  and call("/api/admin/codes", token=s_token)[0] == 403
                  and call("/api/admin/plan", {}, token=s_token)[0] == 403
                  and call("/api/admin/codes", {}, token=s_token)[0] == 403
                  and call("/api/backup", token=s_token)[0] == 403)
            members = call("/api/staff", token=a_token)[1]
            a_uid = members["me_id"]
            staff_id = next(r["user_id"] for r in members["items"] if r["phone"] == staff["phone"])
            check(".126 مفيش إصدار أكواد لمساحة تانية",
                  call("/api/staff/reset-code", {"user_id": staff_id}, token=c_token)[0] == 404)
            # A second workspace owner still may not issue a code for the platform administrator.
            call("/api/staff/role", {"user_id": staff_id, "role": "owner"}, token=a_token)
            check(".126 عضو عادي في نفس المساحة ما يطلعش كود للمسؤول",
                  call("/api/staff/reset-code", {"user_id": a_uid}, token=s_token)[0] == 403)
            status, code = call("/api/staff/reset-code", {"user_id": staff_id}, token=a_token)
            new = "NewFixtureStaff126!"
            reset_path = "/api/password/reset"
            check(".126 كود الاستعادة ما ينتقلش لحساب أو شركة تانية", status == 200
                  and call(reset_path, {"phone": client["phone"], "code": code["code"], "new": new})[0] == 400
                  and call(reset_path, {"phone": admin["phone"], "code": code["code"], "new": new})[0] == 400)
            check(".126 الاستعادة بتشتغل لنفس الحساب في نفس المساحة",
                  call(reset_path, {"phone": staff["phone"], "code": code["code"], "new": new})[0] == 200
                  and call("/api/login", {"phone": staff["phone"], "password": new})[0] == 200)
            code = call("/api/recovery/codes", {}, token=a_token)[1]["codes"][0]
            admin_new = "NewFixtureAdmin126!"
            status, recovered = call("/api/recovery/reset", {"phone": admin["phone"], "code": code,
                                                               "password": admin_new})
            check(".126 المسؤول يستعيد حسابه بكود استرجاعه الشخصي", status == 200
                  and recovered["kind"] == "recovery"
                  and call("/api/login", {"phone": admin["phone"], "password": admin_new})[0] == 200)
            backup = call("/api/backup/workspace", token=c_token)[1]
            check(".126 JSON لا يحتوي حسابات الدخول", "workspace_members" not in backup["tables"])
            ignored_only = {"tables": {"workspace_members": {"columns": [], "rows": []}}}
            check(".126 ملف حسابات فقط مش نسخة شغل صالحة",
                  call("/api/import", {"mode": "replace", "payload": ignored_only}, token=c_token)[0] == 400)
            legacy_payload = {"tables": dict(ignored_only["tables"], customers={"columns": [], "rows": []})}
            check(".126 استيراد JSON قديم لا يغيّر حسابات الدخول",
                  call("/api/import", {"mode": "replace", "payload": legacy_payload}, token=c_token)[0] == 200
                  and call("/api/me", token=c_token)[0] == 200)
        with _start_126(no_admin):
            n_token = call("/api/register", admin)[1]["token"]
            n_me = call("/api/me", token=n_token)[1]
            check(".126 تنصيب من غير مسؤول: أول تسجيل يفضل حساب عادي", not n_me["platform_admin"]
                  and not n_me["owner_unlimited"] and call("/api/admin/overview", token=n_token)[0] == 403)
        collision = _setup_126(no_admin, admin)
        check(".126 التنصيب يرفض ترقية حساب موجود تلقائيًا", collision.returncode != 0
              and "مفيش ترقية تلقائية" in collision.stderr)
        import sqlite3
        with sqlite3.connect(no_admin["MAINTPRO_DB"]) as c126:
            check(".126 تنصيب بدون مسؤول يفضل بلا صلاحيات منصة", not c126.execute(
                "SELECT 1 FROM platform_admins").fetchone())
            c126.execute("INSERT INTO platform_admins VALUES(-42,'reserved fixture','2026-12-01')")
        with _start_126(no_admin):
            reserved_me = call("/api/register", client)[1]["token"]
            with sqlite3.connect(no_admin["MAINTPRO_DB"]) as c126:
                client_uid = c126.execute("SELECT telegram_user_id FROM workspace_members WHERE phone=?",
                                          (client["phone"],)).fetchone()[0]
            check(".126 رقم مسؤول محجوز لا يتوزع لحساب جديد", client_uid < -42
                  and call("/api/admin/overview", token=reserved_me)[0] == 403)
except Exception as exc126:
    check(".126 اختبار حسابات المنصة", False, exc126)


# ---------------- .129 WAL, concurrency, safe migration, tested restore ----------------
section(".129 WAL والتزامن")
import base64 as _b64
import collections as _collections
import shutil as _shutil
import sqlite3 as _sqlite
import threading as _threading
import zlib as _zlib
import struct as _struct

with m.db() as _conn129:
    _journal129 = _conn129.execute("PRAGMA journal_mode").fetchone()[0]
    _fk129 = _conn129.execute("PRAGMA foreign_keys").fetchone()[0]
    _busy129 = _conn129.execute("PRAGMA busy_timeout").fetchone()[0]
check(".129 journal_mode = WAL على اتصال جديد", str(_journal129).lower() == "wal", _journal129)
check(".129 foreign_keys وbusy_timeout زي الأول",
      _fk129 == 1 and _busy129 == 30000, (_fk129, _busy129))

# synchronous لكل اتصال: لو اتغير على اتصال، الاتصال اللي بعده بيرجع NORMAL
_loud = m.db()
_loud.execute("PRAGMA synchronous=FULL")
_loud_sync = _loud.execute("PRAGMA synchronous").fetchone()[0]
_loud.close()
_quiet = m.db()
_quiet_sync = _quiet.execute("PRAGMA synchronous").fetchone()[0]
_quiet.close()
check(".129 synchronous=NORMAL بيتظبط مع كل فتح اتصال", _loud_sync == 2 and _quiet_sync == 1,
      (_loud_sync, _quiet_sync))

# WAL متخزن في ملف القاعدة نفسه: عملية تانية (من غير كودنا) بتقراه WAL
_probe129 = subprocess.run([sys.executable, "-c",
                            "import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute("
                            "'PRAGMA journal_mode').fetchone()[0])", str(m.DB_NAME)],
                           capture_output=True, text=True, timeout=20)
check(".129 WAL ثابت في ملف القاعدة بعد قفل الاتصالات",
      _probe129.stdout.strip().lower() == "wal", _probe129.stdout.strip() or _probe129.stderr[-200:])

check(".129 جدول schema_version موجود ومسجل فيه البيلد",
      _sqlite.connect(str(m.DB_NAME)).execute(
          "SELECT version, build FROM schema_version").fetchone() == (m.SCHEMA_VERSION, m.BUILD))


def _dump129(path):
    """كل صف في كل جدول + نص السكيما — للمقارنة الحرفية قبل وبعد."""
    conn = _sqlite.connect(str(path))
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        rows = {}
        for table in tables:
            try:
                rows[table] = conn.execute("SELECT * FROM %s ORDER BY rowid" % table).fetchall()
            except _sqlite.DatabaseError:
                rows[table] = conn.execute("SELECT * FROM %s" % table).fetchall()
        schema = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        return rows, schema
    finally:
        conn.close()


@contextmanager
def _server129(env, log_path):
    """سيرفر حقيقي على بورت فاضي، وبيسيب اللوج على القرص عشان ندوّر على «database is locked»."""
    global BASE
    old_base = BASE
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    BASE = "http://127.0.0.1:%d" % port
    handle = open(str(log_path), "w+", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([sys.executable, str(HERE / "api_server.py")],
                            env=dict(env, MAINTPRO_APP_PORT=str(port)),
                            stdout=handle, stderr=subprocess.STDOUT)
    try:
        for _ in range(300):
            if proc.poll() is not None:
                break
            try:
                if call("/api/health")[0] == 200:
                    yield str(log_path)
                    return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(.05)
        handle.flush()
        handle.seek(0)
        raise RuntimeError("السيرفر مقامش: " + handle.read()[-1500:])
    finally:
        BASE = old_base
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        handle.close()


def _call129(path, data=None, token=None, raw=False):
    request = urllib.request.Request(BASE + path, method="POST" if data is not None else "GET")
    body = None
    if data is not None:
        request.add_header("Content-Type", "application/json")
        body = json.dumps(data).encode()
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, body, timeout=60) as response:
            payload = response.read()
            return response.status, (payload if raw else json.loads(payload.decode()))
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            return error.code, json.loads(payload.decode() or "{}")
        except Exception:
            return error.code, {}


def _png129(width, height, rgb=(200, 60, 40)):
    """PNG حقيقي (مضغوط) — عشان نتأكد إن الصورة بتتفتح مش بس بايتات."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag, data):
        return (_struct.pack(">I", len(data)) + tag + data
                + _struct.pack(">I", _zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", _struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", _zlib.compress(raw, 6)) + chunk(b"IEND", b""))


# ١) عشر خيوط بتسجل فواتير ودفعات في نفس اللحظة على سيرفر حقيقي
try:
    with tempfile.TemporaryDirectory(prefix="mp129-conc-") as conc:
        env_conc = dict(os.environ, MAINTPRO_DATA_DIR=conc,
                        MAINTPRO_DB=str(Path(conc) / "app.db"),
                        MAINTPRO_BACKUP_DIR=str(Path(conc) / "backups"),
                        MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                        MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        admin129 = {"company": "شركة أ", "name": "مسؤول", "phone": "+201555261001",
                    "password": "FixturePass129!"}
        _setup_126(env_conc, admin129)
        with _server129(env_conc, Path(conc) / "server.log") as _log:
            tok_a = call("/api/login", {"phone": admin129["phone"],
                                        "password": admin129["password"]})[1]["token"]
            call("/api/company/invoice-details",
                 {"tax_id": "123456789", "address": "عنوان أ", "company_phone": "0100"}, tok_a)
            company_b = dict(admin129, company="شركة ب", phone="01555261002")
            tok_b = call("/api/register", company_b)[1]["token"]
            call("/api/company/invoice-details",
                 {"tax_id": "987654321", "address": "عنوان ب", "company_phone": "0101"}, tok_b)
            cust_a = call("/api/customers", {"company": "عميل أ", "name": "أ", "phone": "0100"}, tok_a)[1]["id"]
            cust_b = call("/api/customers", {"company": "عميل ب", "name": "ب", "phone": "0101"}, tok_b)[1]["id"]
            shared = {}
            for tag, token, cust in (("a", tok_a, cust_a), ("b", tok_b, cust_b)):
                ids = []
                for _i in range(5):
                    q = call("/api/quotes", {"customer_id": cust, "items": [
                        {"description": "بند", "quantity": 1, "unit_price": 1000}]}, token)[1]["id"]
                    ids.append(call("/api/invoices", {"quote_id": q}, token)[1]["id"])
                shared[tag] = ids

            outcomes = []
            outcomes_lock = _threading.Lock()
            start = _threading.Barrier(10)

            def _worker(n):
                tag = "a" if n < 5 else "b"
                token = tok_a if tag == "a" else tok_b
                cust = cust_a if tag == "a" else cust_b
                invoice = shared[tag][n % 5]
                start.wait()
                for i in range(10):
                    s1, r1 = _call129("/api/quotes", {"customer_id": cust, "items": [
                        {"description": "خيط %d-%d" % (n, i), "quantity": 2, "unit_price": 50}]}, token)
                    s2, r2 = (_call129("/api/invoices", {"quote_id": r1.get("id")}, token)
                              if s1 == 200 else (0, {}))
                    s3, _r3 = _call129("/api/payments", {"invoice_id": invoice, "amount": 100}, token)
                    with outcomes_lock:
                        outcomes.append((n, s1, s2, s3))

            _threads = [_threading.Thread(target=_worker, args=(n,)) for n in range(10)]
            _began = time.time()
            for _t in _threads:
                _t.start()
            for _t in _threads:
                _t.join()
            _elapsed = time.time() - _began

            _codes = _collections.Counter(code for row in outcomes for code in row[1:])
            check(".129 العشر خيوط خلّصوا كلهم من غير خطأ سيرفر",
                  len(outcomes) == 100 and set(_codes) <= {200, 400}, dict(_codes))
            check(".129 كل عرض وكل فاتورة اتسجلوا (صفر فقدان صفوف)",
                  _codes[200] >= 200, dict(_codes))
            _db = _sqlite.connect(str(Path(conc) / "app.db"))
            _inv = dict(_db.execute("SELECT tenant_id, COUNT(*) FROM invoices GROUP BY 1").fetchall())
            _pay = dict((r[0], (r[1], r[2])) for r in _db.execute(
                "SELECT tenant_id, COUNT(*), SUM(amount) FROM invoice_payments GROUP BY 1"))
            _per = _db.execute("SELECT invoice_id, COUNT(*), SUM(amount) FROM invoice_payments "
                               "GROUP BY 1 ORDER BY 1").fetchall()
            _status = _db.execute("SELECT status FROM invoices WHERE id IN (%s)"
                                  % ",".join(str(i) for i in shared["a"] + shared["b"])).fetchall()
            _integrity = _db.execute("PRAGMA integrity_check").fetchone()[0]
            _db.close()
            check(".129 صفوف الفواتير متطابقة (٥ أساسية + ٥٠ من الخيوط لكل شركة)",
                  sorted(_inv.values()) == [55, 55], _inv)
            check(".129 صفوف الدفعات متطابقة (٥٠ لكل شركة بإجمالي ٥٠٠٠)",
                  sorted(_pay.values()) == [(50, 5000.0), (50, 5000.0)], _pay)
            check(".129 كل فاتورة مشتركة اتدفع عليها ١٠ × ١٠٠ = ١٠٠٠ بالظبط",
                  len(_per) == 10 and all(rows == 10 and abs(total - 1000.0) < 0.01
                                          for _id, rows, total in _per), _per)
            check(".129 الفواتير المدفوعة كلها paid (مفيش «جزئي» على فاتورة مكتملة)",
                  len(_status) == 10 and all(s == "paid" for (s,) in _status), _status)
            check(".129 القاعدة سليمة بعد التزامن", _integrity == "ok", _integrity)
            check(".129 صفر «database is locked» في لوج السيرفر",
                  Path(_log).read_text(encoding="utf-8", errors="replace").count("database is locked") == 0)
            print("       (الزمن: %.1f ثانية لعشر خيوط)" % _elapsed)
except Exception as _exc129c:
    check(".129 اختبار التزامن على سيرفر حقيقي", False, _exc129c)


# ٢) ترقية قاعدة .128 (من غير schema_version) — نسخة، معاملة واحدة، ورجوع كامل
section(".129 الترقية الآمنة")
_keep_db = m.DB_NAME
try:
    with tempfile.TemporaryDirectory(prefix="mp129-mig-") as mig:
        mig = Path(mig)
        old_db = mig / "old.db"
        m.DB_NAME = str(old_db)
        m.init_db()
        _ws = m.claim_or_create_workspace(7201, "شركة قديمة")
        m.CURRENT_TENANT.set(_ws)
        with m.db() as _c:
            _c.execute("UPDATE workspaces SET tax_id=?, address=?, company_phone=? WHERE id=?",
                       ("111-222-333", "عنوان قديم", "01000000000", _ws))
        _cust = m.add_customer("عميل قديم", "م. قديم", "01000000000", "عنوان")
        _quote, _ = m.save_quote(_cust, [{"description": "بند قديم", "quantity": 2,
                                          "unit_price": 150}], "2026-12-01")
        _invoice, _ = m.create_invoice_from_quote(_quote, 7201)
        m.record_payment(_invoice, 100, 7201, "نقدي")
        _report = m.add_maintenance_report(_cust, "معدة", "عطل", "حل", "", "فني", "2026-12-02")
        # نخليها قاعدة .128 بالظبط: من غير schema_version، وsettings بالشكل القديم
        with m.db() as _c:
            _c.execute("DROP TABLE schema_version")
            _c.execute("DROP TABLE settings")
            _c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, "
                       "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            _c.execute("INSERT INTO settings(key,value) VALUES('company_name','شركة قديمة')")
            _c.execute("INSERT INTO settings(key,value) VALUES('pay_instapay','01000000000')")
        _before_rows, _before_schema = _dump129(old_db)
        check(".129 قاعدة .128 التجريبية فعلاً من غير schema_version",
              "schema_version" not in _before_rows)

        m.init_db()
        _after_rows, _after_schema = _dump129(old_db)
        _backups = sorted(mig.glob("maintpro-before-upgrade-*.db"))
        check(".129 الترقية عملت نسخة احتياطية باسم فيه التاريخ", len(_backups) == 1, _backups)
        _bk = _sqlite.connect(str(_backups[0])) if _backups else None
        check(".129 النسخة اللي قبل الترقية سليمة وفيها نفس البيانات",
              bool(_bk) and _bk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
              and _bk.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
              == len(_before_rows.get("invoices", [])),
              _backups[0].name if _backups else "مفيش نسخة")
        if _bk:
            _bk.close()
        check(".129 رقم السكيما اتسجل بعد الترقية",
              _sqlite.connect(str(old_db)).execute(
                  "SELECT version, build FROM schema_version").fetchone() == (m.SCHEMA_VERSION, m.BUILD))
        _migrated_tables = ("settings", "platform_settings")
        _untouched = [t for t in _before_rows
                      if t not in _migrated_tables and _before_rows[t] != _after_rows.get(t)]
        check(".129 كل صف في كل جدول رجع زي ما هو بعد الترقية", not _untouched, _untouched)
        _settings_rows = _after_rows.get("settings", [])
        _platform_rows = _after_rows.get("platform_settings", [])
        check(".129 settings القديم اترقّى من غير فقدان (اسم الشركة فضل، ومفتاح الدفع راح للمنصة)",
              any("شركة قديمة" in str(row) for row in _settings_rows)
              and any("pay_instapay" in str(row) for row in _platform_rows)
              and all(len(row) == 4 for row in _settings_rows), (_settings_rows, _platform_rows))

        # الاحتفاظ بآخر ٥ نسخ
        for _i in range(6):
            with m.db() as _c:
                _c.execute("DROP TABLE IF EXISTS schema_version")
            m.init_db()
        _kept = sorted(mig.glob("maintpro-before-upgrade-*.db"))
        check(".129 بيحتفظ بآخر ٥ نسخ قبل الترقية بس", len(_kept) == 5, len(_kept))

        # ترقية مكسورة عمدًا: القاعدة ترجع زي ما كانت بالظبط
        broken = mig / "broken.db"
        _shutil.copy2(str(old_db), str(broken))
        with _sqlite.connect(str(broken)) as _c:
            _c.execute("DROP TABLE schema_version")
        m.DB_NAME = str(broken)
        _before_broken = _dump129(broken)

        def _broken_upgrade(conn):
            conn.execute("ALTER TABLE customers ADD COLUMN should_rollback TEXT")
            conn.execute("CREATE TABLE junk_rollback (x INTEGER)")
            raise RuntimeError("ترقية مكسورة عمدًا (اختبار)")

        _real_extra = m._ensure_extra_schemas
        m._ensure_extra_schemas = _broken_upgrade
        try:
            m.init_db()
            _raised = False
        except RuntimeError:
            _raised = True
        finally:
            m._ensure_extra_schemas = _real_extra
        _after_broken = _dump129(broken)
        check(".129 ترقية مكسورة بترفع خطأ وترجّع القاعدة زي ما كانت بالظبط",
              _raised and _before_broken == _after_broken,
              (_raised, [t for t in _before_broken[0] if _before_broken[0][t] != _after_broken[0].get(t)]))
        check(".129 مفيش عمود ولا جدول نص-ترقية فضل ورا",
              "should_rollback" not in [row[1] for row in
                                        _sqlite.connect(str(broken)).execute("PRAGMA table_info(customers)")]
              and "junk_rollback" not in _after_broken[0])

        # قاعدة فاضية + ترقية مكسورة: مفيش ولا جدول
        fresh_fail = mig / "fresh_fail.db"
        m.DB_NAME = str(fresh_fail)
        m._ensure_extra_schemas = _broken_upgrade
        try:
            m.init_db()
            _raised2 = False
        except RuntimeError:
            _raised2 = True
        finally:
            m._ensure_extra_schemas = _real_extra
        _fresh_tables = _sqlite.connect(str(fresh_fail)).execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        check(".129 فشل الترقية على قاعدة جديدة ما بيسيبش ولا جدول",
              _raised2 and _fresh_tables == [], _fresh_tables)
finally:
    m.DB_NAME = _keep_db
    m.init_db()


# ٣) استعادة نسخة احتياطية متختبرة: بيانات، نسخة، مسح، استرجاع، مقارنة
section(".129 استعادة النسخة الاحتياطية")
try:
    with tempfile.TemporaryDirectory(prefix="mp129-restore-") as rst:
        rst = Path(rst)
        env_rst = dict(os.environ, MAINTPRO_DATA_DIR=str(rst),
                       MAINTPRO_DB=str(rst / "app.db"),
                       MAINTPRO_BACKUP_DIR=str(rst / "backups"),
                       MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                       MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        admin_r = {"company": "شركة الاستعادة", "name": "مسؤول", "phone": "+201555262001",
                   "password": "FixturePass129!"}
        _setup_126(env_rst, admin_r)
        _png = _png129(80, 40)
        _sig = _png129(120, 60, (20, 30, 60))
        _photo_files = {}
        with _server129(env_rst, rst / "server.log"):
            tok_r = call("/api/login", {"phone": admin_r["phone"],
                                        "password": admin_r["password"]})[1]["token"]
            call("/api/company/invoice-details",
                 {"tax_id": "555666777", "address": "عنوان الاستعادة", "company_phone": "0100"}, tok_r)
            company2 = dict(admin_r, company="شركة تانية", phone="01555262002")
            tok2 = call("/api/register", company2)[1]["token"]
            call("/api/company/invoice-details",
                 {"tax_id": "888999000", "address": "عنوان تاني", "company_phone": "0102"}, tok2)
            _ids = {}
            for tag, token in (("a", tok_r), ("b", tok2)):
                cust = call("/api/customers", {"company": "عميل " + tag, "name": "اسم " + tag,
                                               "phone": "0100000" + tag}, token)[1]["id"]
                quote = call("/api/quotes", {"customer_id": cust, "items": [
                    {"description": "بند " + tag, "quantity": 3, "unit_price": 250}]}, token)[1]["id"]
                invoice = call("/api/invoices", {"quote_id": quote}, token)[1]["id"]
                call("/api/payments", {"invoice_id": invoice, "amount": 200}, token)
                report = call("/api/reports", {"customer_id": cust, "equipment": "معدة " + tag,
                                               "problem": "عطل " + tag, "solution": "حل " + tag,
                                               "parts": "", "technician": "فني"}, token)[1]["id"]
                photo = call("/api/reports/%d/photos" % report,
                             {"name": "photo-%s.png" % tag, "mime": "image/png",
                              "data": _b64.b64encode(_png).decode(), "caption": "صورة " + tag},
                             token)[1]["file"]
                call("/api/reports/%d/signature" % report,
                     {"image": "data:image/png;base64," + _b64.b64encode(_sig).decode()}, token)
                _ids[tag] = {"customer": cust, "quote": quote, "invoice": invoice,
                             "report": report, "photo": photo}
                _photo_files[photo] = _png

            status, made = call("/api/backups", {}, token=tok_r)
            check(".129 النسخة الاحتياطية اتعملت من الشاشة", status == 200 and made.get("name"), made)
            backup_name = made["name"]
            snapshot_rows, snapshot_schema = _dump129(rst / "app.db")
            _counts = {t: len(rows) for t, rows in snapshot_rows.items()}
            check(".129 البيانات اللي هتتسترجع موجودة فعلاً قبل النسخة",
                  _counts.get("customers", 0) >= 2 and _counts.get("invoices", 0) >= 2
                  and _counts.get("invoice_payments", 0) >= 2
                  and _counts.get("visit_photos", 0) == 2, _counts)

            # امسح كل بيانات الشغل (الحسابات والجلسات بس هي اللي بتفضل)
            _keep_tables = {"workspaces", "workspace_members", "platform_admins", "plans",
                            "app_sessions", "app_codes", "platform_settings", "member_perms",
                            "schema_version", "login_throttle", "session_activity", "sqlite_sequence"}
            _wipe = _sqlite.connect(str(rst / "app.db"))
            _removed = 0
            for table in [r[0] for r in _wipe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")]:
                if table in _keep_tables:
                    continue
                _removed += _wipe.execute("DELETE FROM %s" % table).rowcount
            _wipe.commit()
            _left = _wipe.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
            _wipe.close()
            check(".129 المسح شال البيانات فعلاً قبل الاسترجاع", _removed > 10 and _left == 0,
                  (_removed, _left))

            status, restored = call("/api/backups/restore", {"name": backup_name}, tok_r)
            check(".129 الاسترجاع رجع بنجاح وعمل نسخة أمان", status == 200 and restored.get("ok")
                  and restored.get("safety_copy"), restored)
            after_rows, after_schema = _dump129(rst / "app.db")
            _volatile = {"audit_log", "session_activity", "login_throttle"}
            _diff = [t for t in snapshot_rows
                     if t not in _volatile and t != "sqlite_sequence"
                     and snapshot_rows[t] != after_rows.get(t)]
            _seq_before = {row[0]: row[1] for row in snapshot_rows.get("sqlite_sequence", [])
                           if row[0] not in _volatile}
            _seq_after = {row[0]: row[1] for row in after_rows.get("sqlite_sequence", [])
                          if row[0] not in _volatile}
            check(".129 عدّادات المعرّفات (AUTOINCREMENT) رجعت زي ما هي",
                  _seq_before == _seq_after, (_seq_before, _seq_after))
            check(".129 كل صف رجع بنفس المعرّفات والأرقام بعد الاسترجاع", not _diff,
                  [(t, len(snapshot_rows[t]), len(after_rows.get(t, []))) for t in _diff])
            check(".129 السكيما رجعت زي ما كانت", snapshot_schema == after_schema)
            _re = _sqlite.connect(str(rst / "app.db"))
            _check_rows = {
                "invoice": _re.execute("SELECT id, total FROM invoices ORDER BY id").fetchall(),
                "payment": _re.execute("SELECT id, invoice_id, amount FROM invoice_payments "
                                       "ORDER BY id").fetchall(),
                "photo": _re.execute("SELECT id, report_id, filename FROM visit_photos "
                                     "ORDER BY id").fetchall(),
                "signature": _re.execute("SELECT id, signature_path FROM maintenance_reports "
                                         "ORDER BY id").fetchall(),
            }
            _re.close()
            check(".129 أرقام الفواتير والدفعات والصور والتوقيعات زي ما هي",
                  len(_check_rows["invoice"]) == 2 and len(_check_rows["payment"]) == 2
                  and len(_check_rows["photo"]) == 2
                  and all(row[1] for row in _check_rows["signature"]), _check_rows)
            _photo_detail = []
            for name, blob in _photo_files.items():
                _owner = tok_r if name == _ids["a"]["photo"] else tok2
                status, body = call("/api/photos/" + name, token=_owner, raw=True)
                _photo_detail.append((name, status, len(body) if isinstance(body, bytes) else body,
                                      len(blob), isinstance(body, bytes) and body == blob))
            check(".129 صور الزيارة بتتفتح بعد الاسترجاع بنفس البايتات",
                  all(row[1] == 200 and row[4] for row in _photo_detail), _photo_detail)
            status, pdf = call("/api/reports/%d/pdf" % _ids["a"]["report"], token=tok_r, raw=True)
            check(".129 تقرير الزيارة بالتوقيع بيتولد بعد الاسترجاع",
                  status == 200 and pdf[:4] == b"%PDF", (status, pdf[:8]))
            try:
                from PIL import Image
                import io as _io
                _img = Image.open(_io.BytesIO(_photo_files[_ids["a"]["photo"]]))
                _img.load()
                check(".129 الصورة المسترجعة صورة حقيقية بتتفتح", _img.size == (80, 40), _img.size)
            except ImportError:
                pass

        # تنصيبة نضيفة: النسخة لوحدها (من غير مجلد الصور)
        with tempfile.TemporaryDirectory(prefix="mp129-clean-") as clean:
            clean = Path(clean)
            env_clean = dict(os.environ, MAINTPRO_DATA_DIR=str(clean),
                             MAINTPRO_DB=str(clean / "app.db"),
                             MAINTPRO_BACKUP_DIR=str(clean / "backups"),
                             MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                             MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
            _cli = subprocess.run([sys.executable, str(HERE / "restore-backup.py"),
                                   str(rst / "backups" / backup_name),
                                   "--data-dir", str(clean), "--yes"],
                                  capture_output=True, text=True, timeout=120, env=env_clean)
            check(".129 الاسترجاع على تنصيبة نضيفة (بسكربت الاسترجاع) نجح", _cli.returncode == 0,
                  ((_cli.stdout or "")[-200:], (_cli.stderr or "")[-200:]))
            with _server129(env_clean, clean / "server.log"):
                status, _me = call("/api/login", {"phone": admin_r["phone"],
                                                  "password": admin_r["password"]})
                check(".129 تنصيبة نضيفة + النسخة = الحساب والبيانات رجعوا",
                      status == 200 and _me.get("token"), status)
                tok_c = _me["token"]
                tok_b_clean = call("/api/login", {"phone": company2["phone"],
                                                  "password": company2["password"]})[1].get("token")
                _seen = []
                for _tag, _tk in (("a", tok_c), ("b", tok_b_clean)):
                    status, _reports = call("/api/reports?customer_id=%d" % _ids[_tag]["customer"],
                                            token=_tk)
                    _seen.append(len(_reports.get("items", [])) if status == 200 else -1)
                check(".129 التقارير رجعت في التنصيبة النضيفة (الشركتين)",
                      _seen == [1, 1], _seen)
                _photos_ok = []
                for _tag, _tk in (("a", tok_c), ("b", tok_b_clean)):
                    _pname = _ids[_tag]["photo"]
                    _st, _body = call("/api/photos/" + _pname, token=_tk, raw=True)
                    _photos_ok.append(_st == 200 and _body == _photo_files[_pname])
                check(".129 التنصيبة النضيفة: الصور جوه النسخة وبتتفتح بنفس البايتات",
                      all(_photos_ok), _photos_ok)
                _sig_ok = []
                for _tag in ("a", "b"):
                    _file = clean / "signatures" / ("report_%d.png" % _ids[_tag]["report"])
                    _sig_ok.append(_file.is_file() and _file.read_bytes() == _sig)
                check(".129 التنصيبة النضيفة: التوقيعات بنفس البايتات", all(_sig_ok), _sig_ok)
except Exception as _exc129r:
    check(".129 اختبار الاستعادة", False, _exc129r)


# ---------------- .130 نسخة كاملة: قاعدة + صور + توقيعات ----------------
section(".130 النسخة الكاملة (قاعدة + صور + توقيعات)")
import zipfile as _zip130
import hashlib as _hash130

_APP130 = (HERE / "api_server.py").read_text(encoding="utf-8")
_BOT130 = (HERE / "MaintPro_Arabic.py").read_text(encoding="utf-8")
check(".131 BUILD = 2026-12-12.131", 'BUILD = "2026-12-12.131"' in _BOT130)
check(".130 طابور الاتصالات ١٢٨", "request_queue_size = 128" in _APP130
      and "MaintProHTTPServer" in _APP130 and "module.MaintProHTTPServer" in _BOT130)
check(".130 سكربت الاسترجاع من بره البرنامج موجود", (HERE / "restore-backup.py").is_file())


def _manifest130(path):
    with _zip130.ZipFile(str(path)) as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        members = {name: archive.read(name) for name in archive.namelist()}
    return manifest, members


try:
    with tempfile.TemporaryDirectory(prefix="mp130-full-") as full:
        full = Path(full)
        env_full = dict(os.environ, MAINTPRO_DATA_DIR=str(full),
                        MAINTPRO_DB=str(full / "app.db"),
                        MAINTPRO_BACKUP_DIR=str(full / "backups"),
                        MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                        MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        admin130 = {"company": "شركة النسخة الكاملة", "name": "مسؤول",
                    "phone": "+201555263001", "password": "FixturePass130!"}
        _setup_126(env_full, admin130)
        _png130 = _png129(160, 120)
        _sig130 = _png129(240, 120, (10, 40, 90))
        with _server129(env_full, full / "server.log"):
            tok130 = call("/api/login", {"phone": admin130["phone"],
                                         "password": admin130["password"]})[1]["token"]
            call("/api/company/invoice-details",
                 {"tax_id": "555666777", "address": "عنوان النسخة", "company_phone": "0100"}, tok130)
            cust130 = call("/api/customers", {"company": "عميل النسخة", "name": "اسم",
                                              "phone": "0100000130"}, tok130)[1]["id"]
            quote130 = call("/api/quotes", {"customer_id": cust130, "items": [
                {"description": "بند", "quantity": 2, "unit_price": 300}]}, tok130)[1]["id"]
            invoice130 = call("/api/invoices", {"quote_id": quote130}, tok130)[1]["id"]
            call("/api/payments", {"invoice_id": invoice130, "amount": 150}, tok130)
            report130 = call("/api/reports", {"customer_id": cust130, "equipment": "معدة",
                                              "problem": "عطل", "solution": "حل", "parts": "",
                                              "technician": "فني"}, tok130)[1]["id"]
            photo130 = call("/api/reports/%d/photos" % report130,
                            {"name": "photo130.png", "mime": "image/png",
                             "data": _b64.b64encode(_png130).decode(), "caption": "صورة"},
                            tok130)[1]["file"]
            call("/api/reports/%d/signature" % report130,
                 {"image": "data:image/png;base64," + _b64.b64encode(_sig130).decode()}, tok130)

            status, made130 = call("/api/backups", {}, token=tok130)
            check(".130 النسخة من الشاشة ملف زيب واحد",
                  status == 200 and str(made130.get("name") or "").endswith(".zip"), made130)
            _zip130_path = full / "backups" / made130["name"]
            _manifest130_data, _members130 = _manifest130(_zip130_path)
            check(".130 الزيب فيه البيان والاقرأني والقاعدة",
                  {"manifest.json", "اقرأني.txt", "maintpro.db"} <= set(_members130),
                  sorted(_members130)[:6])
            check(".130 الزيب فيه الصور والتوقيعات",
                  any(name.startswith("visit_photos/") for name in _members130)
                  and any(name.startswith("signatures/") for name in _members130),
                  sorted(_members130))
            _counts130 = _manifest130_data.get("counts") or {}
            check(".130 البيان بيعد الصور والتوقيعات صح",
                  _counts130.get("visit_photos") == 1 and _counts130.get("signatures") == 1,
                  _counts130)
            _mismatch130 = [entry["path"] for entry in _manifest130_data.get("files") or []
                            if entry["path"] not in _members130
                            or _hash130.sha256(_members130[entry["path"]]).hexdigest() != entry["sha256"]]
            check(".130 بصمة كل ملف في البيان مطابقة للبايتات", not _mismatch130, _mismatch130)
            check(".130 الاقرأني بيشرح الاسترجاع بالعربي",
                  "restore-backup.py" in _members130["اقرأني.txt"].decode("utf-8")
                  and "visit_photos" in _members130["اقرأني.txt"].decode("utf-8"))
            status, listed130 = call("/api/backups", token=tok130)
            _row130 = [row for row in listed130.get("items") or []
                       if row.get("name") == made130["name"]]
            check(".130 القائمة بتقول إن النسخة كاملة وبعدد الصور",
                  bool(_row130) and _row130[0].get("kind") == "full"
                  and _row130[0].get("photos") == 1 and not _row130[0].get("legacy"), _row130)
            _photo_before130 = (full / "visit_photos" / photo130).read_bytes()

            # نسخة تالفة (نص الملف) — لازم تترفض والبيانات تفضل زي ما هي
            _broken130 = full / "backups" / "maintpro-backup-20261213-000001.zip"
            _raw130 = _zip130_path.read_bytes()
            _broken130.write_bytes(_raw130[:len(_raw130) // 2])
            status, answer130 = call("/api/backups/restore", {"name": _broken130.name}, tok130)
            check(".130 النسخة التالفة بترجع رسالة واضحة",
                  status == 400 and ("تالف" in str(answer130.get("error") or "")), (status, answer130))
            # نسخة ناقصة (صورة مش موجودة)
            _missing130 = full / "backups" / "maintpro-backup-20261213-000002.zip"
            with _zip130.ZipFile(str(_zip130_path)) as _src130, \
                    _zip130.ZipFile(str(_missing130), "w", _zip130.ZIP_DEFLATED) as _dst130:
                for _item130 in _src130.infolist():
                    if _item130.filename.startswith("visit_photos/"):
                        continue
                    _dst130.writestr(_item130, _src130.read(_item130.filename))
            status, answer130 = call("/api/backups/restore", {"name": _missing130.name}, tok130)
            check(".130 النسخة الناقصة بترجع رسالة واضحة",
                  status == 400 and ("ناقص" in str(answer130.get("error") or "")), (status, answer130))
            # نسخة متغيرة (بايت واحد في الصورة)
            _tampered130 = full / "backups" / "maintpro-backup-20261213-000003.zip"
            with _zip130.ZipFile(str(_zip130_path)) as _src130, \
                    _zip130.ZipFile(str(_tampered130), "w", _zip130.ZIP_DEFLATED) as _dst130:
                for _item130 in _src130.infolist():
                    _data130 = _src130.read(_item130.filename)
                    if _item130.filename.startswith("visit_photos/"):
                        _data130 = _data130[:-3] + b"XYZ"
                    _dst130.writestr(_item130, _data130)
            status, answer130 = call("/api/backups/restore", {"name": _tampered130.name}, tok130)
            check(".130 النسخة المتغيرة بايت واحد بترفض",
                  status == 400 and ("متغيرة" in str(answer130.get("error") or "")
                                     or "ناقص" in str(answer130.get("error") or "")), (status, answer130))
            _alive130 = call("/api/customers", token=tok130)
            status, _photo_after130 = call("/api/photos/" + photo130, token=tok130, raw=True)
            check(".130 الرفض مالمسش البيانات الموجودة",
                  _alive130[0] == 200 and len(_alive130[1].get("items") or []) == 1
                  and status == 200 and _photo_after130 == _photo_before130,
                  (_alive130[0], status))
            check(".130 مفيش نسخة أمان اتكتبت من محاولة مرفوضة",
                  len([p for p in (full / "backups").glob("maintpro-backup-*.zip")
                       if p.name not in (_broken130.name, _missing130.name, _tampered130.name)]) == 1,
                  sorted(p.name for p in (full / "backups").glob("maintpro-backup-*.zip")))

            # نسخة .129 أو أقدم (قاعدة بس) — لازم تفضل قابلة للاسترجاع مع تحذير
            _legacy130 = full / "backups" / "maintpro-2026-12-13-1200.db"
            _shutil.copy2(str(full / "app.db"), str(_legacy130))
            status, answer130 = call("/api/backups/restore", {"name": _legacy130.name}, tok130)
            check(".130 نسخة .129 القديمة بتترجع", status == 200 and answer130.get("ok"), (status, answer130))
            check(".130 القديمة بتحذّر إنها من غير صور وتوقيعات",
                  answer130.get("kind") == "legacy"
                  and "من غير صور" in str(answer130.get("warning") or ""), answer130)
            check(".130 القديمة مالمستش الصور اللي على الجهاز",
                  (full / "visit_photos" / photo130).read_bytes() == _photo_before130)

        # تنصيبة نضيفة تمامًا + الاسترجاع بسكربت الاسترجاع (من غير حساب موجود)
        with tempfile.TemporaryDirectory(prefix="mp130-clean-") as clean:
            clean = Path(clean)
            env_clean130 = dict(os.environ, MAINTPRO_DATA_DIR=str(clean),
                                MAINTPRO_DB=str(clean / "app.db"),
                                MAINTPRO_BACKUP_DIR=str(clean / "backups"),
                                MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                                MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
            _run130 = subprocess.run(
                [sys.executable, str(HERE / "restore-backup.py"), str(_zip130_path),
                 "--data-dir", str(clean), "--yes"],
                capture_output=True, text=True, timeout=120, env=env_clean130)
            check(".130 الاسترجاع على تنصيبة نضيفة نجح", _run130.returncode == 0,
                  (_run130.returncode, (_run130.stdout or "")[-300:], (_run130.stderr or "")[-300:]))
            check(".130 السكربت بيقول رجع كام صورة وتوقيع",
                  "1 صورة" in (_run130.stdout or "") and "1 توقيع" in (_run130.stdout or ""),
                  (_run130.stdout or "")[-300:])
            with _server129(env_clean130, clean / "server.log"):
                status, _me130 = call("/api/login", {"phone": admin130["phone"],
                                                     "password": admin130["password"]})
                check(".130 التنصيبة النضيفة: الحساب رجع", status == 200 and _me130.get("token"), status)
                _tok130 = _me130["token"]
                status, _reports130 = call("/api/reports?customer_id=%d" % cust130, token=_tok130)
                check(".130 التنصيبة النضيفة: تقرير الزيارة رجع",
                      status == 200 and len(_reports130.get("items") or []) == 1, _reports130)
                status, _inv130 = call("/api/invoices", token=_tok130)
                check(".130 التنصيبة النضيفة: الفاتورة والدفعة رجعوا",
                      status == 200 and any((row.get("paid") or 0) == 150
                                            for row in _inv130.get("items") or []), _inv130)
                status, _body130 = call("/api/photos/" + photo130, token=_tok130, raw=True)
                check(".130 التنصيبة النضيفة: الصورة بتتفتح بنفس البايتات",
                      status == 200 and _body130 == _png130, (status, len(_body130) if isinstance(_body130, bytes) else _body130))
                _sig_file130 = clean / "signatures" / ("report_%d.png" % report130)
                check(".130 التنصيبة النضيفة: ملف التوقيع بنفس البايتات",
                      _sig_file130.is_file() and _sig_file130.read_bytes() == _sig130,
                      _sig_file130.is_file())
                _conn130 = _sqlite.connect(str(clean / "app.db"))
                _stored130 = _conn130.execute("SELECT signature_path FROM maintenance_reports "
                                              "WHERE id=?", (report130,)).fetchone()[0]
                _conn130.close()
                check(".130 مسار التوقيع في القاعدة اتظبط على مجلد الجهاز الجديد",
                      _stored130 == str(_sig_file130), (_stored130, str(_sig_file130)))
                status, _signed130 = call("/api/reports/%d/pdf" % report130, token=_tok130, raw=True)
                _plain130 = call("/api/reports", {"customer_id": cust130, "equipment": "بدون توقيع",
                                                  "problem": "عطل", "solution": "حل", "parts": "",
                                                  "technician": "فني"}, _tok130)[1]["id"]
                status2, _unsigned130 = call("/api/reports/%d/pdf" % _plain130, token=_tok130, raw=True)
                check(".130 تقرير الزيارة بيتولد PDF بعد الاسترجاع",
                      status == 200 and _signed130[:4] == b"%PDF" and status2 == 200, status)
                check(".130 التوقيع فعلًا جوه الـPDF (أكبر من تقرير من غيره)",
                      len(_signed130) > len(_unsigned130) + 1000,
                      (len(_signed130), len(_unsigned130)))
except Exception as _exc130:
    import traceback as _tb130
    _tb130.print_exc()
    check(".130 النسخة الكاملة", False, _exc130)

# حجم النسخة لبيانات فيها ٥٠ صورة
section(".130 حجم النسخة")
try:
    with tempfile.TemporaryDirectory(prefix="mp130-size-") as size_dir:
        size_dir = Path(size_dir)
        env_size = dict(os.environ, MAINTPRO_DATA_DIR=str(size_dir),
                        MAINTPRO_DB=str(size_dir / "app.db"),
                        MAINTPRO_BACKUP_DIR=str(size_dir / "backups"),
                        MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                        MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        _setup_126(env_size, {"company": "شركة الحجم", "name": "مسؤول",
                              "phone": "+201555263002", "password": "FixturePass130!"})
        try:
            import io as _io130
            from PIL import Image as _Image130
            _photo_bytes130 = _io130.BytesIO()
            _Image130.frombytes("RGB", (1200, 900), os.urandom(1200 * 900 * 3)).save(
                _photo_bytes130, "JPEG", quality=85)
            _one130 = _photo_bytes130.getvalue()
        except ImportError:
            # من غير Pillow: بايتات مضغوطة سلفًا (زي JPEG) عشان قياس الضغط يبقى واقعي
            _one130 = os.urandom(260000)
        _photos130 = size_dir / "visit_photos"
        _photos130.mkdir(parents=True, exist_ok=True)
        for _i in range(50):
            (_photos130 / ("r1-%04d.jpg" % _i)).write_bytes(_one130)
        _sig_dir130 = size_dir / "signatures"
        _sig_dir130.mkdir(parents=True, exist_ok=True)
        (_sig_dir130 / "report_1.png").write_bytes(_png129(300, 120))
        _db_bytes130 = (size_dir / "app.db").stat().st_size
        _photos_bytes130 = sum(p.stat().st_size for p in _photos130.iterdir())
        import pro as _pro130
        _backup130, _err130 = _pro130.make_full_backup(
            size_dir / "app.db", keep=5, build="2026-12-12.130",
            photo_dir=_photos130, signature_dir=_sig_dir130)
        check(".130 نسخة ٥٠ صورة اتعملت", bool(_backup130) and not _err130, _err130)
        _zip_size130 = _backup130.stat().st_size if _backup130 else 0
        print("      حجم: قاعدة %.1f ميجا · ٥٠ صورة %.1f ميجا (%.0f كيلو للصورة) · الزيب %.1f ميجا"
              % (_db_bytes130 / 1048576.0, _photos_bytes130 / 1048576.0,
                 _one130 and len(_one130) / 1024.0, _zip_size130 / 1048576.0))
        check(".130 الزيب أصغر من المجموع الخام (فيه ضغط)",
              _zip_size130 < _db_bytes130 + _photos_bytes130,
              (_zip_size130, _db_bytes130 + _photos_bytes130))
        check(".130 الصور نفسها مش بتضغط (JPEG) — الزيب قريب من حجمها",
              _zip_size130 >= int(_photos_bytes130 * 0.95), (_zip_size130, _photos_bytes130))
        _manifest130_size, _members130_size = _manifest130(_backup130)
        check(".130 الـ٥٠ صورة كلهم جوه الزيب",
              len([n for n in _members130_size if n.startswith("visit_photos/")]) == 50,
              len(_members130_size))
except Exception as _exc130b:
    check(".130 حجم النسخة", False, _exc130b)

# ٢٠ اتصال متزامن بعد رفع الطابور
section(".130 ٢٠ اتصال متزامن")
try:
    with tempfile.TemporaryDirectory(prefix="mp130-conc-") as conc130:
        conc130 = Path(conc130)
        env_conc130 = dict(os.environ, MAINTPRO_DATA_DIR=str(conc130),
                           MAINTPRO_DB=str(conc130 / "app.db"),
                           MAINTPRO_BACKUP_DIR=str(conc130 / "backups"),
                           MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                           MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        admin130c = {"company": "شركة الزحمة", "name": "مسؤول",
                     "phone": "+201555263003", "password": "FixturePass130!"}
        _setup_126(env_conc130, admin130c)
        with _server129(env_conc130, conc130 / "server.log"):
            _tok130c = call("/api/login", {"phone": admin130c["phone"],
                                           "password": admin130c["password"]})[1]["token"]
            _cust130c = call("/api/customers", {"company": "عميل", "name": "اسم",
                                                "phone": "0100000131"}, _tok130c)[1]["id"]
            _results130 = []
            _lock130 = _threading.Lock()
            _barrier130 = _threading.Barrier(20)

            def _worker130(n):
                try:
                    _barrier130.wait(timeout=30)
                    status, body = _call129("/api/customers", {"company": "عميل %d" % n,
                                                              "name": "اسم %d" % n,
                                                              "phone": "01000002%02d" % n}, _tok130c)
                except Exception as exc:
                    status, body = -1, str(exc)[:120]
                with _lock130:
                    _results130.append((n, status))

            _threads130 = [_threading.Thread(target=_worker130, args=(n,)) for n in range(20)]
            for _t130 in _threads130:
                _t130.start()
            for _t130 in _threads130:
                _t130.join(timeout=60)
            _bad130 = [row for row in _results130 if row[1] != 200]
            check(".130 ٢٠ اتصال متزامن كلهم نجحوا", len(_results130) == 20 and not _bad130,
                  _bad130[:5])
            status, _all130 = call("/api/customers", token=_tok130c)
            check(".130 مفيش عميل ضاع تحت الزحمة",
                  status == 200 and len(_all130.get("items") or []) == 21,
                  len(_all130.get("items") or []))
except Exception as _exc130c:
    check(".130 اختبار التزامن", False, _exc130c)


# ---------------- .131 نسخة كل شركة لوحدها ----------------
section(".131 نسخة كل شركة لوحدها + استرجاع محدود بمساحة الجلسة")
import pro13 as _pro13

check(".131 ثوابت الاحتفاظ: ٧ نسخ و٣٠٠ ميجا",
      _pro13.TENANT_KEEP == 7 and _pro13.TENANT_MAX_BYTES == 300 * 1024 * 1024,
      (_pro13.TENANT_KEEP, _pro13.TENANT_MAX_BYTES))
_APP131 = (HERE / "api_server.py").read_text(encoding="utf-8")
_PAGE131 = (HERE / "index.html").read_text(encoding="utf-8")
check(".131 راوتات الشركة بأسماء إنجليزي",
      '"/api/tenant-backups"' in _APP131 and '"/api/tenant-backups/restore"' in _APP131
      and '"/api/tenant-backups/upload"' in _APP131)
check(".131 الشاشة فيها النسخة الكاملة وإجمالي المساحة والاحتفاظ",
      'id="tbNow"' in _PAGE131 and 'id="tbUpload"' in _PAGE131
      and "tbSpace" in _PAGE131 and "٧ نسخ كحد أقصى" in _PAGE131)
check(".131 BUILD = 2026-12-12.131", m.BUILD == "2026-12-12.131", m.BUILD)
check(".131 سكيما ٢ وفيها tenant_uid",
      m.SCHEMA_VERSION == 2 and "tenant_uid" in (HERE / "MaintPro_Arabic.py").read_text(encoding="utf-8"))
check(".131 START-HERE بيقول إصدار البيلد", m.BUILD in (HERE / "START-HERE.md").read_text(encoding="utf-8"))
try:
    import pro6 as _pro6_131
    check(".131 أحدث سطر في CHANGELOG = البيلد الحالي", _pro6_131.CHANGELOG[0][0] == m.BUILD,
          _pro6_131.CHANGELOG[0][0])
except Exception as _exc131a:
    check(".131 CHANGELOG", False, _exc131a)


TENANT_TABLES131 = ("customers", "maintenance_reports", "quote_headers", "quote_items",
                    "invoices", "invoice_payments", "expenses", "parts", "settings",
                    "audit_log", "consultations", "contracts", "share_links", "visit_photos",
                    "quotes", "error_log", "notify_queue")


def _dump_tenant131(db_path, tenant_id):
    conn = _sqlite.connect(str(db_path))
    try:
        return {table: conn.execute("SELECT * FROM %s WHERE tenant_id=? ORDER BY rowid" % table,
                                    (int(tenant_id),)).fetchall() for table in TENANT_TABLES131}
    finally:
        conn.close()


def _one131(db_path, sql, params=()):
    conn = _sqlite.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def _manifest131(zip_path):
    with _zip130.ZipFile(str(zip_path)) as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        members = {name: archive.read(name) for name in archive.namelist()}
    return manifest, members


def _rewrite_zip131(source, target, mutate=None, rehash=False):
    """يعيد كتابة الزيب بعد تعديل قاعدته جواه (وممكن يعيد حساب البصمات)."""
    work = Path(tempfile.mkdtemp(prefix="mp131-tamper-"))
    with _zip130.ZipFile(str(source)) as archive:
        names = archive.namelist()
        for name in names:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(archive.read(name))
    if mutate is not None:
        conn = _sqlite.connect(str(work / "maintpro.db"))
        mutate(conn)
        conn.commit()
        conn.close()
    if rehash:
        manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        for entry in manifest.get("files") or []:
            path = work / entry["path"]
            entry["size"] = path.stat().st_size
            entry["sha256"] = _hash130.sha256(path.read_bytes()).hexdigest()
        (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False),
                                            encoding="utf-8")
    with _zip130.ZipFile(str(target), "w", _zip130.ZIP_DEFLATED) as archive:
        for name in names:
            archive.write(str(work / name), name)
    return target


try:
    with tempfile.TemporaryDirectory(prefix="mp131-") as root131dir:
        root131 = Path(root131dir)
        env131 = dict(os.environ, MAINTPRO_DATA_DIR=str(root131),
                      MAINTPRO_DB=str(root131 / "app.db"),
                      MAINTPRO_BACKUP_DIR=str(root131 / "backups"), MAINTPRO_DEMO="0",
                      MAINTPRO_PLATFORM_ADMIN_IDS="", MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
        admin131 = {"company": "شركة المنصة", "name": "مسؤول المنصة",
                    "phone": "+201555271001", "password": "FixturePass131!"}
        _setup_126(env131, admin131)
        _png_a131 = _png129(120, 90, (180, 40, 40))
        _png_b131 = _png129(100, 80, (30, 120, 60))
        _sig_a131 = _png129(240, 120, (20, 60, 120))
        with _server129(env131, root131 / "server.log"):
            tok_admin131 = call("/api/login", {"phone": admin131["phone"],
                                               "password": admin131["password"]})[1]["token"]
            reg_a131 = call("/api/register", {"company": "شركة أ", "name": "صاحب أ",
                                              "phone": "01555271002",
                                              "password": "FixturePass131!"})[1]
            reg_b131 = call("/api/register", {"company": "شركة ب", "name": "صاحب ب",
                                              "phone": "01555271003",
                                              "password": "FixturePass131!"})[1]
            tok_a131, tok_b131 = reg_a131["token"], reg_b131["token"]
            ws_a131, ws_b131 = reg_a131["workspace_id"], reg_b131["workspace_id"]

            def _seed131(token, tag, photo_bytes, sig_bytes):
                call("/api/company/invoice-details",
                     {"tax_id": "111222333", "address": "عنوان " + tag,
                      "company_phone": "0100"}, token)
                cust = call("/api/customers", {"company": "عميل " + tag, "name": "اسم " + tag,
                                               "phone": "010000" + ("11" if tag == "أ" else "22")},
                            token)[1]["id"]
                quote = call("/api/quotes", {"customer_id": cust, "items": [
                    {"description": "بند " + tag, "quantity": 2, "unit_price": 300}]}, token)[1]["id"]
                invoice = call("/api/invoices", {"quote_id": quote}, token)[1]["id"]
                call("/api/payments", {"invoice_id": invoice, "amount": 150}, token)
                report = call("/api/reports", {"customer_id": cust, "equipment": "معدة " + tag,
                                               "problem": "عطل", "solution": "حل", "parts": "",
                                               "technician": "فني"}, token)[1]["id"]
                photo = call("/api/reports/%d/photos" % report,
                             {"name": "p.png", "mime": "image/png",
                              "data": _b64.b64encode(photo_bytes).decode(),
                              "caption": "صورة " + tag}, token)[1]["file"]
                call("/api/reports/%d/signature" % report,
                     {"image": "data:image/png;base64," + _b64.b64encode(sig_bytes).decode()},
                     token)
                return {"customer": cust, "quote": quote, "invoice": invoice,
                        "report": report, "photo": photo}

            a131 = _seed131(tok_a131, "أ", _png_a131, _sig_a131)
            b131 = _seed131(tok_b131, "ب", _png_b131, _sig_a131)

            status, raw_a131 = call("/api/tenant-backups", {}, token=tok_a131, raw=True)
            zip_a131 = root131 / "tenant-a.zip"
            if isinstance(raw_a131, bytes):
                zip_a131.write_bytes(raw_a131)
            check(".131 نسخة الشركة من الشاشة ملف زيب", status == 200 and raw_a131[:2] == b"PK",
                  status)
            manifest_a131, members_a131 = _manifest131(zip_a131)
            check(".131 البيان: نسخة شركة واحدة بصيغة 3",
                  manifest_a131.get("format") == "maintpro-backup/3"
                  and manifest_a131.get("scope") == "tenant", manifest_a131.get("format"))
            check(".131 البيان فيه رقم الشركة ومعرّفها واسمها",
                  (manifest_a131.get("tenant") or {}).get("id") == ws_a131
                  and len((manifest_a131.get("tenant") or {}).get("uid") or "") >= 8
                  and (manifest_a131.get("tenant") or {}).get("name") == "شركة أ",
                  manifest_a131.get("tenant"))
            check(".131 الزيب فيه القاعدة والاقرأني والصور والتوقيعات",
                  {"manifest.json", "اقرأني.txt", "maintpro.db"} <= set(members_a131)
                  and any(name.startswith("visit_photos/") for name in members_a131)
                  and any(name.startswith("signatures/") for name in members_a131),
                  sorted(members_a131))
            check(".131 بصمة كل ملف في البيان مطابقة للبايتات",
                  not [entry for entry in manifest_a131["files"]
                       if _hash130.sha256(members_a131[entry["path"]]).hexdigest()
                       != entry["sha256"]])
            _readme131 = members_a131["اقرأني.txt"].decode("utf-8")
            check(".131 الاقرأني بيقول شركة واحدة + حسابات + ملف سري",
                  "شركة واحدة" in _readme131 and "حسابات" in _readme131
                  and "سري" in _readme131, _readme131[:200])
            _inner131 = Path(tempfile.mkdtemp(prefix="mp131-inner-")) / "inner.db"
            _inner131.write_bytes(members_a131["maintpro.db"])
            check(".131 القاعدة اللي جوه الزيب مفيهاش أي صف لشركة تانية",
                  all(_one131(_inner131, "SELECT COUNT(*) FROM %s WHERE tenant_id<>?" % table,
                              (ws_a131,)) == 0 for table in TENANT_TABLES131))
            check(".131 الزيب فيه مساحة عمل واحدة وحساباتها بس",
                  _one131(_inner131, "SELECT COUNT(*) FROM workspaces") == 1
                  and _one131(_inner131, "SELECT COUNT(*) FROM workspaces WHERE id=?",
                              (ws_a131,)) == 1
                  and _one131(_inner131, "SELECT COUNT(*) FROM workspace_members "
                                         "WHERE workspace_id<>?", (ws_a131,)) == 0)
            check(".131 الزيب مفيهوش اشتراكات ولا جلسات ولا مسؤولين منصة",
                  _one131(_inner131, "SELECT COUNT(*) FROM subscriptions") == 0
                  and _one131(_inner131, "SELECT COUNT(*) FROM app_sessions") == 0
                  and _one131(_inner131, "SELECT COUNT(*) FROM platform_admins") == 0)

            status, listed131 = call("/api/tenant-backups", token=tok_a131)
            check(".131 القائمة بتعرض النسخة وإجمالي المساحة وحدود الاحتفاظ",
                  status == 200 and listed131.get("count") == 1
                  and listed131.get("total_bytes") == zip_a131.stat().st_size
                  and listed131.get("keep") == 7 and listed131.get("max_mb") == 300,
                  (listed131.get("count"), listed131.get("total_bytes")))
            check(".131 شركة ب مش شايفة نسخ شركة أ",
                  call("/api/tenant-backups", token=tok_b131)[1].get("count") == 0)
            _staff_con131 = _sqlite.connect(str(root131 / "app.db"))
            _staff_con131.execute("INSERT INTO workspace_members(workspace_id,telegram_user_id,"
                                  "role,joined_at,name,phone,password_hash,status) "
                                  "VALUES(?,?,'member',?,'موظف أ','01555271999',?,'active')",
                                  (ws_a131, -900, "2026-12-13 10:00:00",
                                   m.hash_password("StaffPass131!")))
            _staff_con131.commit()
            _staff_con131.close()
            staff_tok131 = call("/api/login", {"phone": "01555271999",
                                               "password": "StaffPass131!"})[1].get("token")
            check(".131 الموظف ممنوع من نسخة الشركة واسترجاعها",
                  call("/api/tenant-backups", {}, token=staff_tok131)[0] == 403
                  and call("/api/tenant-backups", token=staff_tok131)[0] == 403
                  and call("/api/tenant-backups/restore", {"name": "x.zip"},
                           staff_tok131)[0] == 403)

            # استرجاع في نفس التنصيبة: أ بترجع لحالة النسخة، وب تفضل زي ما هي بالحرف
            call("/api/customers", {"company": "عميل زيادة", "name": "زيادة",
                                    "phone": "0100009999"}, tok_a131)
            _b_before131 = _dump_tenant131(root131 / "app.db", ws_b131)
            _b_photo131 = (root131 / "visit_photos" / b131["photo"]).read_bytes()
            backup_name131 = listed131["items"][0]["name"]
            status, restored131 = call("/api/tenant-backups/restore",
                                       {"name": backup_name131}, tok_a131)
            check(".131 استرجاع نسخة الشركة من الشاشة نجح",
                  status == 200 and restored131.get("ok") and restored131.get("photos") == 1,
                  (status, restored131))
            check(".131 بيانات شركة ب زي ما هي بالحرف بعد استرجاع أ",
                  _dump_tenant131(root131 / "app.db", ws_b131) == _b_before131)
            check(".131 صور شركة ب زي ما هي",
                  (root131 / "visit_photos" / b131["photo"]).read_bytes() == _b_photo131)
            status, after_a131 = call("/api/customers", token=tok_a131)
            check(".131 شركة أ رجعت لحالة النسخة (العميل الزيادة اتشال)",
                  status == 200 and len(after_a131.get("items") or []) == 1
                  and after_a131["items"][0]["company"] == "عميل أ", after_a131.get("items"))
            check(".131 نسخة أمان اتعملت قبل الاسترجاع",
                  bool(restored131.get("safety_copy"))
                  and bool(list((root131 / "backups").glob("tenants/*/safety/*.zip"))))
            check(".131 الجلسة فضلت شغالة بعد الاسترجاع (صاحب الشركة)", not restored131.get("reauth"))

            # محاولات التعديل: كلها تترفض ومايلمسش حاجة
            folder_a131 = next((root131 / "backups" / "tenants").rglob(backup_name131)).parent

            def _lie_tenant131(conn):
                for table in TENANT_TABLES131:
                    conn.execute("UPDATE %s SET tenant_id=?" % table, (ws_b131,))
                conn.execute("UPDATE workspaces SET id=?", (ws_b131,))
                conn.execute("UPDATE workspace_members SET workspace_id=?", (ws_b131,))

            _rewrite_zip131(zip_a131, folder_a131 / "maintpro-tenant-20260101-0001.zip",
                            mutate=_lie_tenant131)
            status, answer131 = call("/api/tenant-backups/restore",
                                     {"name": "maintpro-tenant-20260101-0001.zip"}, tok_a131)
            check(".131 نسخة متعدلة (tenant_id متغير) بترفض برسالة واضحة",
                  status == 400 and ("متغير" in str(answer131.get("error"))
                                     or "ناقص" in str(answer131.get("error"))), (status, answer131))

            _rewrite_zip131(zip_a131, folder_a131 / "maintpro-tenant-20260101-0002.zip",
                            mutate=lambda conn: conn.execute(
                                "UPDATE customers SET company='شركة ب'"), rehash=True)
            status, answer131 = call("/api/tenant-backups/restore",
                                     {"name": "maintpro-tenant-20260101-0002.zip"}, tok_a131)
            check(".131 نسخة معدّلة وبصماتها معاد حسابها بترفض (بصمة المحتوى)",
                  status == 400 and "بصمة المحتوى" in str(answer131.get("error")),
                  (status, answer131))

            _rewrite_zip131(zip_a131, folder_a131 / "maintpro-tenant-20260101-0003.zip",
                            mutate=_lie_tenant131, rehash=True)
            status, answer131 = call("/api/tenant-backups/restore",
                                     {"name": "maintpro-tenant-20260101-0003.zip"}, tok_a131)
            check(".131 زيب بيدّعي إنه شركة تانية بترفض",
                  status == 400 and ("شركة واحدة" in str(answer131.get("error"))
                                     or "أكتر من شركة" in str(answer131.get("error"))),
                  (status, answer131))

            status, full131 = call("/api/backups", {}, token=tok_admin131)
            check(".131 مسؤول المنصة بيعمل النسخة الكاملة زي .130",
                  status == 200 and str(full131.get("name") or "").endswith(".zip"),
                  (status, full131))
            _shutil.copy2(str(root131 / "backups" / full131["name"]),
                             str(folder_a131 / "maintpro-tenant-20260101-0004.zip"))
            status, answer131 = call("/api/tenant-backups/restore",
                                     {"name": "maintpro-tenant-20260101-0004.zip"}, tok_a131)
            check(".131 نسخة كل الشركات بترفض من شاشة الشركة",
                  status == 400 and "نسخة كاملة للمنظومة" in str(answer131.get("error")),
                  (status, answer131))

            check(".131 كل محاولات الرفض مالمستش بيانات أ ولا ب",
                  _dump_tenant131(root131 / "app.db", ws_b131) == _b_before131
                  and len(call("/api/customers", token=tok_a131)[1].get("items") or []) == 1)
            check(".131 محاولة استرجاع نسخة مش موجودة 404",
                  call("/api/tenant-backups/restore", {"name": "nope.zip"}, tok_a131)[0] == 400)

            # الاحتفاظ: ٨ نسخ ← ٧، والأقدم بيتشال
            for _name in ("maintpro-tenant-20260101-0001.zip", "maintpro-tenant-20260101-0002.zip",
                          "maintpro-tenant-20260101-0003.zip", "maintpro-tenant-20260101-0004.zip"):
                try:
                    (folder_a131 / _name).unlink()
                except OSError:
                    pass
            for _ in range(7):
                call("/api/tenant-backups", {}, token=tok_a131, raw=True)
            status, listed131b = call("/api/tenant-backups", token=tok_a131)
            names131 = [row["name"] for row in listed131b.get("items") or []]
            check(".131 ٨ نسخ ← ٧ بس والأقدم اتشال",
                  len(names131) == 7 and backup_name131 not in names131, names131)
            check(".131 القائمة بتقول إجمالي المساحة بعد التنضيف",
                  listed131b.get("total_bytes") == sum(
                      (folder_a131 / name).stat().st_size for name in names131))

            # تصدير/استيراد JSON القديم لسه شغال
            status, js131 = call("/api/backup/workspace", token=tok_a131, raw=True)
            check(".131 تصدير JSON القديم لسه شغال",
                  status == 200 and b'"workspace-backup"' in js131, status)
            status, imp131 = call("/api/import", {"payload": json.loads(js131.decode()),
                                                 "mode": "merge"}, tok_a131)
            check(".131 استيراد JSON القديم لسه شغال", status == 200, (status, imp131))

        # الاسترجاع على تنصيبة نضيفة بسكربت الاسترجاع: أ كاملة، ب مش موجودة خالص
        with tempfile.TemporaryDirectory(prefix="mp131-clean-") as clean131dir:
            clean131 = Path(clean131dir)
            env_clean131 = dict(os.environ, MAINTPRO_DATA_DIR=str(clean131),
                                MAINTPRO_DB=str(clean131 / "app.db"),
                                MAINTPRO_BACKUP_DIR=str(clean131 / "backups"),
                                MAINTPRO_DEMO="0", MAINTPRO_PLATFORM_ADMIN_IDS="",
                                MAINTPRO_WA_PHONE="", MAINTPRO_WA_KEY="")
            _run131 = subprocess.run(
                [sys.executable, str(HERE / "restore-backup.py"), str(zip_a131),
                 "--data-dir", str(clean131), "--yes"],
                capture_output=True, text=True, timeout=180, env=env_clean131)
            check(".131 الاسترجاع على تنصيبة نضيفة نجح", _run131.returncode == 0,
                  (_run131.returncode, (_run131.stdout or "")[-300:],
                   (_run131.stderr or "")[-300:]))
            check(".131 السكربت بيقول اسم الشركة والعدد",
                  "شركة أ" in (_run131.stdout or "") and "صورة" in (_run131.stdout or ""),
                  (_run131.stdout or "")[-300:])
            with _server129(env_clean131, clean131 / "server.log"):
                status, me131 = call("/api/login", {"phone": "01555271002",
                                                    "password": "FixturePass131!"})
                check(".131 التنصيبة النضيفة: حساب شركة أ رجع", status == 200 and me131.get("token"),
                      status)
                tok_clean131 = me131.get("token")
                status, cust_clean131 = call("/api/customers", token=tok_clean131)
                check(".131 التنصيبة النضيفة: عملاء شركة أ رجعوا",
                      status == 200 and len(cust_clean131.get("items") or []) == 1
                      and cust_clean131["items"][0]["company"] == "عميل أ", cust_clean131)
                status, inv_clean131 = call("/api/invoices", token=tok_clean131)
                check(".131 التنصيبة النضيفة: الفاتورة والدفعة رجعوا",
                      status == 200 and any((row.get("paid") or 0) == 150
                                            for row in inv_clean131.get("items") or []),
                      inv_clean131)
                status, photo_clean131 = call("/api/photos/" + a131["photo"],
                                              token=tok_clean131, raw=True)
                check(".131 التنصيبة النضيفة: الصورة بنفس البايتات",
                      status == 200 and photo_clean131 == _png_a131, status)
                _sig_file131 = clean131 / "signatures" / ("report_%d.png" % a131["report"])
                check(".131 التنصيبة النضيفة: التوقيع بنفس البايتات",
                      _sig_file131.is_file() and _sig_file131.read_bytes() == _sig_a131)
                status, _pdf131 = call("/api/reports/%d/pdf" % a131["report"],
                                       token=tok_clean131, raw=True)
                check(".131 التنصيبة النضيفة: تقرير الزيارة بيطلع PDF",
                      status == 200 and _pdf131[:4] == b"%PDF", status)
                check(".131 التنصيبة النضيفة: شركة ب مش موجودة خالص",
                      _one131(clean131 / "app.db", "SELECT COUNT(*) FROM workspaces") == 1
                      and _one131(clean131 / "app.db", "SELECT COUNT(*) FROM customers "
                                                       "WHERE company LIKE '%عميل ب%'") == 0
                      and _one131(clean131 / "app.db", "SELECT COUNT(*) FROM workspace_members "
                                                       "WHERE phone=?", ("01555271003",)) == 0
                      and _one131(clean131 / "app.db", "SELECT COUNT(*) FROM workspaces "
                                                       "WHERE name=?", ("شركة ب",)) == 0)

        # رفع ملف نسخة من الشاشة (فلاشة/جهاز جديد) + مساحة تانية خالص
        with tempfile.TemporaryDirectory(prefix="mp131-up-") as up131dir:
            up131 = Path(up131dir)
            env_up131 = dict(os.environ, MAINTPRO_DATA_DIR=str(up131),
                             MAINTPRO_DB=str(up131 / "app.db"),
                             MAINTPRO_BACKUP_DIR=str(up131 / "backups"), MAINTPRO_DEMO="0",
                             MAINTPRO_PLATFORM_ADMIN_IDS="", MAINTPRO_WA_PHONE="",
                             MAINTPRO_WA_KEY="")
            with _server129(env_up131, up131 / "server.log"):
                reg_c131 = call("/api/register", {"company": "شركة ج", "name": "صاحب ج",
                                                  "phone": "01555271004",
                                                  "password": "FixturePass131!"})[1]
                tok_c131 = reg_c131["token"]
                ws_c131 = reg_c131["workspace_id"]
                call("/api/customers", {"company": "عميل ج", "name": "اسم ج",
                                        "phone": "01000033"}, tok_c131)
                _request131 = urllib.request.Request(
                    BASE + "/api/tenant-backups/upload", method="POST",
                    data=zip_a131.read_bytes())
                _request131.add_header("Content-Type", "application/zip")
                _request131.add_header("Authorization", "Bearer " + tok_c131)
                try:
                    with urllib.request.urlopen(_request131, timeout=120) as response:
                        _up_status131 = response.status
                        _up_body131 = json.loads(response.read().decode())
                except urllib.error.HTTPError as error:
                    _up_status131 = error.code
                    _up_body131 = json.loads(error.read().decode() or "{}")
                check(".131 رفع ملف نسخة شركة من الشاشة بيسترجع جوّه مساحة الجلسة",
                      _up_status131 == 200 and _up_body131.get("ok")
                      and _up_body131.get("photos") == 1, (_up_status131, _up_body131))
                check(".131 النسخة من تنصيبة تانية بتطلع تحذير واضح",
                      "تنصيبة تانية" in str(_up_body131.get("warning") or ""), _up_body131)
                check(".131 الاسترجاع مالمسش صفوف الشركة اللي برّه الجلسة",
                      _one131(up131 / "app.db", "SELECT COUNT(*) FROM workspaces") == 2
                      and _one131(up131 / "app.db", "SELECT COUNT(*) FROM customers "
                                                    "WHERE company='عميل أ'") == 1
                      and _one131(up131 / "app.db", "SELECT COUNT(*) FROM customers "
                                                    "WHERE company='عميل ج'") == 0,
                      _one131(up131 / "app.db", "SELECT COUNT(*) FROM customers"))
except Exception as _exc131:
    import traceback as _tb131
    _tb131.print_exc()
    check(".131 نسخة كل شركة لوحدها", False, _exc131)

# احتفاظ بالمساحة: أقدم نسخة بتتشال لحد ما ينزل تحت الحد
try:
    _space131 = Path(tempfile.mkdtemp(prefix="mp131-space-"))
    for _i in range(5):
        (_space131 / ("maintpro-tenant-2026010%d-0001.zip" % _i)).write_bytes(b"x" * 1048576)
    _removed131 = _pro13.prune_tenant_backups(_space131, keep=7, max_bytes=3 * 1048576)
    _left131 = sorted(path.name for path in _space131.glob("*.zip"))
    check(".131 حد المساحة: الأقدم بيتشال لحد ما ينزل تحت الحد",
          len(_left131) == 3 and len(_removed131) == 2
          and _left131[-1] == "maintpro-tenant-20260104-0001.zip", (_left131, _removed131))
except Exception as _exc131b:
    check(".131 حد المساحة", False, _exc131b)

# ---------------- الخلاصة ----------------
total = len(results)
failed = [name for name, ok in results if not ok]
print("\n" + "=" * 46)
print("إجمالي الفحوصات: %d | نجح: %d | فشل: %d" % (total, total - len(failed), len(failed)))
if failed:
    print("اللي فشل:")
    for name in failed:
        print("  - " + name)
    sys.exit(1)
print("النتيجة: كل حاجة شغالة")
