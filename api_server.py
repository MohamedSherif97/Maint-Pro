# -*- coding: utf-8 -*-
"""خادم واجهة MaintPro (API + صفحة واحدة). بدون أي مكتبات خارجية.

بيشتغل جنب البوت على نفس قاعدة البيانات.
    python3 api_server.py            # البورت 8080 افتراضيًا
    MAINTPRO_APP_PORT=9000 python3 api_server.py
"""
import base64
import gzip
import json
import os
import traceback
import urllib.parse
from decimal import Decimal
from html import escape
import secrets
import struct
import sys
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent


def demo_enabled():
    """الديمو مفتوح بس لما MAINTPRO_DEMO يساوي 1 — نفس المتغيّر اللي بيقفل /api/demo."""
    return os.getenv("MAINTPRO_DEMO", "0") in ("1", "true", "yes", "on")

SUSPENDED_MSG = "حسابك موقوف. كلّم صاحب الشغل عشان يرجّعه."


class PayloadTooLarge(Exception):
    """الطلب أكبر من السقف المسموح — بيترد عليه 413 بدل ما نقرا ميجابايتات في الرام."""

    def __init__(self, length=0):
        super().__init__("payload too large: %s" % length)
        self.length = length


class SuspendedAccount(Exception):
    """الحساب موقوف — أي طلب بيترفض برسالة واضحة."""
sys.path.insert(0, str(HERE))

def _load_core():
    """نحمّل ملف البرنامج الأساسي مهما كان اسمه (مسافات، نسخة، إلخ)."""
    main_module = sys.modules.get("__main__")
    if main_module is not None and hasattr(main_module, "workspace_plan") and hasattr(main_module, "db"):
        return main_module
    import importlib
    import importlib.util
    for name in ("MaintPro_Arabic", "MaintPro_Arabic_v2", "Maint Pro Arabic", "MaintPro Arabic"):
        try:
            module = importlib.import_module(name)
        except Exception:
            continue
        if hasattr(module, "workspace_plan") and hasattr(module, "db"):
            return module
    for path in sorted(HERE.glob("*.py")):
        if path.name in ("api_server.py", "test_all.py"):
            continue
        try:
            if "def workspace_plan" not in path.read_text(encoding="utf-8", errors="replace"):
                continue
            spec = importlib.util.spec_from_file_location("maintpro_core_auto", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception:
            continue
        if hasattr(module, "workspace_plan") and hasattr(module, "db"):
            print("استخدمت ملف البرنامج:", path.name)
            return module
    raise SystemExit(
        "مش لاقي ملف البرنامج الأساسي جنب api_server.py.\n"
        "لازم ملف البرنامج (MaintPro_Arabic.py) يكون في نفس الفولدر."
    )


bot = _load_core()
import pro as pro_features
import pro2 as pro2_features
import pro3 as pro3_features
import pro4 as pro4_features
import pro5 as pro5_features
import pro6 as pro6_features
import pro7 as pro7_features
import pro8 as pro8_features
import pro9 as pro9_features
import pro10 as pro10_features
import pro11 as pro11_features
import pro12 as pro12_features
import pro13 as pro13_features

PORT = int(os.getenv("MAINTPRO_APP_PORT", "8080"))
INDEX = HERE / "index.html"
SESSION_DAYS = int(os.getenv("MAINTPRO_APP_SESSION_DAYS", "90"))


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def run_due_recurring(workspace_id, user_id=None):
    """يولّد فاتورة ضريبية حقيقية لكل قالب مستحق، مرة واحدة لكل دورة."""
    made = []
    token_ws = bot.CURRENT_TENANT.set(int(workspace_id))
    try:
        with bot.db() as conn:
            if bot.missing_invoice_profile(conn, workspace_id):
                return made
            due = pro7_features.due_recurring(conn, int(workspace_id))
        for item in due:
            period = str(item.get("next_date") or "")[:10]
            with bot.db() as conn:
                run_id = pro7_features.claim_period(conn, item["id"], int(workspace_id), period)
            if not run_id:
                continue
            with bot.db() as conn:
                claim = pro7_features.claim_due(conn, item["id"], int(workspace_id), period)
            if not claim:
                with bot.db() as conn:
                    pro7_features.drop_period(conn, run_id)
                continue
            quote_items = [{"description": row["description"],
                            "quantity": Decimal(str(row["quantity"])),
                            "unit_price": Decimal(str(row["unit_price"]))}
                           for row in item["items"]]
            try:
                quote_id, total = bot.save_quote(item["customer_id"], quote_items, period)
                invoice_id, message = bot.create_invoice_from_quote(quote_id, user_id or 0)
                if not invoice_id:
                    raise RuntimeError(message or "invoice not created")
                with bot.db() as conn:
                    pro7_features.attach_invoice(conn, run_id, invoice_id)
                    try:
                        conn.execute("UPDATE quote_headers SET source='recurring' WHERE id=? AND tenant_id=?",
                                     (int(quote_id), int(workspace_id)))
                        conn.commit()
                    except Exception:
                        pass
                    pro_features.log(conn, int(workspace_id), user_id or 0,
                                     "recurring_invoice", "invoice", invoice_id)
            except Exception as exc:
                traceback.print_exc()
                with bot.db() as conn:
                    pro7_features.release_claim(conn, item["id"], int(workspace_id),
                                                claim["previous"])
                    pro7_features.drop_period(conn, run_id)
                made.append({"recurring_id": item["id"], "error": str(exc)})
                continue
            made.append({"recurring_id": item["id"], "title": item["title"],
                         "invoice_id": invoice_id, "total": float(total),
                         "next_date": claim["next_date"], "period": period})
    finally:
        try:
            bot.CURRENT_TENANT.reset(token_ws)
        except Exception:
            pass
    return made


def _recurring_worker():
    """خيط خلفي: كل MAINTPRO_RECURRING_MINUTES دقيقة بيشغّل المتكررة لكل الشركات."""
    interval = int(os.getenv("MAINTPRO_RECURRING_MINUTES", "15") or 15)
    time.sleep(20)
    while True:
        try:
            with bot.db() as conn:
                workspaces = pro7_features.due_recurring_all(conn)
            for ws in workspaces:
                try:
                    made = run_due_recurring(ws, None)
                    if made:
                        print("recurring: workspace %s -> %d invoices" % (ws, len(made)))
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()
        time.sleep(max(60, interval * 60))


def create_session(user_id, workspace_id):
    token = secrets.token_urlsafe(32)
    expires = (datetime.now() + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    with bot.db() as conn:
        conn.execute("""INSERT INTO app_sessions(token,telegram_user_id,workspace_id,created_at,expires_at)
                        VALUES(?,?,?,?,?)""", (token, int(user_id), int(workspace_id), now_str(), expires))
    return token


def session_for(token):
    if not token:
        return None
    with bot.db() as conn:
        return conn.execute("""SELECT telegram_user_id, workspace_id, expires_at
                               FROM app_sessions WHERE token=?""", (token,)).fetchone()


def redeem_login_code(code):
    code = (code or "").strip()
    if not code:
        return None
    with bot.db() as conn:
        row = conn.execute("""SELECT telegram_user_id, workspace_id, expires_at, used_at
                              FROM app_codes WHERE code=?""", (code,)).fetchone()
        if not row:
            return None
        user_id, workspace_id, expires_at, used_at = row
        if used_at or expires_at < now_str():
            return None
        conn.execute("UPDATE app_codes SET used_at=? WHERE code=? AND used_at IS NULL", (now_str(), code))
    return user_id, workspace_id


# ---------- نصوص الصفحات العامة (عربي/إنجليزي) ----------
PUBLIC_TEXT = {
    "ar": {
        "dir": "rtl",
        "quote_title": "عرض سعر",
        "invoice_title": "فاتورة",
        "quote_no": "عرض سعر رقم",
        "invoice_no": "فاتورة رقم",
        "to": "السيد/",
        "item": "البند",
        "qty": "الكمية",
        "line_total": "الإجمالي",
        "total": "الإجمالي",
        "remaining": "المتبقي",
        "download_quote": "تحميل العرض PDF",
        "download_invoice": "تحميل الفاتورة PDF",
        "no_items_q": "مفيش بنود على العرض.",
        "no_items_i": "مفيش بنود على الفاتورة.",
        "your_name": "اسمك (اختياري)",
        "accept_btn": "أوافق على العرض",
        "accepting": "بنسجل…",
        "accepted": "تم قبول العرض",
        "paid_full": "الفاتورة محصّلة بالكامل. شكراً!",
        "claim_hint": "حوّلت المبلغ؟ اضغط الزرار وقولنا، وهنأكد التحصيل.",
        "claim_btn": "حوّلت المبلغ",
        "claiming": "بنسجل…",
        "claimed": "وصلنا إن حضرتك حوّلت المبلغ، بنتأكد وبنرد عليك.",
        "note_ph": "رقم العملية أو أي ملاحظة (اختياري)",
        "err_generic": "حصلت مشكلة",
    },
    "en": {
        "dir": "ltr",
        "quote_title": "Quotation",
        "invoice_title": "Invoice",
        "quote_no": "Quotation No.",
        "invoice_no": "Invoice No.",
        "to": "To: ",
        "item": "Item",
        "qty": "Qty",
        "line_total": "Amount",
        "total": "Total",
        "remaining": "Balance due",
        "download_quote": "Download quotation PDF",
        "download_invoice": "Download invoice PDF",
        "no_items_q": "No items on this quotation.",
        "no_items_i": "No items on this invoice.",
        "your_name": "Your name (optional)",
        "accept_btn": "Accept quotation",
        "accepting": "Saving…",
        "accepted": "Quotation accepted",
        "paid_full": "This invoice is fully paid. Thank you!",
        "claim_hint": "Already transferred the amount? Tap below and let us know.",
        "claim_btn": "I have paid",
        "claiming": "Saving…",
        "claimed": "Thanks, we received your note and will confirm shortly.",
        "note_ph": "Transaction reference or note (optional)",
        "err_generic": "Something went wrong",
    },
}


def _ar_days(days):
    """صيغة الأيام بالمصري: يوم واحد، يومين، ٣–١٠ أيام، وأكتر من كده يوم."""
    try:
        n = int(days)
    except (TypeError, ValueError):
        return "%s يوم" % days
    if n == 1:
        return "يوم واحد"
    if n == 2:
        return "يومين"
    if 3 <= n <= 10:
        return "%d أيام" % n
    return "%d يوم" % n


class Handler(BaseHTTPRequestHandler):
    server_version = "MaintProAPI/1.0"
    sys_version = ""  # من غير رقم إصدار بايثون في الهيدر

    def log_message(self, fmt, *args):  # لوج هادي
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------- helpers ----------
    def _accepts_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        raw = body.encode("utf-8") if isinstance(body, str) else body
        compressible = ("text/" in content_type or "json" in content_type
                        or "javascript" in content_type)
        if compressible and len(raw) > 900 and self._accepts_gzip():
            raw = gzip.compress(raw, 6)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    MAX_BODY_BYTES = 12 * 1024 * 1024  # سقف حجم أي طلب JSON (صور الزيارة ٦ ميجا، فالـbase64 حوالي ٨)
    # رفع نسخة شركة: بيتقرا على قطع في ملف مؤقت، والسقف ماشي مع حد الاحتفاظ (٣٠٠ ميجا).
    MAX_UPLOAD_BYTES = 320 * 1024 * 1024

    def _json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length > self.MAX_BODY_BYTES:
            raise PayloadTooLarge(length)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return {}

    def _throttle_key(self, scope, extra=""):
        ip = self.client_address[0] if self.client_address else ""
        return "%s|%s|%s" % (scope, (extra or "").strip(), ip)

    def _throttle_ok(self, scope, extra=""):
        """False لو الحاجة دي متقفلة مؤقتًا بعد محاولات كتير (وبيبعت 429 بنفسه)."""
        with bot.db() as conn:
            wait = pro_features.login_locked(conn, self._throttle_key(scope, extra))
        if wait:
            self._send(429, {"error": "محاولات كتير. جرّب تاني بعد %d دقيقة." % wait})
            return False
        return True

    def _throttle_fail(self, scope, extra=""):
        with bot.db() as conn:
            pro_features.login_fail(conn, self._throttle_key(scope, extra))

    def _throttle_clear(self, scope, extra=""):
        with bot.db() as conn:
            pro_features.login_ok(conn, self._throttle_key(scope, extra))

    STATIC_TYPES = {
        "/offer": "text/html; charset=utf-8",
        "/manifest.json": "application/manifest+json; charset=utf-8",
        "/sw.js": "application/javascript; charset=utf-8",
        "/icon-192.png": "image/png",
        "/icon-512.png": "image/png",
        "/icon-maskable-512.png": "image/png",
        "/favicon.ico": "image/png",
        "/apple-touch-icon.png": "image/png",
        "/apple-touch-icon-precomposed.png": "image/png",
        "/bg_welcome.jpg": "image/jpeg",
        "/bg_app.jpg": "image/jpeg",
    }

    # أصول صفحة البيع: المسار الكامل هو المفتاح، والقيمة (ملف نسبي، نوع المحتوى).
    # أي مسار مش في القاموس ده = 404، ومفيش أي path من الطلب بيتبني منه مسار ملف.
    ASSET_FILES = {
        "/assets/brand/mark-horizontal-dark.svg": ("assets/brand/mark-horizontal-dark.svg", "image/svg+xml"),
        "/assets/icons/favicon.ico": ("assets/icons/favicon.ico", "image/x-icon"),
        "/assets/icons/icon-192.png": ("assets/icons/icon-192.png", "image/png"),
        "/assets/fonts/cairo-arabic.woff2": ("assets/fonts/cairo-arabic.woff2", "font/woff2"),
        "/assets/fonts/cairo-latin.woff2": ("assets/fonts/cairo-latin.woff2", "font/woff2"),
        "/assets/fonts/manrope-latin.woff2": ("assets/fonts/manrope-latin.woff2", "font/woff2"),
        "/assets/og/maintpro-og-1200x630.png": ("assets/og/maintpro-og-1200x630.png", "image/png"),
        "/assets/shots/shot-invoice.png": ("assets/shots/shot-invoice.png", "image/png"),
        "/assets/shots/shot-vat.png": ("assets/shots/shot-vat.png", "image/png"),
        "/assets/shots/shot-visit.png": ("assets/shots/shot-visit.png", "image/png"),
    }

    def _asset(self, path):
        entry = self.ASSET_FILES.get(path)
        if not entry:
            return self._send(404, {"error": "مش موجود"})
        rel, ctype = entry
        root = INDEX.parent.resolve()
        target = (root / rel).resolve()
        # حماية إضافية: حتى لو القاموس اتعدّل غلط، الملف لازم يفضل جوه مجلد البرنامج
        if root != target and root not in target.parents:
            return self._send(404, {"error": "مش موجود"})
        if not target.is_file():
            return self._send(404, {"error": "مش موجود"})
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(raw)

    def _static(self, path):
        name = {"offer": "offer.html",
                "favicon.ico": "icon-192.png",
                "apple-touch-icon.png": "icon-192.png",
                "apple-touch-icon-precomposed.png": "icon-192.png"}.get(path.lstrip("/"),
                                                                           path.lstrip("/"))
        target = INDEX.parent / name
        if not target.is_file():
            return self._send(404, {"error": "مش موجود"})
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", self.STATIC_TYPES.get(path, "application/octet-stream"))
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control",
                         "no-cache" if path in ("/sw.js", "/offer") else "max-age=86400")
        self.end_headers()
        self.wfile.write(raw)

    def _auth(self):
        header = self.headers.get("Authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        row = session_for(token)
        if not row:
            return None
        if row[2] < now_str():
            return None
        try:
            status = bot.member_status(int(row[1]), int(row[0]))
            if status is None:
                return None
            if status == "suspended":
                raise SuspendedAccount()
        except SuspendedAccount:
            raise
        except Exception:
            return None
        idle_minutes = int(os.getenv("MAINTPRO_APP_IDLE_MINUTES", "43200"))
        with bot.db() as conn:
            if not pro7_features.touch_session(conn, token, idle_minutes):
                return None
        bot.CURRENT_TENANT.set(int(row[1]))
        return {"user_id": row[0], "workspace_id": row[1], "token": token}

    # ---------- routes ----------
    def do_HEAD(self):
        """HEAD للمراقبة (uptime checks) — من غير ما نبني أي صفحة."""
        path = self.path.split("?")[0]
        self.send_response(200 if path in ("/", "/api/health", "/offer") else 405)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            return self._route_get()
        except PayloadTooLarge:
            self.close_connection = True
            return self._send(413, {"error": "الطلب أكبر من المسموح."})
        except SuspendedAccount:
            return self._send(403, {"error": SUSPENDED_MSG})
        except Exception as exc:
            traceback.print_exc()
            try:
                bot.log_error("api GET " + self.path.split("?")[0], exc)
            except Exception:
                pass
            try:
                return self._send(500, {"error": "حصل خطأ في الخادم"})
            except Exception:
                return

    def do_POST(self):
        try:
            return self._route_post()
        except PayloadTooLarge:
            self.close_connection = True
            return self._send(413, {"error": "الطلب أكبر من المسموح."})
        except SuspendedAccount:
            return self._send(403, {"error": SUSPENDED_MSG})
        except Exception as exc:
            traceback.print_exc()
            try:
                bot.log_error("api POST " + self.path.split("?")[0], exc)
            except Exception:
                pass
            try:
                return self._send(500, {"error": "حصل خطأ في الخادم"})
            except Exception:
                return

    def _pdf_lang(self):
        # اللغة بتتحدد من ?lang= وبتتخزن في contextvar عشان دوال بناء الـPDF
        # (زي النصوص الافتراضية «غير مسجل») تعرف اللغة من غير ما تتمرر لكل دالة.
        try:
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            lang = "en" if (q.get("lang", ["ar"])[0] or "").lower().startswith("en") else "ar"
        except Exception:
            lang = "ar"
        try:
            bot._PDF_LANG.set(lang)
        except Exception:
            pass
        return lang

    def _route_get(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            if not INDEX.is_file():
                return self._send(500, {"error": "index.html مش موجود جنب الخادم"})
            return self._send(200, INDEX.read_text(encoding="utf-8"), "text/html; charset=utf-8")
        if path in self.STATIC_TYPES:
            return self._static(path)
        if path.startswith("/assets/"):
            return self._asset(path)
        if path.startswith("/s/") and path.endswith("/pdf"):
            return self._public_share(path[3:-4], force_pdf=True)
        if path.startswith("/s/") and len(path) > 3:
            return self._public_share(path[3:])
        if path.startswith("/i/") and len(path) > 3:
            return self._invoice_public(path[3:])
        if path == "/api/permissions":
            return self._permissions()
        if path.startswith("/api/customers/") and path.endswith("/activity"):
            return self._customer_activity(path)
        if path.startswith("/api/customers/") and path.endswith("/archive"):
            return self._customer_archive(path)
        if path.startswith("/api/customers/") and path.endswith("/delete"):
            return self._customer_delete(path)
        if path.startswith("/api/customers/") and path.endswith("/statement"):
            return self._statement(path)
        if path.startswith("/api/customers/") and path.endswith("/statement/pdf"):
            return self._statement_pdf(path)
        if path == "/api/vat-report":
            return self._vat_report()
        if path == "/api/vat-report/pdf":
            return self._vat_report_pdf()
        if path.startswith("/api/invoices/") and path.endswith("/credit-notes"):
            return self._credit_notes(path)
        if path.startswith("/api/credit-notes/") and path.endswith("/pdf"):
            return self._credit_note_pdf(path)
        if path.startswith("/api/reports/") and path.endswith("/meta"):
            return self._report_meta(path)
        if path.startswith("/api/reports/") and path.endswith("/message"):
            return self._report_message(path)
        if path == "/api/claims":
            return self._claims()
        if path == "/api/payments":
            return self._payments_list()
        if path == "/api/balances":
            return self._balances()
        if path == "/api/aging":
            return self._aging()
        if path == "/api/treasury":
            return self._treasury()
        if path.startswith("/api/customers/") and path.endswith("/profit"):
            return self._customer_profit(path)
        if path == "/api/payments/export":
            return self._payments_export()
        if path == "/api/calendar":
            return self._calendar()
        if path == "/api/alerts":
            return self._alerts()
        if path == "/api/sla":
            return self._sla()
        if path == "/api/search":
            return self._global_search()
        if path == "/api/sites":
            return self._sites()
        if path == "/api/ops/weekly":
            return self._ops_weekly()
        if path == "/api/plans":
            return self._plans()
        if path == "/api/admin/overview":
            return self._admin_overview()
        if path == "/api/admin/codes":
            return self._admin_codes_list()
        if path == "/api/recovery/codes":
            return self._recovery_list()
        if path == "/api/sessions":
            return self._sessions()
        if path == "/api/vat-return":
            return self._vat_return()
        if path == "/api/vat-return/pdf":
            return self._vat_return_pdf()
        if path.startswith("/api/invoices/") and path.endswith("/simplified/pdf"):
            return self._simplified_pdf(path)
        if path.startswith("/api/reports/") and path.endswith("/checks"):
            return self._report_checks(path)
        if path == "/api/recurring":
            return self._recurring_list()
        if path == "/api/eta-export":
            return self._eta_export()
        if path == "/api/health":
            return self._health()
        if path == "/api/changelog":
            return self._changelog()
        if path == "/api/trial":
            return self._trial_notice()
        if path == "/api/export":
            return self._export_all()
        if path == "/api/activity":
            return self._activity()
        if path == "/api/company":
            return self._company_get()
        if path == "/api/backups":
            return self._backups_list()
        if path == "/api/tenant-backups":
            return self._tenant_backups_list()
        if path.startswith("/api/photos/"):
            return self._photo_file(path.split("/")[-1])
        if path.startswith("/api/reports/") and path.endswith("/photos"):
            return self._report_photos_list(path)
        if path == "/api/me":
            return self._me()
        if path == "/api/field":
            return self._field()
        if path == "/api/contracts":
            return self._contracts()
        if path == "/api/customers":
            return self._customers()
        if path.startswith("/api/customers/") and path.split("/")[-1].isdigit():
            return self._customer(path)
        if path.startswith("/api/quotes/") and path.endswith("/pdf"):
            return self._quote_pdf(path)
        if path == "/api/quotes/open":
            return self._open_quotes()
        if path == "/api/quotes":
            return self._quotes()
        if path == "/api/invoices":
            return self._invoices()
        if path.startswith("/api/invoices/") and path.endswith("/pdf"):
            return self._invoice_pdf(path)
        if path.startswith("/api/reports/") and path.endswith("/pdf"):
            return self._report_pdf(path)
        if path.endswith("/share") and path.startswith("/api/"):
            return self._share(path)
        if path == "/api/staff":
            return self._staff()
        if path == "/api/errors":
            return self._errors()
        if path == "/api/reports":
            return self._reports()
        if path == "/api/finance":
            return self._finance()
        if path == "/api/expenses":
            return self._expenses()
        if path == "/api/services":
            return self._services()
        if path == "/api/parts":
            return self._parts()
        if path == "/api/arrears":
            return self._arrears()
        if path == "/api/backup/workspace":
            return self._workspace_backup()
        if path == "/api/backup/workspace/status":
            auth = self._auth()
            if not auth:
                return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
            if not self._is_owner(auth):
                return self._send(403, {"error": "النسخة الاحتياطية لصاحب مساحة العمل بس"})
            return self._send(200, {"last_backup": bot.get_setting("workspace_last_backup")})
        if path == "/api/backup":
            return self._backup()
        if path.startswith("/api/export/"):
            return self._export(path)
        if path.startswith("/api/invoices/") and path.endswith("/remind"):
            return self._remind(path)
        return self._send(404, {"error": "مش موجود"})

    def _route_post(self):
        path = self.path.split("?")[0]
        if path == "/api/recovery/codes":
            return self._recovery_generate()
        if path == "/api/recovery/forgot":
            return self._recovery_forgot()
        if path == "/api/recovery/reset":
            return self._recovery_reset()
        if path == "/api/public/accept":
            return self._public_accept()
        if path == "/api/public/claim":
            return self._public_claim()
        if path.startswith("/api/claims/") and path.endswith("/confirm"):
            return self._claim_resolve(path, "confirmed")
        if path.startswith("/api/claims/") and path.endswith("/reject"):
            return self._claim_resolve(path, "rejected")
        if path == "/api/demo":
            return self._demo_login()
        if path == "/api/login":
            return self._login()
        if path == "/api/claim":
            return self._claim()
        if path == "/api/join":
            return self._join()
        if path == "/api/register":
            return self._register()
        if path == "/api/logout":
            return self._logout()
        if path.startswith("/api/customers/") and path.endswith("/archive"):
            return self._customer_archive(path)
        if path.startswith("/api/customers/") and path.endswith("/delete"):
            return self._customer_delete(path)
        if path == "/api/customers":
            return self._add_customer()
        if path.startswith("/api/customers/") and path.split("/")[-1].isdigit():
            return self._update_customer(path)
        if path == "/api/services":
            return self._add_service()
        if path.startswith("/api/services/") and path.endswith("/delete"):
            return self._delete_service(path)
        if path == "/api/quotes":
            return self._create_quote()
        if path == "/api/invoices":
            return self._create_invoice()
        if path == "/api/payments":
            return self._add_payment()
        if path == "/api/payments/delete":
            return self._payment_delete()
        if path == "/api/reports":
            return self._add_report()
        if path == "/api/expenses":
            return self._add_expense()
        if path == "/api/parts":
            return self._add_part()
        if path == "/api/parts/use":
            return self._use_part()
        if path.startswith("/api/reports/") and path.endswith("/signature"):
            return self._report_signature(path)
        if path.startswith("/api/contracts/") and path.endswith("/done"):
            return self._contract_done(path)
        if path == "/api/contracts":
            return self._add_contract()
        if path == "/api/staff/invite":
            return self._staff_invite()
        if path == "/api/staff/role":
            return self._staff_role()
        if path == "/api/staff/status":
            return self._staff_status()
        if path == "/api/staff/remove":
            return self._staff_remove()
        if path == "/api/ai/product":
            return self._ai_product()
        if path.startswith("/api/contracts/") and path.endswith("/assign"):
            return self._assign_contract(path)
        if path == "/api/me/name":
            return self._my_name()
        if path == "/api/company":
            return self._company_save()
        if path == "/api/company/invoice-details":
            return self._invoice_company_save()
        if path == "/api/password":
            return self._password_change()
        if path == "/api/customers/import":
            return self._customers_import()
        if path == "/api/backups":
            return self._backup_now()
        if path == "/api/tenant-backups":
            return self._tenant_backup_now()
        if path == "/api/tenant-backups/restore":
            return self._tenant_backup_restore()
        if path == "/api/tenant-backups/upload":
            return self._tenant_backup_upload()
        if path == "/api/backups/restore":
            return self._backup_restore()
        if path == "/api/share":
            return self._share_create()
        if path.startswith("/api/reports/") and path.endswith("/photos"):
            return self._report_photo(path)
        if path == "/api/permissions":
            return self._permissions_save()
        if path == "/api/staff/reset-code":
            return self._staff_reset_code()
        if path == "/api/password/reset":
            return self._password_reset()
        if path == "/api/credit-notes":
            return self._credit_note_add()
        if path.startswith("/api/reports/") and path.endswith("/checkin"):
            return self._report_checkin(path)
        if path.startswith("/api/reports/") and path.endswith("/checkout"):
            return self._report_checkout(path)
        if path.startswith("/api/reports/") and path.endswith("/notify"):
            return self._report_notify(path)
        if path == "/api/contracts/reschedule":
            return self._reschedule()
        if path == "/api/sites":
            return self._add_site()
        if path == "/api/admin/plan":
            return self._admin_set_plan()
        if path == "/api/admin/codes":
            return self._admin_make_codes()
        if path == "/api/sessions/logout-all":
            return self._logout_all()
        if path == "/api/vat-return/pdf":
            return self._vat_return_pdf()
        if path.startswith("/api/reports/") and path.endswith("/checks"):
            return self._save_report_checks(path)
        if path == "/api/recurring":
            return self._add_recurring()
        if path == "/api/recurring/run":
            return self._run_recurring()
        if path.startswith("/api/recurring/") and path.endswith("/toggle"):
            return self._toggle_recurring(path)
        if path == "/api/import":
            return self._import_all()
        if path == "/api/errors/clear":
            return self._clear_errors()
        return self._send(404, {"error": "مش موجود"})

    def _login(self):
        data = self._json_body()
        phone = (data.get("phone") or "").strip()
        password = data.get("password") or ""
        if phone or password:
            key = "%s|%s" % (phone, self.client_address[0] if self.client_address else "")
            with bot.db() as conn:
                wait = pro_features.login_locked(conn, key)
            if wait:
                return self._send(429, {"error": "محاولات كتير غلط. جرّب تاني بعد %d دقيقة." % wait})
            found = bot.login_app_account(phone, password)
            if not found and bot.phone_is_suspended(phone):
                return self._send(403, {"error": SUSPENDED_MSG})
            if not found:
                with bot.db() as conn:
                    left = pro_features.login_fail(conn, key)
                extra = "" if left > 0 else " الحساب اتقفل ١٠ دقايق."
                return self._send(401, {"error": "الرقم أو كلمة السر غلط." + extra})
            user_id, workspace_id = found
            with bot.db() as conn:
                pro_features.login_ok(conn, key)
                ip = self.client_address[0] if self.client_address else ""
                if pro2_features.note_login(conn, workspace_id, user_id, ip):
                    pro_features.log(conn, workspace_id, user_id, "login_new_device", "app", user_id)
                pro_features.log(conn, workspace_id, user_id, "login", "app", user_id)
            token = create_session(user_id, workspace_id)
            return self._send(200, {"token": token, "workspace_id": workspace_id})
        if not self._throttle_ok("codelogin"):
            return
        found = redeem_login_code(data.get("code"))
        if not found:
            self._throttle_fail("codelogin")
            return self._send(401, {"error": "الكود غلط أو انتهت صلاحيته."})
        self._throttle_clear("codelogin")
        user_id, workspace_id = found
        token = create_session(user_id, workspace_id)
        return self._send(200, {"token": token, "workspace_id": workspace_id})

    def _claim(self):
        data = self._json_body()
        if not self._throttle_ok("claim"):
            return
        result, error = bot.claim_workspace(data.get("code"), data.get("phone"),
                                            data.get("password"), data.get("name"))
        if not result:
            self._throttle_fail("claim")
            return self._send(400, {"error": error or "مش قادر أريط المساحة."})
        self._throttle_clear("claim")
        token = create_session(result["user_id"], result["workspace_id"])
        return self._send(200, {"token": token, "workspace_id": result["workspace_id"]})

    def _join(self):
        """انضمام موظف بكود دعوة من شاشة الدخول — بيعمل حساب على مساحة العمل نفسها."""
        data = self._json_body()
        if not self._throttle_ok("join"):
            return
        result, error = bot.join_workspace_with_account(data.get("code"), data.get("name"),
                                                        data.get("phone"), data.get("password"))
        if not result:
            self._throttle_fail("join")
            return self._send(400, {"error": error or "مش قادر أنضم بالكود ده."})
        self._throttle_clear("join")
        token = create_session(result["user_id"], result["workspace_id"])
        try:
            with bot.db() as conn:
                pro_features.log(conn, result["workspace_id"], result["user_id"],
                                 "staff_add", "app", result["user_id"])
        except Exception:
            pass
        return self._send(200, {"token": token, "workspace_id": result["workspace_id"],
                                "joined": True})

    def _register(self):
        data = self._json_body()
        if not self._throttle_ok("register"):
            return
        if not isinstance(data, dict):
            self._throttle_fail("register")
            return self._send(400, {"error": "راجع بيانات التسجيل."})
        result, error = bot.register_app_account(data.get("company"), data.get("name"),
                                                 data.get("phone"), data.get("password"),
                                                 plan_code=data.get("plan", "workshop") or "",
                                                 tax_id=data.get("tax_id"), address=data.get("address"),
                                                 company_phone=data.get("company_phone"))
        if not result:
            self._throttle_fail("register")
            return self._send(400, {"error": error or "مش قادر أعمل الحساب."})
        self._throttle_clear("register")
        token = create_session(result["user_id"], result["workspace_id"])
        return self._send(200, {"token": token, "workspace_id": result["workspace_id"]})

    def _logout(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت"})
        with bot.db() as conn:
            conn.execute("DELETE FROM app_sessions WHERE token=?", (auth["token"],))
        return self._send(200, {"ok": True})

    def _me(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        info = bot.workspace_plan(auth["workspace_id"]) or {}
        with bot.db() as conn:
            counts = {
                "customers": conn.execute("SELECT COUNT(*) FROM customers WHERE tenant_id=?",
                                          (auth["workspace_id"],)).fetchone()[0],
                "contracts": conn.execute("SELECT COUNT(*) FROM contracts WHERE tenant_id=? AND active=1",
                                          (auth["workspace_id"],)).fetchone()[0],
                "quotes": conn.execute("SELECT COUNT(*) FROM quote_headers WHERE tenant_id=?",
                                       (auth["workspace_id"],)).fetchone()[0],
                "invoices": conn.execute("SELECT COUNT(*) FROM invoices WHERE tenant_id=?",
                                         (auth["workspace_id"],)).fetchone()[0],
                "reports": conn.execute("SELECT COUNT(*) FROM maintenance_reports WHERE tenant_id=?",
                                        (auth["workspace_id"],)).fetchone()[0],
            }
            my_perms = pro2_features.get_perms(conn, auth["workspace_id"], auth["user_id"])
            prof = pro_features.get_profile(conn, auth["workspace_id"])
        return self._send(200, {
            "workspace": info.get("name") or "",
            "workspace_id": auth["workspace_id"],
            "owner_unlimited": bot.is_platform_owner_workspace(auth["workspace_id"]),
            "platform_admin": bool(bot.is_bot_admin(auth["user_id"])),
            "perms": my_perms,
            "plan": info.get("plan"),
            "plan_name": info.get("plan_name") or "",
            "paid_until": info.get("paid_until") or "",
            "trial_ends": info.get("paid_until") if info.get("source") == "signup_trial" else "",
            "trial_active": info.get("source") == "signup_trial" and info.get("active", False),
            # نفس قاعدة الفاتورة الضريبية بالظبط: الرقم الضريبي والعنوان بس.
            # التليفون اختياري في النافذة، فماينفعش يخلّي البانر يفضل ظاهر بعد ما العميل كمّل.
            "company_profile_incomplete": bool(bot.missing_invoice_fields(prof)),
            "is_owner": self._is_owner(auth),
            "name": bot.member_name(auth["workspace_id"], auth["user_id"]),
            "counts": counts,
        })

    def _contracts(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        show_all = "all=1" in query
        rows = bot.contracts_by_workspace(auth["workspace_id"])
        items = []
        for row in rows:
            days = bot._days_left(row[5])
            if days is None:
                continue
            if not show_all and days > 30:
                continue
            items.append({
                "id": row[0],
                "customer": bot._contract_who(row),
                "customer_id": row[1],
                "equipment": row[3] or "",
                "site": row[2] or "",
                "frequency_days": row[4],
                "next_due": row[5],
                "last_done": row[9] or "",
                "visit_value": float(row[6] or 0),
                "days_left": days,
            })
        items.sort(key=lambda x: x["days_left"])
        allowed = bot.plan_allows(auth["workspace_id"], "contracts")
        return self._send(200, {"items": items, "allowed": allowed})

    def _add_contract(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        if not bot.plan_allows(auth["workspace_id"], "contracts"):
            return self._send(403, {"error": "العقود متاحة في الباقة المدفوعة. فعّل باقة من /plan."})
        data = self._json_body()
        customer_id = data.get("customer_id")
        if not bot.get_customer(customer_id):
            return self._send(400, {"error": "اختار عميل صحيح"})
        equipment = (data.get("equipment") or "").strip()
        if not equipment:
            return self._send(400, {"error": "اكتب اسم المعدة"})
        raw_freq = data.get("frequency_days")
        if raw_freq in (None, ""):
            freq = 30
        else:
            try:
                freq = int(raw_freq)
            except (TypeError, ValueError):
                return self._send(400, {"error": "الدورية لازم تكون رقم بالأيام"})
        if freq < 1:
            return self._send(400, {"error": "الدورية لازم يوم على الأقل"})
        next_due = (data.get("next_due") or "").strip() or bot._today_day().strftime("%Y-%m-%d")
        try:
            value = float(data.get("visit_value") or 0)
        except (TypeError, ValueError):
            return self._send(400, {"error": "قيمة الزيارة لازم تكون رقم"})
        new_id = bot.add_contract(customer_id, (data.get("site") or "").strip(), equipment,
                                  freq, next_due, value, (data.get("notes") or "").strip())
        row = bot.get_contract(new_id)
        return self._send(200, {"id": new_id, "customer": bot._contract_who(row),
                                "next_due": row[5], "frequency_days": row[4]})

    def _contract_done(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.plan_allows(auth["workspace_id"], "contracts"):
            return self._send(403, {"error": "العقود متاحة في الباقة المدفوعة. فعّل باقة من /plan."})
        parts = path.split("/")
        try:
            contract_id = int(parts[3])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العقد غير صحيح"})
        if not bot.get_contract(contract_id):
            return self._send(404, {"error": "العقد مش موجود"})
        new_due = bot.advance_contract(contract_id)
        if not new_due:
            return self._send(400, {"error": "مش قادر أأجل العقد"})
        return self._send(200, {"ok": True, "id": contract_id, "next_due": new_due})

    EXPORTS = {
        "customers": ("العملاء", "SELECT id, company, name, phone, address FROM customers WHERE tenant_id=? ORDER BY id"),
        "quotes": ("عروض الأسعار",
                   "SELECT id, customer_id, quote_date, total FROM quote_headers WHERE tenant_id=? ORDER BY id DESC"),
        "invoices": ("الفواتير",
                     "SELECT i.id, i.customer_id, c.company, i.invoice_date, i.due_date, i.total, i.status,"
                     " COALESCE((SELECT SUM(p.amount) FROM invoice_payments p"
                     "           WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0) AS paid"
                     " FROM invoices i JOIN customers c ON c.id=i.customer_id"
                     " WHERE i.tenant_id=? ORDER BY i.id DESC"),
        "payments": ("التحصيلات",
                     "SELECT p.id, p.invoice_id, i.customer_id, COALESCE(c.company,'') AS company, p.amount,"
                     " p.payment_date, p.method FROM invoice_payments p"
                     " JOIN invoices i ON i.id=p.invoice_id"
                     " LEFT JOIN customers c ON c.id=i.customer_id"
                     " WHERE p.tenant_id=? ORDER BY p.id DESC"),
        "expenses": ("المصروفات",
                     "SELECT id, description, amount, category, expense_date FROM expenses WHERE tenant_id=? ORDER BY id DESC"),
        "reports": ("تقارير الصيانة",
                    "SELECT id, customer_id, equipment, problem, solution, spare_parts, technician, report_date"
                    " FROM maintenance_reports WHERE tenant_id=? ORDER BY id DESC"),
    }

    def _backup(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "النسخة الاحتياطية الكاملة لمسؤول المنصة بس. للتصدير استخدم تبويب التصدير."})
        target, err = pro_features.make_full_backup(bot.DB_NAME, keep=10,
                                                   build=getattr(bot, "BUILD", ""))
        if err or not target or not Path(target).is_file():
            return self._send(500, {"error": err or "مش قادر أعمل نسخة احتياطية دلوقتي"})
        raw = Path(target).read_bytes()
        name = "maintpro-backup-%s.zip" % datetime.now().strftime("%Y-%m-%d-%H%M")
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _workspace_backup(self):
        """نسخة احتياطية لصاحب الشركة: بيانات شركته هو بس، مش قاعدة البيانات كلها."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "النسخة الاحتياطية لصاحب مساحة العمل بس"})
        with bot.db() as conn:
            payload = pro6_features.export_all(conn, auth["workspace_id"])
        payload["kind"] = "workspace-backup"
        payload["build"] = getattr(bot, "BUILD", "")
        raw = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
        name = "maintpro-backup-w%s-%s.json" % (auth["workspace_id"],
                                                datetime.now().strftime("%Y-%m-%d"))
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-MaintPro-Backup-At", payload["exported_at"])
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        with bot.db() as conn:
            conn.execute("""INSERT INTO settings(tenant_id,key,value) VALUES(?,'workspace_last_backup',?)
                            ON CONFLICT(tenant_id,key) DO UPDATE SET value=excluded.value
                            WHERE excluded.value > COALESCE(settings.value,'')""",
                         (auth["workspace_id"], payload["exported_at"]))

    def _export(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "التصدير لصاحب مساحة العمل بس"})
        name = path.split("/")[3].split(".")[0]
        if name not in self.EXPORTS:
            return self._send(404, {"error": "نوع التصدير مش موجود"})
        label, sql = self.EXPORTS[name]
        with bot.db() as conn:
            cursor = conn.execute(sql, (auth["workspace_id"],))
            rows = cursor.fetchall()
            headers = [d[0] for d in cursor.description]
        import csv as _csv
        import io as _io
        buffer = _io.StringIO()
        writer = _csv.writer(buffer)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(["" if cell is None else cell for cell in row])
        raw = ("\ufeff" + buffer.getvalue()).encode("utf-8")
        filename = "maintpro-%s-%s.csv" % (name, datetime.now().strftime("%Y-%m-%d"))
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _arrears(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        rows = bot.overdue_invoices()
        items = []
        total = 0.0
        for r in rows:
            remaining = float(r["remaining"])
            total += remaining
            items.append({"id": r["id"],
                          "customer": " - ".join(x for x in (r["company"], r["name"]) if x) or "غير مسجل",
                          "phone": r["phone"], "total": float(r["total"]),
                          "paid": float(r["paid"]), "remaining": remaining,
                          "days": r["days"], "date": ""})
        return self._send(200, {"items": items, "total": round(total, 2), "count": len(items)})

    def _remind(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            invoice_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الفاتورة غلط"})
        with bot.db() as conn:
            row = conn.execute("""SELECT i.customer_id, i.invoice_date, i.total,
                                         COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                                   WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0),
                                         COALESCE((SELECT SUM(cn.amount) FROM credit_notes cn
                                                   WHERE cn.invoice_id=i.id AND cn.tenant_id=i.tenant_id),0)
                                  FROM invoices i WHERE i.id=? AND i.tenant_id=?""",
                               (invoice_id, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "الفاتورة مش موجودة"})
        customer = bot.get_customer(row[0])
        if not customer:
            return self._send(404, {"error": "العميل مش موجود"})
        total = float(row[2] or 0)
        paid = float(row[3] or 0)
        remaining = round(total - paid - float(row[4] or 0), 2)
        if remaining <= 0:
            return self._send(400, {"error": "الفاتورة محصّلة بالكامل"})
        company = (bot.workspace_plan(auth["workspace_id"]) or {}).get("name") or ""
        try:
            days = (bot._today_day() - bot._parse_day(str(row[1])[:10])).days
        except Exception:
            days = 0
        en = (self._pdf_lang() == "en")
        money = (lambda v: "%s EGP" % format(v, ",.2f")) if en else (lambda v: "%s جنيه" % format(v, ",.2f"))
        if en:
            lines = ["Invoice reminder #%d" % invoice_id]
            if company:
                lines.append("From " + company)
            if row[1]:
                lines.append("Date: " + str(row[1]))
            lines.append("Total: " + money(total))
            lines.append("Remaining: " + money(remaining))
            if days > 0:
                lines.append("This invoice is %d day%s overdue." % (days, "" if days == 1 else "s"))
            lines.append("Happy to go through the account, or set up a time that suits you.")
        else:
            lines = ["تذكير بفاتورة رقم %d" % invoice_id]
            if company:
                lines.append("من " + company)
            if row[1]:
                lines.append("التاريخ: " + str(row[1]))
            lines.append("الإجمالي: %s جنيه" % format(total, ",.2f"))
            lines.append("المتبقي: %s جنيه" % format(remaining, ",.2f"))
            if days > 0:
                lines.append("الفاتورة متأخرة " + _ar_days(days) + ".")
            lines.append("لو حابب نراجع الحساب أو تحب نحدد ميعاد، تحت أمرك.")
        pay_url = ""
        try:
            with bot.db() as conn:
                share_token = pro_features.create_share(conn, auth["workspace_id"], "invoice",
                                                        invoice_id, 14)
            base = self._base_url()
            if base and share_token:
                pay_url = "%s/i/%s" % (base, share_token)
                lines.append("")
                lines.append(("Invoice details and payment: " if en else "تفاصيل الفاتورة والدفع: ") + pay_url)
        except Exception:
            pass
        text = "\n".join(lines)
        phone = self._wa_phone(customer[3])
        wa_url = ("https://wa.me/%s?text=%s" % (phone, urllib.parse.quote(text))) if phone else ""
        return self._send(200, {"id": invoice_id, "text": text, "wa_url": wa_url,
                                "phone": customer[3] or "", "remaining": remaining,
                                "days": days, "pay_url": pay_url})

    def _parts(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        rows = bot.list_parts()
        items = []
        low = 0
        value = 0.0
        for r in rows:
            qty = float(r[2] or 0)
            min_qty = float(r[4] or 0)
            cost = float(r[3] or 0)
            value += qty * cost
            is_low = qty <= min_qty
            if is_low:
                low += 1
            items.append({"id": r[0], "name": r[1], "quantity": qty,
                          "unit_cost": cost, "min_quantity": min_qty,
                          "updated_at": r[5] or "", "low": is_low})
        return self._send(200, {"items": items, "low_count": low,
                                "stock_value": round(value, 2), "count": len(items)})

    def _add_part(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        name = (data.get("name") or "").strip()
        if not name:
            return self._send(400, {"error": "اكتب اسم القطعة"})
        try:
            quantity = float(data.get("quantity") or 0)
        except (TypeError, ValueError):
            return self._send(400, {"error": "الكمية لازم تكون رقم"})
        if quantity <= 0:
            return self._send(400, {"error": "الكمية لازم تكون أكبر من صفر"})
        try:
            unit_cost = float(data.get("unit_cost") or 0)
        except (TypeError, ValueError):
            return self._send(400, {"error": "سعر الوحدة لازم يكون رقم"})
        try:
            min_qty = float(data.get("min_quantity") or 0)
        except (TypeError, ValueError):
            min_qty = 0
        result = bot.upsert_part(name, quantity, unit_cost or None, min_qty or None)
        if not result:
            return self._send(400, {"error": "مش قادر أحفظ القطعة"})
        part_id, new_qty, created = result
        return self._send(200, {"id": part_id, "name": name, "quantity": float(new_qty),
                                "created": created})

    def _use_part(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        name = (data.get("name") or "").strip()
        if not name:
            return self._send(400, {"error": "اكتب اسم القطعة"})
        try:
            quantity = float(data.get("quantity") or 0)
        except (TypeError, ValueError):
            return self._send(400, {"error": "الكمية لازم تكون رقم"})
        if quantity <= 0:
            return self._send(400, {"error": "الكمية لازم تكون أكبر من صفر"})
        current = {r[1]: float(r[2] or 0) for r in bot.list_parts()}
        if name not in current:
            return self._send(404, {"error": "القطعة مش موجودة في المخزون"})
        if current[name] < quantity:
            return self._send(400, {"error": "المتاح في المخزون %s بس" % format(current[name], ",.2f")})
        result = bot.upsert_part(name, -quantity)
        if not result:
            return self._send(400, {"error": "مش قادر أصرف من المخزون"})
        part_id, new_qty, _created = result
        return self._send(200, {"id": part_id, "name": name, "quantity": float(new_qty)})

    def _expenses(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        rows = bot.list_expenses(100)
        items = [{"id": r[0], "description": r[1] or "", "amount": float(r[2] or 0),
                  "category": r[3] or "", "date": r[4] or ""} for r in rows]
        return self._send(200, {
            "items": items,
            "month_total": float(bot.expenses_month_total()),
            "count": len(items),
        })

    def _add_expense(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        data = self._json_body()
        description = (data.get("description") or "").strip()
        if not description:
            return self._send(400, {"error": "اكتب وصف المصروف"})
        try:
            amount = float(data.get("amount") or 0)
        except (TypeError, ValueError):
            return self._send(400, {"error": "المبلغ لازم يكون رقم"})
        if amount <= 0:
            return self._send(400, {"error": "المبلغ لازم يكون أكبر من صفر"})
        category = (data.get("category") or "أخرى").strip() or "أخرى"
        customer_id = data.get("customer_id")
        if customer_id not in (None, "", 0):
            try:
                customer_id = int(customer_id)
            except (TypeError, ValueError):
                return self._send(400, {"error": "العميل غلط"})
            if not bot.get_customer(customer_id):
                return self._send(400, {"error": "العميل ده مش بتاع شركتك"})
        else:
            customer_id = None
        box_in = data.get("box_id")
        if box_in not in (None, "", 0):
            try:
                box_in = int(box_in)
            except (TypeError, ValueError):
                return self._send(400, {"error": "الخزنة غلط"})
            with bot.db() as conn:
                if conn.execute("SELECT 1 FROM treasury WHERE id=? AND tenant_id=?",
                                (box_in, auth["workspace_id"])).fetchone() is None:
                    return self._send(400, {"error": "الخزنة دي مش بتاعة شركتك"})
        else:
            box_in = None
        expense_id = bot.add_expense(description, amount, category, auth["user_id"])
        if not expense_id:
            return self._send(400, {"error": "مش قادر أسجل المصروف"})
        try:
            vat_amount = float(data.get("vat_amount") or 0)
        except (TypeError, ValueError):
            vat_amount = 0.0
        if vat_amount > 0:
            with bot.db() as conn:
                conn.execute("UPDATE expenses SET vat_amount=? WHERE id=? AND tenant_id=?",
                             (vat_amount, expense_id, auth["workspace_id"]))
                conn.commit()
        try:
            bot.log_action(auth["user_id"], "add_expense", "expense", expense_id)
        except Exception:
            pass
        try:
            with bot.db() as conn:
                box_id = pro4_features.move(conn, auth["workspace_id"], box_in, "out",
                                            float(amount), "expense", expense_id, category)
                conn.execute("UPDATE expenses SET box_id=?, customer_id=? WHERE id=? AND tenant_id=?",
                             (box_id, customer_id, expense_id, auth["workspace_id"]))
                conn.commit()
        except Exception:
            pass
        return self._send(200, {"id": expense_id, "description": description,
                                "amount": amount, "category": category,
                                "month_total": float(bot.expenses_month_total())})

    def _finance(self):
        _auth_check = self._auth()
        if _auth_check:
            with bot.db() as conn:
                if not pro2_features.allowed(conn, _auth_check["workspace_id"],
                                             _auth_check["user_id"], "finance_view"):
                    return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "الأرباح والأرقام المالية لصاحب مساحة العمل بس"})
        workspace_id = auth["workspace_id"]
        overview = bot.financial_overview(workspace_id)
        period = bot.weekly_summary(workspace_id, 30)
        return self._send(200, {
            "all_time": overview["all_time"],
            "monthly": overview["monthly"],
            "top_customers": overview["top_customers"],
            "period": {key: float(value) for key, value in period.items()},
        })

    def _report_signature(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            row = conn.execute("SELECT id FROM maintenance_reports WHERE id=? AND tenant_id=?",
                               (report_id, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "التقرير مش موجود"})
        data = self._json_body()
        raw_image = data.get("image") or ""
        if "," in raw_image and raw_image.strip().lower().startswith("data:"):
            raw_image = raw_image.split(",", 1)[1]
        if not raw_image:
            return self._send(400, {"error": "مفيش صورة توقيع"})
        try:
            blob = base64.b64decode(raw_image, validate=False)
        except Exception:
            return self._send(400, {"error": "صورة التوقيع مش سليمة"})
        if len(blob) < 100:
            return self._send(400, {"error": "التوقيع فاضي، جرب ترسم تاني"})
        if len(blob) > 2 * 1024 * 1024:
            return self._send(400, {"error": "صورة التوقيع كبيرة أوي"})
        if blob[:8] != b"\x89PNG\r\n\x1a\n" or len(blob) < 24:
            return self._send(400, {"error": "التوقيع لازم يكون صورة PNG"})
        try:
            width, height = struct.unpack(">II", blob[16:24])
        except Exception:
            return self._send(400, {"error": "صورة التوقيع مش سليمة"})
        if width < 50 or height < 30:
            return self._send(400, {"error": "مساحة التوقيع صغيرة أوي، جرب ترسم تاني"})
        folder = Path(bot.SIGNATURE_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / ("report_%d.png" % report_id)
        target.write_bytes(blob)
        bot.set_report_signature(report_id, str(target))
        try:
            bot.log_action(auth["user_id"], "sign_maintenance_report", "maintenance_report", report_id)
        except Exception:
            pass
        return self._send(200, {"ok": True, "id": report_id, "signed": True,
                                "pdf": "/api/reports/%d/pdf" % report_id})

    def _payment_delete(self):
        """حذف تحصيل اتدخل بالغلط — بيرجّع رصيد الفاتورة ويسحب الحركة من الخزنة."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "حذف التحصيلات لصاحب الشغل أو اللي عنده صلاحية الفواتير."})
        data = self._json_body()
        try:
            payment_id = int(data.get("payment_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم التحصيل غلط"})
        with bot.db() as conn:
            row = conn.execute("""SELECT id, invoice_id, amount, COALESCE(box_id, 0)
                                  FROM invoice_payments WHERE id=? AND tenant_id=?""",
                               (payment_id, auth["workspace_id"])).fetchone()
            if not row:
                return self._send(404, {"error": "التحصيل مش موجود"})
            invoice_id, amount, box_id = int(row[1]), float(row[2] or 0), int(row[3] or 0)
            conn.execute("DELETE FROM invoice_payments WHERE id=? AND tenant_id=?",
                         (payment_id, auth["workspace_id"]))
            paid = float(conn.execute("""SELECT COALESCE(SUM(amount),0) FROM invoice_payments
                                         WHERE invoice_id=? AND tenant_id=?""",
                                      (invoice_id, auth["workspace_id"])).fetchone()[0] or 0)
            total = float(conn.execute("SELECT COALESCE(total,0) FROM invoices WHERE id=? AND tenant_id=?",
                                       (invoice_id, auth["workspace_id"])).fetchone()[0] or 0)
            try:
                credited = float(conn.execute("""SELECT COALESCE(SUM(amount),0) FROM credit_notes
                                                 WHERE invoice_id=? AND tenant_id=?""",
                                              (invoice_id, auth["workspace_id"])).fetchone()[0] or 0)
            except Exception:
                credited = 0.0
            net_total = total - credited
            status = "paid" if paid >= net_total - 0.005 else ("partial" if paid > 0 else "unpaid")
            conn.execute("UPDATE invoices SET status=? WHERE id=? AND tenant_id=?",
                         (status, invoice_id, auth["workspace_id"]))
            conn.commit()
            if box_id:
                try:
                    pro4_features.move(conn, auth["workspace_id"], box_id, "out", amount,
                                       "payment_void", invoice_id, "حذف تحصيل")
                except Exception:
                    pass
        try:
            with bot.db() as conn:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"], "delete_payment",
                                 "invoice", invoice_id)
        except Exception:
            pass
        return self._send(200, {"ok": True, "invoice_id": invoice_id, "paid": round(paid, 2),
                                "remaining": round(net_total - paid, 2), "status": status})

    def _add_report(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        offline_id = (data.get("offline_id") or "").strip() or None
        if offline_id:
            with bot.db() as conn:
                existing = pro3_features.find_by_offline(conn, auth["workspace_id"], offline_id)
            if existing:
                return self._send(200, {"id": existing, "duplicate": True,
                                        "date": (data.get("date") or "").strip()})
        try:
            customer_id = int(data.get("customer_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار عميل"})
        if not bot.get_customer(customer_id):
            return self._send(404, {"error": "العميل مش موجود"})
        equipment = (data.get("equipment") or "").strip()
        problem = (data.get("problem") or "").strip()
        solution = (data.get("solution") or "").strip()
        if not equipment or not problem or not solution:
            return self._send(400, {"error": "المعدة والعطل والأعمال مطلوبين"})
        parts = (data.get("parts") or "").strip()
        stock_part = (data.get("part_name") or "").strip()
        stock_qty = 0.0
        if stock_part:
            try:
                stock_qty = float(data.get("part_qty") or 0)
            except (TypeError, ValueError):
                stock_qty = 0.0
            if stock_qty <= 0:
                return self._send(400, {"error": "كمية القطعة لازم تكون أكبر من صفر"})
            stock_now = {r[1]: float(r[2] or 0) for r in bot.list_parts()}
            if stock_part not in stock_now:
                return self._send(404, {"error": "القطعة مش موجودة في المخزون"})
            if stock_now[stock_part] < stock_qty:
                return self._send(400, {"error": "المتاح في المخزون %s بس" % format(stock_now[stock_part], ",.2f")})
        technician = (data.get("technician") or "").strip()
        report_date = (data.get("date") or "").strip() or bot._today_day().strftime("%Y-%m-%d")
        report_id = bot.add_maintenance_report(customer_id, equipment, problem, solution,
                                               parts, technician, report_date)
        if not report_id:
            return self._send(400, {"error": "مش قادر أحفظ التقرير"})
        if stock_part:
            used = ("%s ×%s" % (stock_part, ("%g" % stock_qty)))
            merged = (parts + " · " + used).strip(" ·") if parts else used
            try:
                bot.upsert_part(stock_part, -stock_qty)
                with bot.db() as conn:
                    conn.execute("UPDATE maintenance_reports SET parts=? WHERE id=? AND tenant_id=?",
                                 (merged, report_id, auth["workspace_id"]))
                    conn.commit()
            except Exception:
                traceback.print_exc()
        try:
            bot.log_action(auth["user_id"], "add_maintenance_report", "maintenance_report", report_id)
        except Exception:
            pass
        with bot.db() as conn:
            if offline_id:
                conn.execute("UPDATE maintenance_reports SET offline_id=? WHERE id=? AND tenant_id=?",
                             (offline_id, report_id, auth["workspace_id"]))
                conn.commit()
            if data.get("lat") is not None or data.get("at"):
                pro3_features.set_meta(conn, auth["workspace_id"], report_id,
                                       data.get("lat"), data.get("lon"), data.get("at"))
        return self._send(200, {"id": report_id, "date": report_date,
                                "pdf": "/api/reports/%d/pdf" % report_id})

    def _reports(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        try:
            customer_id = int(query.get("customer_id", ["0"])[0])
        except ValueError:
            customer_id = 0
        if not customer_id:
            return self._send(400, {"error": "اختار عميل الأول عشان تشوف تقاريره."})
        customer = bot.get_customer(customer_id)
        if not customer:
            return self._send(404, {"error": "العميل مش موجود"})
        rows = bot.get_maintenance_reports(customer_id)
        items = [{"id": r[0], "equipment": r[1] or "", "problem": r[2] or "",
                  "solution": r[3] or "", "parts": r[4] or "",
                  "technician": r[5] or "", "date": r[6] or "",
                  "signed": bool(bot.get_report_signature(r[0]))} for r in rows]
        return self._send(200, {
            "customer": " - ".join(x for x in (customer[1], customer[2]) if x) or "غير مسجل",
            "customer_id": customer_id,
            "items": items,
        })

    def _report_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            row = conn.execute("SELECT customer_id FROM maintenance_reports WHERE id=? AND tenant_id=?",
                               (report_id, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "التقرير مش موجود"})
        customer = bot.get_customer(row[0])
        report = None
        for candidate in bot.get_maintenance_reports(row[0]):
            if candidate[0] == report_id:
                report = candidate
                break
        if not customer or not report:
            return self._send(404, {"error": "التقرير مش موجود"})
        with bot.db() as conn:
            checks = pro7_features.report_checks(conn, auth["workspace_id"], report_id)
        # بنود القائمة متخزنة بمفاتيح (check.*)، وبنعرضها بلغة الـPDF المطلوبة.
        lang = self._pdf_lang()
        checks = [dict(c, label=pro7_features.check_label(c.get("label"), lang)) for c in checks]
        with bot.db() as conn:
            photo_rows = pro_features.list_visit_photos(conn, auth["workspace_id"], report_id)
            meta = pro3_features.get_meta(conn, auth["workspace_id"], report_id) or {}
        photos = [{"path": str(pro_features.photo_path(row["file"])),
                   "caption": row.get("caption") or ""} for row in photo_rows]
        buffer = bot.create_maintenance_pdf(customer, report,
                                           signature_path=bot.get_report_signature(report_id),
                                           photos=photos, meta=meta, checks=checks, language=lang)
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="report-%s.pdf"' % report_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _errors(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "شاشة الأخطاء لمسؤول المنصة بس"})
        stats = bot.error_stats(30)
        items = [{"where": r[1], "message": r[2], "times": r[3],
                  "last_at": r[4], "first_at": r[5]} for r in stats]
        recent = [{"id": r[0], "where": r[3], "message": r[4], "at": r[5]}
                  for r in bot.recent_errors(20)]
        return self._send(200, {"items": items, "recent": recent})

    def _clear_errors(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "مسح الأخطاء لمسؤول المنصة بس"})
        bot.clear_errors()
        return self._send(200, {"ok": True})

    def _is_owner(self, auth):
        """صلاحيات صاحب الشغل: صاحب مساحة العمل أو مسؤول المنصة. مش بتتوسّع لحد تاني."""
        if bot.workspace_role(auth["workspace_id"], auth["user_id"]) == "owner":
            return True
        return bot.is_bot_admin(auth["user_id"])

    def _staff(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        rows = bot.list_workspace_members(auth["workspace_id"])
        members = bot.list_workspace_members_full(auth["workspace_id"])
        me_role = bot.workspace_role(auth["workspace_id"], auth["user_id"])
        plan = bot.workspace_plan(auth["workspace_id"]) or {}
        return self._send(200, {
            "items": members,
            "me_role": me_role,
            "me_id": auth["user_id"],
            "is_owner": self._is_owner(auth),
            "owner_unlimited": bot.is_platform_owner_workspace(auth["workspace_id"]),
            "owners": len([r for r in rows if str(r[1]) == "owner"]),
            "max_users": (plan.get("limits") or {}).get("max_users"),
        })

    def _staff_invite(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "الكود ده لصاحب مساحة العمل بس"})
        plan = bot.workspace_plan(auth["workspace_id"]) or {}
        max_users = int((plan.get("limits") or {}).get("max_users") or 0)
        members = bot.list_workspace_members(auth["workspace_id"])
        if not bot.is_platform_owner_workspace(auth["workspace_id"]) and max_users and len(members) >= max_users:
            return self._send(403, {"error": "الباقة الحالية بتسمح بـ %d مستخدم بس. ارقّي الباقة عشان تضيف حد." % max_users})
        code = bot.create_invite(auth["user_id"])
        if not code:
            return self._send(400, {"error": "مش قادر أعمل كود دعوة"})
        return self._send(200, {"code": code,
                                "how": "افتح البرنامج واختار «عندي كود دعوة من صاحب الشغل» واكتب الكود: " + code})

    def _staff_role(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "تغيير الصلاحيات لصاحب مساحة العمل بس"})
        data = self._json_body()
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم المستخدم غير صحيح"})
        role = (data.get("role") or "").strip()
        ok, message = bot.set_member_role(auth["workspace_id"], user_id, role)
        if not ok:
            return self._send(400, {"error": message})
        return self._send(200, {"ok": True, "message": message,
                                "role": bot.workspace_role(auth["workspace_id"], user_id)})

    def _staff_remove(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "شيل الأعضاء لصاحب مساحة العمل بس"})
        data = self._json_body()
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم المستخدم غير صحيح"})
        ok, message = bot.set_member_status(auth["workspace_id"], user_id, "suspended", auth["user_id"])
        if not ok:
            return self._send(400, {"error": message})
        return self._send(200, {"ok": True, "message": message})

    def _staff_status(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "إيقاف الأعضاء لصاحب مساحة العمل بس"})
        data = self._json_body()
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم المستخدم غير صحيح"})
        status = (data.get("status") or "").strip().lower()
        ok, message = bot.set_member_status(auth["workspace_id"], user_id, status, auth["user_id"])
        if not ok:
            return self._send(400, {"error": message})
        try:
            with bot.db() as conn:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                                 "staff_suspend" if status == "suspended" else "staff_restore",
                                 "member", user_id)
        except Exception:
            pass
        return self._send(200, {"ok": True, "message": message, "status": status})

    def _share(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = path.split("/")
        try:
            kind = parts[2]
            item_id = int(parts[3])
        except (IndexError, ValueError):
            return self._send(400, {"error": "طلب غير صحيح"})
        workspace_id = auth["workspace_id"]
        remaining = None
        if kind == "quotes":
            with bot.db() as conn:
                row = conn.execute(
                    "SELECT customer_id,quote_date,total FROM quote_headers WHERE id=? AND tenant_id=?",
                    (item_id, workspace_id)).fetchone()
            if not row:
                return self._send(404, {"error": "عرض السعر مش موجود"})
            label, customer_id, item_date, total = "عرض سعر", row[0], row[1], float(row[2] or 0)
        elif kind == "invoices":
            with bot.db() as conn:
                row = conn.execute(
                    """SELECT i.customer_id,i.invoice_date,i.total,
                              COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                        WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0)
                       FROM invoices i WHERE i.id=? AND i.tenant_id=?""",
                    (item_id, workspace_id)).fetchone()
            if not row:
                return self._send(404, {"error": "الفاتورة مش موجودة"})
            label, customer_id, item_date, total = "فاتورة", row[0], row[1], float(row[2] or 0)
            remaining = round(total - float(row[3] or 0), 2)
        else:
            return self._send(404, {"error": "مش موجود"})
        customer = bot.get_customer(customer_id)
        if not customer:
            return self._send(404, {"error": "العميل مش موجود"})
        company = (bot.workspace_plan(workspace_id) or {}).get("name") or ""
        lines = ["%s رقم %d" % (label, item_id)]
        if company:
            lines.append("من " + company)
        if item_date:
            lines.append("التاريخ: " + str(item_date))
        lines.append("الإجمالي: %s جنيه" % format(total, ",.2f"))
        if remaining is not None:
            lines.append("المتبقي: %s جنيه" % format(remaining, ",.2f"))
        try:
            with bot.db() as conn:
                token = pro_features.create_share(conn, workspace_id,
                                                  "invoice" if kind == "invoices" else "quote",
                                                  item_id)
            host = self.headers.get("Host") or ""
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            cf = (self.headers.get("CF-Visitor") or "").lower()
            scheme = "https" if (proto == "https" or '"scheme":"https"' in cf.replace(" ", "")) else "http"
            if host:
                lines.append("تقدر تشوفها من هنا: %s://%s/s/%s" % (scheme, host, token))
        except Exception:
            pass
        text = "\n".join(lines)
        phone = self._wa_phone(customer[3])
        wa_url = ""
        if phone:
            wa_url = "https://wa.me/%s?text=%s" % (phone, urllib.parse.quote(text))
        return self._send(200, {
            "kind": kind,
            "id": item_id,
            "customer": " - ".join(x for x in (customer[1], customer[2]) if x) or "غير مسجل",
            "phone": customer[3] or "",
            "wa_phone": phone,
            "text": text,
            "wa_url": wa_url,
            "pdf": "/api/%s/%d/pdf" % (kind, item_id),
        })

    def _base_url(self):
        """عنوان البرنامج من بره — MAINTPRO_PUBLIC_URL لو متحدد، وإلا من الطلب نفسه."""
        env = (os.getenv("MAINTPRO_PUBLIC_URL") or "").strip().rstrip("/")
        if env:
            return env
        host = (self.headers.get("Host") or "").strip()
        if not host:
            return ""
        proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip() or "http"
        return "%s://%s" % (proto, host)

    @staticmethod
    def _wa_phone(raw):
        """بيرجّع الرقم بصيغة واتساب الدولية. بيقبل 0100…، 100…، +20…، 0020…، ومسافات وشرط."""
        digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
        if not digits:
            return ""
        if digits.startswith("00"):
            digits = digits[2:]
        if digits.startswith("0"):
            digits = "20" + digits[1:]
        elif len(digits) == 10 and digits[0] == "1":
            # موبايل مصري من غير الصفر — نضيف كود البلد
            digits = "20" + digits
        return digits if len(digits) >= 8 else ""

    def _customer(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        try:
            customer_id = int(path.split("/")[-1])
        except ValueError:
            return self._send(400, {"error": "رقم العميل غلط"})
        row = bot.get_customer(customer_id)
        if not row:
            return self._send(404, {"error": "العميل مش موجود"})
        return self._send(200, {"id": row[0], "company": row[1] or "", "name": row[2] or "",
                                "phone": row[3] or "", "address": row[4] or ""})

    def _update_customer(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        try:
            customer_id = int(path.split("/")[-1])
        except ValueError:
            return self._send(400, {"error": "رقم العميل غلط"})
        row = bot.get_customer(customer_id)
        if not row:
            return self._send(404, {"error": "العميل مش موجود"})
        data = self._json_body()
        changed = []
        for field in ("company", "name", "phone", "address"):
            if field not in data:
                continue
            value = (data.get(field) or "").strip()
            if field in ("company", "name") and not value:
                return self._send(400, {"error": "اسم الشركة والعميل مينفعش يكونوا فاضيين"})
            if bot.update_customer(customer_id, field, value):
                changed.append(field)
        if not changed:
            return self._send(400, {"error": "مفيش تغيير"})
        try:
            bot.log_action(auth["user_id"], "update_customer", "customer", customer_id)
        except Exception:
            pass
        fresh = bot.get_customer(customer_id)
        return self._send(200, {"ok": True, "changed": changed, "id": customer_id,
                                "company": fresh[1] or "", "name": fresh[2] or "",
                                "phone": fresh[3] or "", "address": fresh[4] or ""})

    def _add_customer(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        company = (data.get("company") or "").strip()
        name = (data.get("name") or "").strip()
        phone = (data.get("phone") or "").strip()
        address = (data.get("address") or "").strip()
        if not (company or name):
            return self._send(400, {"error": "اكتب اسم الشركة أو اسم العميل على الأقل"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "customer_edit"):
                return self._send(403, {"error": "مالكش صلاحية إضافة عملاء."})
        new_id = bot.add_customer(company, name, phone, address)
        with bot.db() as conn:
            if new_id and (data.get("tax_id") or data.get("cr_no")):
                conn.execute("UPDATE customers SET tax_id=?, cr_no=? WHERE id=? AND tenant_id=?",
                             ((data.get("tax_id") or "").strip(), (data.get("cr_no") or "").strip(),
                              new_id, auth["workspace_id"]))
                conn.commit()
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "add_customer",
                             "customer", 0)
        return self._send(200, {"ok": True, "id": new_id})

    def _quotes(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        try:
            customer_id = int(query.get("customer_id", ["0"])[0])
        except ValueError:
            customer_id = 0
        if not customer_id:
            return self._send(400, {"error": "اختار عميل الأول عشان تشوف تقاريره."})
        if not bot.get_customer(customer_id):
            return self._send(404, {"error": "العميل مش موجود"})
        rows = bot.get_quotes(customer_id)
        return self._send(200, {"items": [
            {"id": r[0], "date": r[1], "total": float(r[2] or 0)} for r in rows
        ]})

    def _open_quotes(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            items = pro10_features.open_quotes(conn, auth["workspace_id"])
        total = round(sum(i["total"] for i in items), 2)
        return self._send(200, {"items": items, "count": len(items), "total": total})

    def _create_quote(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        data = self._json_body()
        try:
            customer_id = int(data.get("customer_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار العميل الأول"})
        if not bot.get_customer(customer_id):
            return self._send(404, {"error": "العميل مش موجود"})
        if not bot.can_create_quote(auth["workspace_id"]):
            return self._send(402, {"error": bot.plan_blocked_message(auth["workspace_id"])})
        items = []
        for raw in (data.get("items") or []):
            description = str(raw.get("description") or "").strip()
            try:
                quantity = float(raw.get("quantity") or 0)
                price = float(raw.get("unit_price") or 0)
            except (TypeError, ValueError):
                continue
            if not description or quantity <= 0 or price < 0:
                continue
            item = {"description": description,
                    "quantity": Decimal(str(quantity)),
                    "unit_price": Decimal(str(price))}
            if raw.get("cost") not in (None, ""):
                try:
                    item["cost"] = Decimal(str(raw.get("cost")))
                except (TypeError, ValueError, ArithmeticError):
                    pass
            items.append(item)
        if not items:
            return self._send(400, {"error": "ضيف بند واحد على الأقل بوصف وكمية وسعر"})
        quote_date = (data.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
        quote_id, total = bot.save_quote(customer_id, items, quote_date)
        try:
            bot.log_action(auth["user_id"], "save_quote", "quote", quote_id)
        except Exception:
            pass
        return self._send(200, {"id": quote_id, "total": float(total), "date": quote_date})


    def _invoices(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        customer_id = 0
        if query.get("customer_id"):
            try:
                customer_id = int(query["customer_id"][0])
            except ValueError:
                customer_id = 0
        q = (query.get("q") or [""])[0].strip()
        sql = """SELECT i.id, i.customer_id, c.company, c.name, i.invoice_date, i.due_date,
                        i.total, i.status,
                        COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                  WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0),
                        COALESCE((SELECT SUM(cn.amount) FROM credit_notes cn
                                  WHERE cn.invoice_id=i.id AND cn.tenant_id=i.tenant_id),0)
                 FROM invoices i JOIN customers c ON c.id=i.customer_id
                 WHERE i.tenant_id=?"""
        params = [auth["workspace_id"]]
        if customer_id:
            sql += " AND i.customer_id=?"
            params.append(customer_id)
        if q:
            like = "%" + q + "%"
            sql += (" AND (CAST(i.id AS TEXT) LIKE ? OR c.company LIKE ? OR c.name LIKE ?"
                    " OR i.invoice_date LIKE ? OR c.phone LIKE ?)")
            params.extend([like, like, like, like, like])
        sql += " ORDER BY i.id DESC LIMIT 500"
        with bot.db() as conn:
            rows = conn.execute(sql, params).fetchall()
        items = []
        for row in rows:
            total = float(row[6] or 0)
            paid = float(row[8] or 0)
            credited = float(row[9] or 0)
            items.append({"id": row[0], "customer_id": row[1],
                          "customer": " - ".join(x for x in (row[2], row[3]) if x) or "غير مسجل",
                          "date": row[4], "due": row[5] or "", "total": total, "paid": paid,
                          "credited": credited,
                          "remaining": round(total - paid - credited, 2), "status": row[7]})
        if items:
            with bot.db() as conn:
                for it in items:
                    pay_rows = conn.execute(
                        """SELECT id, amount, payment_date, COALESCE(method,'') FROM invoice_payments
                           WHERE invoice_id=? AND tenant_id=? ORDER BY id""",
                        (it["id"], auth["workspace_id"])).fetchall()
                    it["payments"] = [{"id": r[0], "amount": float(r[1] or 0), "date": r[2],
                                       "method": r[3]} for r in pay_rows]
        return self._send(200, {"items": items})

    def _create_invoice(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        data = self._json_body()
        try:
            quote_id = int(data.get("quote_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم عرض السعر مطلوب"})
        invoice_id, message = bot.create_invoice_from_quote(quote_id, auth["user_id"])
        if not invoice_id:
            if message == bot.INVOICE_PROFILE_REQUIRED:
                return self._send(409, {"code": "invoice_company_required", "error": message})
            return self._send(404, {"error": message or "تعذر إنشاء الفاتورة"})
        return self._send(200, {"id": invoice_id, "note": message or ""})

    def _add_payment(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        data = self._json_body()
        try:
            invoice_id = int(data.get("invoice_id"))
            amount = Decimal(str(data.get("amount")))
        except (TypeError, ValueError, ArithmeticError):
            return self._send(400, {"error": "رقم الفاتورة والمبلغ مطلوبين"})
        method = (data.get("method") or "نقدي").strip()[:40]
        ok, message = bot.record_payment(invoice_id, amount, auth["user_id"], method)
        if not ok:
            return self._send(400, {"error": message})
        try:
            bot.log_action(auth["user_id"], "add_payment", "invoice", invoice_id)
        except Exception:
            pass
        try:
            with bot.db() as conn:
                box_in = data.get("box_id")
                if box_in not in (None, "", 0):
                    try:
                        box_in = int(box_in)
                    except (TypeError, ValueError):
                        box_in = None
                    if box_in is not None and conn.execute(
                            "SELECT 1 FROM treasury WHERE id=? AND tenant_id=?",
                            (box_in, auth["workspace_id"])).fetchone() is None:
                        box_in = None
                else:
                    box_in = None
                box_id = pro4_features.move(conn, auth["workspace_id"], box_in, "in",
                                            float(amount), "payment", invoice_id, method)
                # بنربط الخزنة بأول دفعة لسه من غير خزنة، مش «آخر صف» —
                # عشان دفعتين متزامنتين على نفس الفاتورة مايربطوش نفس الصف.
                row = conn.execute("""SELECT id FROM invoice_payments
                                      WHERE invoice_id=? AND tenant_id=?
                                        AND (box_id IS NULL OR box_id='')
                                      ORDER BY id DESC LIMIT 1""",
                                   (invoice_id, auth["workspace_id"])).fetchone()
                if row:
                    conn.execute("UPDATE invoice_payments SET box_id=? WHERE id=? AND tenant_id=?",
                                 (box_id, row[0], auth["workspace_id"]))
                    conn.commit()
        except Exception:
            pass
        return self._send(200, {"ok": True, "message": message})

    def _invoice_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            invoice_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الفاتورة غلط"})
        with bot.db() as conn:
            row = conn.execute("""SELECT id, quote_id, customer_id, invoice_date, total
                                  FROM invoices WHERE id=? AND tenant_id=?""",
                               (invoice_id, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "الفاتورة مش موجودة"})
        with bot.db() as conn:
            profile = pro_features.get_profile(conn, auth["workspace_id"])
        if bot.missing_invoice_fields(profile):
            return self._send(409, {"code": "invoice_company_required", "error": bot.INVOICE_PROFILE_REQUIRED})
        customer = bot.get_customer(row[2])
        items = [{"description": d, "quantity": q, "unit_price": p, "total": t}
                 for d, q, p, t in bot.get_quote_items(row[1])]
        buffer = bot.create_invoice_pdf(customer, row[0], row[1], items, row[3], row[4],
                                         language=self._pdf_lang(), profile=profile)
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="invoice-%s.pdf"' % invoice_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _quote_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            quote_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم عرض السعر غلط"})
        with bot.db() as conn:
            row = conn.execute("""SELECT id, customer_id, quote_date, total FROM quote_headers
                                  WHERE id=? AND tenant_id=?""",
                               (quote_id, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "عرض السعر مش موجود"})
        customer = bot.get_customer(row[1])
        items = [{"description": d, "quantity": q, "unit_price": p, "total": t}
                 for d, q, p, t in bot.get_quote_items(quote_id)]
        buffer = bot.create_quote_pdf(customer, quote_id, items, row[2], row[3],
                                      language=self._pdf_lang())
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="quote-%s.pdf"' % quote_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _ai_product(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.plan_allows(auth["workspace_id"], "ai"):
            return self._send(403, {"error": "البحث بالذكاء الاصطناعي متاح في الباقة المدفوعة. فعّل باقة من /plan."})
        data = self._json_body()
        query = (data.get("query") or "").strip()
        image = (data.get("image") or "").strip()
        if image.startswith("data:") and "," in image:
            image = image.split(",", 1)[1]
        mime = (data.get("mime") or "image/jpeg").strip() or "image/jpeg"
        if len(query) < 2 and not image:
            return self._send(400, {"error": "اكتب اسم المنتج أو حط صورته."})
        if image and len(image) > 6_000_000:
            return self._send(400, {"error": "الصورة كبيرة أوي. جرّب صورة أصغر."})
        if not bot.gemini_enabled():
            return self._send(400, {"error": "مفتاح Gemini مش مضبوط على السيرفر. ضيف GEMINI_API_KEY وشغّل السيرفر تاني."})
        try:
            answer = bot.ai_product_info(query, image_b64=image, image_mime=mime)
        except Exception as exc:
            try:
                bot.log_error("ai_product", exc)
            except Exception:
                pass
            return self._send(502, {"error": "الذكاء الاصطناعي مش راد دلوقتي. جرّب تاني بعد شوية."})
        return self._send(200, {"query": query, "answer": answer})

    def _field(self):
        """شاشة الفني: زيارات النهاردة والمتأخرة، مفلترة على الفني اللي داخل."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        tenant = auth["workspace_id"]
        me_id = int(auth["user_id"])
        is_owner = self._is_owner(auth)
        visits = []
        for row in bot.contracts_by_workspace(tenant):
            days = bot._days_left(row[5])
            if days is None or days > 0:
                continue
            assigned_to = row[13] if len(row) > 13 else None
            if not is_owner and assigned_to not in (None, me_id):
                continue
            customer = bot.get_customer(row[1])
            visits.append({
                "contract_id": row[0],
                "customer_id": row[1],
                "customer": bot._contract_who(row),
                "phone": (customer[3] if customer else "") or "",
                "equipment": row[3] or "",
                "site": row[2] or "",
                "next_due": row[5],
                "late_days": abs(days),
                "technician_id": assigned_to,
                "technician": (row[14] if len(row) > 14 else "") or "",
            })
        visits.sort(key=lambda item: -item["late_days"])
        today = bot._today_day().strftime("%Y-%m-%d")
        with bot.db() as conn:
            reports_today = conn.execute(
                "SELECT COUNT(*) FROM maintenance_reports WHERE tenant_id=? AND report_date=?",
                (tenant, today)).fetchone()[0]
        team = []
        if is_owner:
            for member in bot.list_members_named(tenant):
                team.append({"user_id": member[0], "role": member[1],
                             "name": member[3] or ("فني " + str(member[0])[-4:])})
        return self._send(200, {
            "visits": visits,
            "reports_today": reports_today,
            "today": today,
            "is_owner": is_owner,
            "me": {"user_id": me_id, "name": bot.member_name(tenant, me_id)},
            "team": team,
        })

    def _assign_contract(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "تعيين الزيارة للفني لصاحب الشغل بس."})
        parts = [piece for piece in path.split("/") if piece]
        try:
            contract_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العقد غلط"})
        data = self._json_body()
        technician_id = data.get("technician_id")
        if technician_id in ("", 0, "0"):
            technician_id = None
        if technician_id is not None:
            try:
                technician_id = int(technician_id)
            except (TypeError, ValueError):
                return self._send(400, {"error": "اختار فني صحيح"})
        if not bot.assign_contract(auth["workspace_id"], contract_id, technician_id):
            return self._send(404, {"error": "العقد أو الفني مش موجود"})
        row = bot.get_contract(contract_id)
        if technician_id is not None and row is not None:
            try:
                who = bot._contract_who(row)
                equipment = row[3] or ""
                due = row[5] or ""
                days = bot._days_left(due)
                late = (" — متأخرة %d يوم" % abs(days)) if days is not None and days < 0 else ""
                bot.queue_notification(auth["workspace_id"], technician_id,
                                       "عيّن لك زيارة جديدة:\n%s — %s\nميعادها %s%s\n\n"
                                       "افتح التطبيق ← زيارات النهاردة." % (who, equipment, due, late))
            except Exception:
                pass
        return self._send(200, {"id": contract_id,
                                "technician_id": row[13] if len(row) > 13 else None,
                                "technician": (row[14] if len(row) > 14 else "") or ""})

    def _my_name(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        name = (data.get("name") or "").strip()
        if len(name) < 2:
            return self._send(400, {"error": "اكتب اسمك (حرفين على الأقل)."})
        if not bot.set_member_name(auth["workspace_id"], auth["user_id"], name):
            return self._send(404, {"error": "مش لاقي عضويتك في مساحة العمل"})
        return self._send(200, {"name": name})

    def _customers(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        query = (qs.get("q", [""])[0] or "").strip().lower()
        include_archived = (qs.get("archived", ["0"])[0] or "0") in ("1", "true", "yes")
        rows = bot.get_customers(include_archived=include_archived)
        items = []
        for r in rows:
            item = {"id": r[0], "company": r[1] or "", "name": r[2] or "", "phone": r[3] or ""}
            if query and query not in (" ".join([item["company"], item["name"], item["phone"]])).lower():
                continue
            items.append(item)
        return self._send(200, {"items": items, "count": len(items)})


    # ---------- ميزات .36 ----------
    def _activity(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            items = pro_features.activity_list(conn, auth["workspace_id"], 80)
        return self._send(200, {"items": items})

    def _company_get(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            prof = pro_features.get_profile(conn, auth["workspace_id"])
        return self._send(200, prof)

    def _company_save(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "settings_edit"):
                return self._send(403, {"error": "مالكش صلاحية تغيير إعدادات الشركة."})
        data = self._json_body()
        with bot.db() as conn:
            prof, err = pro_features.save_profile(conn, auth["workspace_id"], data)
        if err:
            return self._send(400, {"error": err})
        return self._send(200, prof)

    def _invoice_company_save(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "settings_edit"):
                return self._send(403, {"error": "مالكش صلاحية تغيير إعدادات الشركة."})
        data = self._json_body()
        if not isinstance(data, dict) or any(not isinstance(data.get(key), str)
                                             for key in ("tax_id", "address", "company_phone")):
            return self._send(400, {"error": "راجع بيانات الشركة."})
        tax, address, phone = (data["tax_id"].strip()[:40], data["address"].strip()[:240],
                               data["company_phone"].strip()[:40])
        if not tax or not address:
            return self._send(400, {"error": bot.INVOICE_PROFILE_REQUIRED})
        with bot.db() as conn:
            conn.execute("""UPDATE workspaces SET tax_id=?, address=?,
                             company_phone=CASE WHEN ?='' THEN company_phone ELSE ? END WHERE id=?""",
                         (tax, address, phone, phone, auth["workspace_id"]))
        return self._send(200, {"ok": True})

    def _password_change(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        with bot.db() as conn:
            err = pro_features.change_password(conn, auth["user_id"], data.get("old") or "",
                                               data.get("new") or "")
            if not err:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"], "password", "member",
                                 auth["user_id"])
        if err:
            return self._send(400, {"error": err})
        return self._send(200, {"ok": True})

    def _customers_import(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "customer_edit"):
                return self._send(403, {"error": "مالكش صلاحية إضافة أو تعديل عملاء."})
        data = self._json_body()
        with bot.db() as conn:
            result, err = pro_features.import_customers_csv(
                conn, auth["workspace_id"], data.get("csv") or "", auth["user_id"])
        if err:
            return self._send(400, {"error": err})
        return self._send(200, result)

    def _backups_list(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "النسخ الاحتياطية الكاملة لمسؤول المنصة بس. لتصدير بيانات شركتك استخدم تبويب التصدير."})
        return self._send(200, {"items": pro_features.list_backups()})

    def _backup_now(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        # النسخة دي ملف قاعدة البيانات كله (كل الشركات)، فمش من حق أي مستخدم يشغّلها.
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "النسخ الاحتياطية الكاملة لمسؤول المنصة بس. لتصدير بيانات شركتك استخدم تبويب التصدير."})
        path, err = pro_features.make_full_backup(bot.DB_NAME, keep=10,
                                                  build=getattr(bot, "BUILD", ""))
        if err:
            return self._send(400, {"error": err})
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "backup", "db", 0)
        return self._send(200, {"ok": True, "name": path.name, "kind": "full",
                                "items": pro_features.list_backups()})

    def _tenant_backups_list(self):
        """نسخ الشركة اللي في مجلدها هي بس + إجمالي المساحة اللي واخداها."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "نسخة الشركة لصاحب مساحة العمل بس"})
        with bot.db() as conn:
            payload = pro13_features.list_tenant_backups(conn, auth["workspace_id"])
        return self._send(200, payload)

    def _tenant_backup_now(self):
        """نسخة كاملة لشركة صاحب الجلسة بس: صفوفها في كل الجداول + صورها + توقيعاتها."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "نسخة الشركة لصاحب مساحة العمل بس"})
        with bot.db() as conn:
            path, err = pro13_features.make_tenant_backup(
                conn, bot.DB_NAME, auth["workspace_id"], build=getattr(bot, "BUILD", ""),
                photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
            if not err and path:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                                 "tenant_backup", "db", 0)
        if err or not path or not Path(path).is_file():
            return self._send(500, {"error": err or "مش قادر أعمل نسخة احتياطية دلوقتي"})
        raw = Path(path).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-MaintPro-Backup-Name", Path(path).name)
        self.send_header("Content-Disposition",
                         'attachment; filename="maintpro-tenant-%s.zip"'
                         % datetime.now().strftime("%Y-%m-%d-%H%M"))
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _tenant_restore_body(self, auth, safety, info):
        """رد الاسترجاع: الأرقام اللي رجعت، وتحذير لو حساب اللي داخل مش في النسخة."""
        body = {"ok": True, "safety_copy": safety.name if safety else ""}
        if info:
            body.update({key: info.get(key) for key in
                         ("kind", "tenant", "rows", "photos", "signatures", "members",
                          "members_skipped", "created_workspace", "warning")})
        with bot.db() as conn:
            still = conn.execute("SELECT 1 FROM workspace_members WHERE telegram_user_id=? "
                                 "AND workspace_id=?",
                                 (auth["user_id"], auth["workspace_id"])).fetchone()
        if not still:
            body["reauth"] = True
            extra = ("الحساب اللي داخل بيه مش في النسخة دي، فمحتاج تسجّل دخول "
                     "بحساب الشركة اللي جوه النسخة.")
            body["warning"] = ((body.get("warning") or "") + " " + extra).strip()
        return body

    def _tenant_backup_restore(self):
        """استرجاع نسخة شركة واحدة جوّه مساحة الجلسة بس.

        مبيشترطش إن النسخة تكون من نفس المساحة (جهاز جديد/حساب جديد لصاحب الشغل),
        بس مستحيل يكتب في مساحة تانية: مساحة الكتابة هي مساحة اللي عامل login.
        """
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "استرجاع النسخة لصاحب مساحة العمل بس"})
        data = self._json_body()
        safety, err, info = pro13_features.restore_tenant_backup(
            bot.DB_NAME, auth["workspace_id"], data.get("name") or "",
            photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
        if err:
            return self._send(400, {"error": err})
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                             "tenant_restore", "db", 0)
        return self._send(200, self._tenant_restore_body(auth, safety, info))

    def _tenant_backup_upload(self):
        """استرجاع نسخة شركة من ملف على جهاز المستخدم (فلاشة أو جهاز جديد).

        الملف بيتقرا على قطع في مجلد نسخ الشركة، وبعد التحقق بيتساب هناك كنسخة عادية،
        والكتابة بتبقى جوّه مساحة الجلسة بس. ملف مرفوض بيتشال من الجهاز.
        """
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "استرجاع النسخة لصاحب مساحة العمل بس"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return self._send(400, {"error": "الملف فاضي."})
        if length > self.MAX_UPLOAD_BYTES:
            self.close_connection = True
            return self._send(413, {"error": "الملف أكبر من ٣٢٠ ميجا."})
        with bot.db() as conn:
            uid = pro13_features.workspace_uid(conn, auth["workspace_id"])
        folder = pro13_features.tenant_dir(uid)
        target = pro13_features.backup_name(folder)
        written = 0
        try:
            with open(str(target), "wb") as handle:
                while written < length:
                    chunk = self.rfile.read(min(1 << 20, length - written))
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
            if written != length:
                raise IOError("الملف وصل ناقص")
            safety, err, info = pro13_features.restore_tenant(
                bot.DB_NAME, target, workspace_id=auth["workspace_id"],
                photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
        except Exception as exc:
            try:
                target.unlink()
            except OSError:
                pass
            return self._send(400, {"error": "فشل رفع النسخة: %s" % exc})
        if err:
            try:
                target.unlink()
            except OSError:
                pass
            return self._send(400, {"error": err})
        pro13_features.prune_tenant_backups(folder, protect=target)
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                             "tenant_restore", "upload", 0)
        body = self._tenant_restore_body(auth, safety, info)
        body["name"] = target.name
        return self._send(200, body)

    def _backup_restore(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not bot.is_bot_admin(auth["user_id"]):
            return self._send(403, {"error": "الاسترجاع الكامل لمسؤول المنصة بس — لأنه بيرجّع بيانات كل الشركات."})
        with bot.db() as conn:
            row = conn.execute("SELECT role FROM workspace_members WHERE telegram_user_id=? AND workspace_id=?",
                               (auth["user_id"], auth["workspace_id"])).fetchone()
        if not row or (row[0] or "") != "owner":
            return self._send(403, {"error": "الاسترجاع لصاحب الحساب بس."})
        data = self._json_body()
        safety, err, info = pro_features.restore_backup(
            bot.DB_NAME, data.get("name") or "",
            photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
        if err:
            return self._send(400, {"error": err})
        body = {"ok": True, "safety_copy": safety.name if safety else ""}
        if info:
            body["kind"] = info.get("kind")
            body["photos"] = info.get("photos", 0)
            body["signatures"] = info.get("signatures", 0)
            if info.get("warning"):
                body["warning"] = info["warning"]
        return self._send(200, body)

    def _share_create(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        data = self._json_body()
        kind = data.get("kind")
        if kind not in ("invoice", "quote"):
            return self._send(400, {"error": "نوع المستند غلط"})
        try:
            entity_id = int(data.get("id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "رقم المستند غلط"})
        table = "invoices" if kind == "invoice" else "quote_headers"
        with bot.db() as conn:
            row = conn.execute("SELECT id FROM %s WHERE id=? AND tenant_id=?" % table,
                               (entity_id, auth["workspace_id"])).fetchone()
            if not row:
                return self._send(404, {"error": "المستند مش موجود"})
            token = pro_features.create_share(conn, auth["workspace_id"], kind, entity_id, 14)
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "share", kind, entity_id)
        return self._send(200, {"token": token, "path": "/s/" + token})

    def _public_accept(self):
        data = self._json_body()
        token = (data.get("token") or "").strip()
        if not token:
            return self._send(400, {"error": "الرابط غلط."})
        with bot.db() as conn:
            info, err = pro_features.resolve_share(conn, token)
        if err or info.get("kind") != "quote":
            return self._send(404, {"error": err or "الرابط مش لعرض سعر."})
        with bot.db() as conn:
            out, err = pro11_features.accept(conn, info["workspace_id"], info["entity_id"],
                                             data.get("name"))
        if err:
            return self._send(404, {"error": err})
        return self._send(200, out)

    # ---------- صفحة الفاتورة للعميل + «حوّلت المبلغ» ----------
    def _invoice_public(self, token):
        T = self._public_text()
        with bot.db() as conn:
            info, err = pro_features.resolve_share(conn, token)
            if err:
                return self._send(404, {"error": err})
            if info["kind"] != "invoice":
                return self._public_share(token)
            workspace_id = info["workspace_id"]
            bot.CURRENT_TENANT.set(int(workspace_id))
            row = conn.execute("""SELECT i.id, i.quote_id, i.customer_id, i.invoice_date, i.total,
                                         COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                                   WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0)
                                  FROM invoices i WHERE i.id=? AND i.tenant_id=?""",
                               (info["entity_id"], workspace_id)).fetchone()
            if not row:
                return self._send(404, {"error": "الفاتورة مش موجودة"})
            customer = bot.get_customer(row[2]) or ("", "", "", "", "")
            items = bot.get_quote_items(row[1])
            company = (bot.workspace_plan(workspace_id) or {}).get("name") or "MaintPro"
            claim = pro12_features.claim_state(conn, workspace_id, row[0])
        total = float(row[4] or 0)
        remaining = round(total - float(row[5] or 0), 2)
        money = (lambda v: "%s EGP" % format(v, ",.2f")) if T is PUBLIC_TEXT["en"] \
            else (lambda v: "%s جنيه" % format(v, ",.2f"))
        rows_html = "".join(
            "<tr><td>%s</td><td style='text-align:center'>%s</td>"
            "<td style='text-align:left'>%s</td></tr>" % (
                escape(str(d)), ("%g" % float(q)), format(float(p) * float(q), ",.2f"))
            for d, q, p, t in items)
        if not rows_html:
            rows_html = "<tr><td colspan='3' style='color:#6B7C93'>%s</td></tr>" % T["no_items_i"]
        if remaining <= 0:
            box = ('<div style="background:#E7F6EF;color:#0E7C5A;padding:14px;border-radius:12px;'
                   'font-weight:700;text-align:center">%s</div>' % T["paid_full"])
        elif claim:
            box = ('<div style="background:#FFF7E6;color:#8A5A00;padding:14px;border-radius:12px;'
                   'font-weight:700;text-align:center">%s</div>' % T["claimed"])
        else:
            box = ('<div id="payBox">'
                   '<div style="color:#5A6B80;font-size:14px;margin-bottom:8px">%s</div>'
                   '<input id="payName" placeholder="%s" style="width:100%%;box-sizing:border-box;padding:14px;'
                   'border:1.5px solid #E2E8F0;border-radius:12px;font-family:inherit;font-size:16px;margin-bottom:10px">'
                   '<input id="payNote" placeholder="%s" style="width:100%%;box-sizing:border-box;padding:14px;'
                   'border:1.5px solid #E2E8F0;border-radius:12px;font-family:inherit;font-size:16px;margin-bottom:10px">'
                   '<button id="payBtn" style="width:100%%;padding:16px;border:0;border-radius:14px;'
                   'background:#0E7C5A;color:#fff;font-family:inherit;font-size:17px;font-weight:800">%s</button>'
                   '<div id="payMsg" style="color:#B42318;font-size:14px;margin-top:10px"></div></div>' % (
                       T["claim_hint"], T["your_name"], T["note_ph"], T["claim_btn"]))
        html = """<!DOCTYPE html><html lang="%(lang)s" dir="%(dir)s"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>%(doc)s - %(company)s</title>
<style>body{margin:0;background:#F6F8FB;font-family:"Segoe UI",Tahoma,Arial,sans-serif;color:#1B2B3A;line-height:1.8}
.wrap{max-width:640px;margin:0 auto;padding:18px}
.card{background:#fff;border:1px solid #E3E9F0;border-radius:16px;padding:18px;margin-bottom:14px}
h1{font-size:20px;margin:0 0 4px}table{width:100%%;border-collapse:collapse;font-size:14px}
th,td{padding:9px 6px;border-bottom:1px solid #EEF2F7}th{background:#F2F6FB;font-size:13px}
.total{display:flex;justify-content:space-between;font-size:19px;font-weight:800;margin-top:12px}
a.pdf{display:block;text-align:center;padding:13px;border:1.5px solid #12324F;border-radius:12px;color:#12324F;
text-decoration:none;font-weight:700;margin-top:12px}</style></head><body><div class="wrap">
<div class="card"><h1>%(company)s</h1>
<div style="color:#5A6B80;font-size:14px">%(docno)s %(iid)s · %(date)s</div>
<div style="color:#5A6B80;font-size:14px">%(to)s%(cust)s</div></div>
<div class="card"><table><tr><th>%(item)s</th><th style="text-align:center">%(qty)s</th><th style="text-align:left">%(lt)s</th></tr>
%(rows)s</table>
<div class="total"><span>%(total)s</span><span>%(totalv)s</span></div>
<div class="total" style="color:#B42318"><span>%(remaining)s</span><span>%(remainingv)s</span></div>
<a class="pdf" href="/s/%(token)s/pdf">%(dl)s</a></div>
<div class="card">%(box)s</div>
</div>
<script>
var b=document.getElementById("payBtn");
if(b){ b.onclick=async function(){
  b.disabled=true; b.textContent="%(saving)s";
  try{
    var r=await fetch("/api/public/claim",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({token:"%(token)s",
        name:(document.getElementById("payName")||{}).value||"",
        note:(document.getElementById("payNote")||{}).value||""})});
    var d=await r.json();
    if(!r.ok) throw new Error(d.error||"%(err)s");
    document.getElementById("payBox").innerHTML='<div style="background:#FFF7E6;color:#8A5A00;padding:14px;border-radius:12px;font-weight:700;text-align:center">%(claimed)s</div>';
  }catch(e){ document.getElementById("payMsg").textContent=e.message; b.disabled=false; b.textContent="%(claim)s"; }
};}
</script></body></html>""" % {
            "lang": "en" if T is PUBLIC_TEXT["en"] else "ar", "dir": T["dir"],
            "doc": T["invoice_title"], "company": escape(company),
            "docno": T["invoice_no"], "iid": row[0], "date": str(row[3])[:10],
            "to": T["to"], "cust": '<span dir="auto">%s</span>' % escape(" ".join(x for x in (customer[2],) if x) or "—"),
            "item": T["item"], "qty": T["qty"], "lt": T["line_total"], "rows": rows_html,
            "total": T["total"], "totalv": money(total),
            "remaining": T["remaining"], "remainingv": money(max(remaining, 0)),
            "dl": T["download_invoice"], "token": token, "box": box,
            "saving": T["claiming"], "err": T["err_generic"], "claimed": T["claimed"],
            "claim": T["claim_btn"],
        }
        return self._send(200, html, "text/html; charset=utf-8")

    def _public_claim(self):
        data = self._json_body()
        token = (data.get("token") or "").strip()
        if not token:
            return self._send(400, {"error": "اللينك ناقص."})
        with bot.db() as conn:
            info, err = pro_features.resolve_share(conn, token)
            if err:
                return self._send(404, {"error": err})
            if info["kind"] != "invoice":
                return self._send(400, {"error": "اللينك ده مش فاتورة."})
            workspace_id = info["workspace_id"]
            bot.CURRENT_TENANT.set(int(workspace_id))
            result, message = pro12_features.claim(conn, workspace_id, info["entity_id"],
                                                   data.get("name"), data.get("amount"),
                                                   data.get("note"))
        if not result:
            return self._send(400, {"error": message})
        return self._send(200, result)

    def _claims(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            items = pro12_features.pending(conn, auth["workspace_id"])
        return self._send(200, {"items": items})

    def _claim_resolve(self, path, status):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            claim_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الطلب غلط"})
        with bot.db() as conn:
            info, message = pro12_features.resolve(conn, auth["workspace_id"], claim_id, status)
        if not info:
            return self._send(404, {"error": message})
        note = ""
        if status == "confirmed" and info["amount"] > 0:
            ok, msg = bot.record_payment(info["invoice_id"], info["amount"], auth["user_id"], "تحويل بنكي")
            note = "" if ok else (msg or "")
        try:
            bot.log_action(auth["user_id"], "claim_" + status, "invoice", info["invoice_id"])
        except Exception:
            pass
        return self._send(200, {"id": info["id"], "status": status, "note": note,
                                "invoice_id": info["invoice_id"]})

    def _public_text(self):
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        lang = (query.get("lang", [""])[0] or "").lower()
        return PUBLIC_TEXT["en" if lang.startswith("en") else "ar"]

    def _quote_landing(self, token, info, workspace_id, conn):
        T = self._public_text()
        row = conn.execute("SELECT id, customer_id, quote_date, total, COALESCE(accepted_at,''), "
                           "COALESCE(accepted_by,'') FROM quote_headers WHERE id=? AND tenant_id=?",
                           (info["entity_id"], workspace_id)).fetchone()
        if not row:
            return self._send(404, {"error": "عرض السعر مش موجود"})
        customer = bot.get_customer(row[1]) or ("", "", "", "", "")
        items = bot.get_quote_items(row[0])
        company = (bot.workspace_plan(workspace_id) or {}).get("name") or "MaintPro"
        accepted = bool(row[4])
        rows_html = "".join(
            "<tr><td>%s</td><td style='text-align:center'>%s</td>"
            "<td style='text-align:left'>%s</td></tr>" % (
                escape(str(d)), ("%g" % float(q)), format(float(p) * float(q), ",.2f"))
            for d, q, p, t in items)
        if not rows_html:
            rows_html = "<tr><td colspan='3' style='color:#6B7C93'>%s</td></tr>" % T["no_items_q"]
        if accepted:
            status = ('<div style="background:#E7F6EF;color:#0E7C5A;padding:14px;border-radius:12px;'
                      'font-weight:700;text-align:center">%s%s</div>' % (
                          T["accepted"], (" — " + row[5] if row[5] else "")))
        else:
            status = ('<div id="accBox">'
                      '<input id="accName" placeholder="%s" style="width:100%%;box-sizing:border-box;padding:14px;'
                      'border:1.5px solid #E2E8F0;border-radius:12px;font-family:inherit;font-size:16px;margin-bottom:10px">'
                      '<button id="accBtn" style="width:100%%;padding:16px;border:0;border-radius:14px;'
                      'background:#0E7C5A;color:#fff;font-family:inherit;font-size:17px;font-weight:800">%s</button>'
                      '<div id="accMsg" style="color:#B42318;font-size:14px;margin-top:10px"></div></div>' % (
                          T["your_name"], T["accept_btn"]))
        html = """<!DOCTYPE html><html lang="%(lang)s" dir="%(dir)s"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>%(doc)s - %(company)s</title>
<style>body{margin:0;background:#F6F8FB;font-family:"Segoe UI",Tahoma,Arial,sans-serif;color:#1B2B3A;line-height:1.8}
.wrap{max-width:640px;margin:0 auto;padding:18px}
.card{background:#fff;border:1px solid #E3E9F0;border-radius:16px;padding:18px;margin-bottom:14px}
h1{font-size:20px;margin:0 0 4px}table{width:100%%;border-collapse:collapse;font-size:14px}
th,td{padding:9px 6px;border-bottom:1px solid #EEF2F7}th{background:#F2F6FB;font-size:13px}
.total{display:flex;justify-content:space-between;font-size:19px;font-weight:800;margin-top:12px}
a.pdf{display:block;text-align:center;padding:13px;border:1.5px solid #12324F;border-radius:12px;color:#12324F;
text-decoration:none;font-weight:700;margin-top:12px}</style></head><body><div class="wrap">
<div class="card"><h1>%(company)s</h1>
<div style="color:#5A6B80;font-size:14px">%(docno)s %(qid)s · %(date)s</div>
<div style="color:#5A6B80;font-size:14px">%(to)s%(cust)s</div></div>
<div class="card"><table><tr><th>%(item)s</th><th style="text-align:center">%(qty)s</th><th style="text-align:left">%(lt)s</th></tr>
%(rows)s</table><div class="total"><span>%(total)s</span><span>%(totalv)s</span></div>
<a class="pdf" href="/s/%(token)s/pdf">%(dl)s</a></div>
<div class="card">%(status)s</div>
</div>
<script>
var b=document.getElementById("accBtn");
if(b){ b.onclick=async function(){
  b.disabled=true; b.textContent="%(saving)s";
  try{
    var r=await fetch("/api/public/accept",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({token:"%(token)s", name:(document.getElementById("accName")||{}).value||""})});
    var d=await r.json();
    if(!r.ok) throw new Error(d.error||"%(err)s");
    document.getElementById("accBox").innerHTML='<div style="background:#E7F6EF;color:#0E7C5A;padding:14px;border-radius:12px;font-weight:700;text-align:center">%(done)s</div>';
  }catch(e){ document.getElementById("accMsg").textContent=e.message; b.disabled=false; b.textContent="%(accept)s"; }
};}
</script></body></html>""" % {
            "lang": "en" if T is PUBLIC_TEXT["en"] else "ar", "dir": T["dir"],
            "doc": T["quote_title"],
            "company": escape(company), "docno": T["quote_no"], "qid": row[0], "date": str(row[2])[:10],
            "to": T["to"], "cust": '<span dir="auto">%s</span>' % escape(" ".join(x for x in (customer[2],) if x) or "—"),
            "item": T["item"], "qty": T["qty"], "lt": T["line_total"],
            "rows": rows_html, "total": T["total"],
            "totalv": "%s EGP" % format(float(row[3] or 0), ",.2f") if T is PUBLIC_TEXT["en"]
            else "%s جنيه" % format(float(row[3] or 0), ",.2f"),
            "dl": T["download_quote"], "token": token, "status": status,
            "saving": T["accepting"], "err": T["err_generic"], "done": T["accepted"],
            "accept": T["accept_btn"],
        }
        return self._send(200, html, "text/html; charset=utf-8")

    def _public_share(self, token, force_pdf=False):
        with bot.db() as conn:
            info, err = pro_features.resolve_share(conn, token)
        if err:
            return self._send(404, {"error": err})
        workspace_id = info["workspace_id"]
        bot.CURRENT_TENANT.set(int(workspace_id))
        with bot.db() as conn:
            if info["kind"] == "report":
                row = conn.execute("""SELECT id, customer_id, equipment, problem, solution,
                                             COALESCE(spare_parts,''), COALESCE(technician,''),
                                             report_date, COALESCE(signature_path,'')
                                      FROM maintenance_reports WHERE id=? AND tenant_id=?""",
                                   (info["entity_id"], workspace_id)).fetchone()
                if not row:
                    return self._send(404, {"error": "التقرير مش موجود"})
                customer = bot.get_customer(row[1])
                photos = [str(pro_features.photo_path(ph["file"]))
                          for ph in pro_features.list_visit_photos(conn, workspace_id, row[0])]
                rep = (row[0], row[2], row[3], row[4], row[5], row[6], row[7])
                meta = pro3_features.get_meta(conn, workspace_id, row[0]) or {}
                buffer = bot.create_maintenance_pdf(customer, rep, row[8] or None, photos, meta,
                                                    language=self._pdf_lang())
                raw = buffer.getvalue()
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", 'inline; filename="report.pdf"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                return self.wfile.write(raw)
            if info["kind"] == "invoice":
                row = conn.execute("""SELECT id, quote_id, customer_id, invoice_date, total
                                      FROM invoices WHERE id=? AND tenant_id=?""",
                                   (info["entity_id"], workspace_id)).fetchone()
                if not row:
                    return self._send(404, {"error": "المستند مش موجود"})
                customer = bot.get_customer(row[2])
                items = [{"description": d, "quantity": q, "unit_price": p, "total": t}
                         for d, q, p, t in bot.get_quote_items(row[1])]
                profile = pro_features.get_profile(conn, workspace_id)
                if bot.missing_invoice_fields(profile):
                    return self._send(409, {"error": bot.INVOICE_PROFILE_REQUIRED})
                buffer = bot.create_invoice_pdf(customer, row[0], row[1], items, row[3], row[4],
                                                language=self._pdf_lang(), profile=profile)
            else:
                if not force_pdf:
                    return self._quote_landing(token, info, workspace_id, conn)
                row = conn.execute("SELECT id, customer_id, quote_date, total FROM quote_headers "
                                   "WHERE id=? AND tenant_id=?",
                                   (info["entity_id"], workspace_id)).fetchone()
                if not row:
                    return self._send(404, {"error": "المستند مش موجود"})
                customer = bot.get_customer(row[1])
                items = [{"description": d, "quantity": q, "unit_price": p, "total": t}
                         for d, q, p, t in bot.get_quote_items(row[0])]
                buffer = bot.create_quote_pdf(customer, row[0], items, row[2], row[3])
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="document.pdf"')
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _report_photo(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم التقرير غلط"})
        data = self._json_body()
        raw = data.get("data") or ""
        if "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            blob = base64.b64decode(raw)
        except Exception:
            return self._send(400, {"error": "الصورة مش مقروءة"})
        if len(blob) > 6 * 1024 * 1024:
            return self._send(400, {"error": "الصورة أكبر من ٦ ميجا"})
        with bot.db() as conn:
            name = pro_features.save_visit_photo(conn, auth["workspace_id"], report_id,
                                                 data.get("name") or "photo.jpg", blob,
                                                 data.get("mime") or "image/jpeg",
                                                 data.get("caption") or "")
            items = pro_features.list_visit_photos(conn, auth["workspace_id"], report_id)
        if not name:
            return self._send(400, {"error": "الملف مش صورة (PNG أو JPG) أو الزيارة مش موجودة."})
        return self._send(200, {"ok": True, "file": name, "items": items})

    def _report_photos_list(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            items = pro_features.list_visit_photos(conn, auth["workspace_id"], report_id)
        return self._send(200, {"items": items})

    def _photo_file(self, filename):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت"})
        with bot.db() as conn:
            row = conn.execute("SELECT mime FROM visit_photos WHERE filename=? AND tenant_id=?",
                               (Path(filename).name, auth["workspace_id"])).fetchone()
        if not row:
            return self._send(404, {"error": "الصورة مش موجودة"})
        target = pro_features.photo_path(filename)
        if not target.is_file():
            return self._send(404, {"error": "الصورة مش موجودة"})
        # صور الزيارة: private (مفيش بروكسي مشترك يخزّنها) + ساعة كاش + ETag
        # عشان الفني على نت الموبايل مايعيدش تنزيل الصور كل مرة، والـrevalidation تبقى 304 صغيرة.
        try:
            st = target.stat()
            etag = '"%x-%x"' % (int(st.st_mtime), int(st.st_size))
        except OSError:
            return self._send(404, {"error": "الصورة مش موجودة"})
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Vary", "Authorization")
            self.end_headers()
            return
        raw = target.read_bytes()
        ctype = row[0] if row[0] in ("image/png", "image/jpeg") else "image/jpeg"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("Vary", "Authorization")
        self.end_headers()
        self.wfile.write(raw)

    # ---------- الدفعة الثانية ----------
    def _is_owner(self, auth):
        with bot.db() as conn:
            row = conn.execute("SELECT role FROM workspace_members WHERE telegram_user_id=? AND workspace_id=?",
                               (auth["user_id"], auth["workspace_id"])).fetchone()
        return bool(row and (row[0] or "") == "owner")

    def _permissions(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            mine = pro2_features.get_perms(conn, auth["workspace_id"], auth["user_id"])
            rows = bot.list_workspace_members(auth["workspace_id"])
            items = []
            for r in rows:
                items.append({"user_id": r[0], "role": r[1],
                              "name": bot.member_name(auth["workspace_id"], r[0]),
                              "perms": pro2_features.get_perms(conn, auth["workspace_id"], r[0])})
        return self._send(200, {"me": mine, "items": items,
                                "labels": pro2_features.PERM_LABELS,
                                "keys": list(pro2_features.PERM_KEYS),
                                "is_owner": self._is_owner(auth)})

    def _permissions_save(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "الصلاحيات لصاحب الحساب بس."})
        data = self._json_body()
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار الموظف."})
        with bot.db() as conn:
            if pro2_features.member_role(conn, auth["workspace_id"], user_id) == "owner":
                return self._send(400, {"error": "صاحب الحساب صلاحياته كاملة دايمًا."})
            perms = pro2_features.set_perms(conn, auth["workspace_id"], user_id, data.get("perms") or {})
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "perms", "member", user_id)
        return self._send(200, {"ok": True, "perms": perms})

    def _staff_reset_code(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "الكود لصاحب الحساب بس."})
        data = self._json_body()
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار الموظف."})
        with bot.db() as conn:
            if not pro2_features.has_reset_member(conn, auth["workspace_id"], user_id):
                return self._send(404, {"error": "العضو مش موجود في مساحة العمل."})
            if bot.is_bot_admin(user_id):
                return self._send(403, {"error": "مسؤول المنصة بيسترجع الحساب بكود الاسترجاع الشخصي أو من السيرفر."})
            code = pro2_features.create_reset_code(conn, auth["workspace_id"], user_id)
            if not code:
                return self._send(403, {"error": "مش قادر أعمل كود استرجاع للحساب ده."})
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "reset_code", "member", user_id)
        return self._send(200, {"code": code, "hours": 24})

    def _password_reset(self):
        data = self._json_body()
        phone = (data.get("phone") or "").strip()
        if not self._throttle_ok("pwreset", bot.normalize_phone(phone)):
            return
        row = self._user_by_phone(phone)
        if not row:
            return self._send(404, {"error": "الرقم مش مسجل."})
        user_id, workspace_id = row
        with bot.db() as conn:
            user_id, err = pro2_features.redeem_reset_code(conn, workspace_id, user_id,
                                                           data.get("code") or "", data.get("new") or "")
        if err:
            self._throttle_fail("pwreset", bot.normalize_phone(phone))
            return self._send(400, {"error": err})
        self._throttle_clear("pwreset", bot.normalize_phone(phone))
        return self._send(200, {"ok": True})

    def _credit_note_add(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية إصدار إشعارات."})
            prof = pro_features.get_profile(conn, auth["workspace_id"])
            data = self._json_body()
            note_id, err = pro2_features.add_credit_note(conn, auth["workspace_id"],
                                                         data.get("invoice_id"), data.get("amount"),
                                                         data.get("reason"), auth["user_id"],
                                                         pro_features.company_vat_rate(conn, auth["workspace_id"]))
            if err:
                return self._send(400, {"error": err})
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "credit_note", "invoice",
                             data.get("invoice_id"))
        return self._send(200, {"id": note_id})

    def _customer_activity(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        return self._send(200, {"counts": bot.customer_activity_counts(customer_id)})

    def _customer_archive(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "customer_edit"):
                return self._send(403, {"error": "الأرشفة لصاحب الشغل أو اللي عنده صلاحية تعديل العملاء."})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        data = self._json_body() if self.headers.get("Content-Length") else {}
        archived = bool(data.get("archived", True))
        if not bot.archive_customer(customer_id, archived):
            return self._send(404, {"error": "العميل مش موجود"})
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                             "customer_archive" if archived else "customer_restore",
                             "customer", customer_id)
        return self._send(200, {"ok": True, "archived": archived})

    def _customer_delete(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "customer_edit"):
                return self._send(403, {"error": "الحذف لصاحب الشغل أو اللي عنده صلاحية تعديل العملاء."})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        ok, err = bot.delete_customer_if_clean(customer_id)
        if not ok:
            return self._send(400, {"error": err or "مش قادر أحذف العميل."})
        with bot.db() as conn:
            pro_features.log(conn, auth["workspace_id"], auth["user_id"],
                             "customer_delete", "customer", customer_id)
        return self._send(200, {"ok": True})

    def _credit_notes(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            invoice_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الفاتورة غلط"})
        with bot.db() as conn:
            items = pro2_features.list_credit_notes(conn, auth["workspace_id"], invoice_id)
        return self._send(200, {"items": items})

    def _credit_note_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            note_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الإشعار غلط"})
        with bot.db() as conn:
            note = pro2_features.get_credit_note(conn, auth["workspace_id"], note_id)
        if not note:
            return self._send(404, {"error": "الإشعار مش موجود"})
        customer = bot.get_customer(note["customer_id"])
        buffer = bot.create_credit_note_pdf(customer, note, language=self._pdf_lang())
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="credit-note-%s.pdf"' % note_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _statement(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        with bot.db() as conn:
            data = pro2_features.customer_statement(conn, auth["workspace_id"], customer_id)
        if not data:
            return self._send(404, {"error": "العميل مش موجود"})
        return self._send(200, data)

    def _statement_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        with bot.db() as conn:
            data = pro2_features.customer_statement(conn, auth["workspace_id"], customer_id)
        if not data:
            return self._send(404, {"error": "العميل مش موجود"})
        customer = bot.get_customer(customer_id)
        buffer = bot.create_statement_pdf(customer, data, language=self._pdf_lang())
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="statement-%s.pdf"' % customer_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _vat_year(self):
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        try:
            return int(query.get("year", ["0"])[0])
        except ValueError:
            return 0

    def _vat_report(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف التقارير المالية."})
            data = pro2_features.vat_report(conn, auth["workspace_id"], self._vat_year(),
                                            pro_features.company_vat_rate(conn, auth["workspace_id"]))
        return self._send(200, data)

    def _vat_report_pdf(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف التقارير المالية."})
            data = pro2_features.vat_report(conn, auth["workspace_id"], self._vat_year(),
                                            pro_features.company_vat_rate(conn, auth["workspace_id"]))
        buffer = bot.create_vat_report_pdf(data, language=self._pdf_lang())
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="vat-report-%s.pdf"' % data["year"])
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    # ---------- الشغل الميداني ----------
    def _report_id_from(self, path):
        parts = [piece for piece in path.split("/") if piece]
        try:
            return int(parts[2])
        except (IndexError, ValueError):
            return None

    def _report_meta(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        report_id = self._report_id_from(path)
        if not report_id:
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            meta = pro3_features.get_meta(conn, auth["workspace_id"], report_id)
            usage = conn.execute("""SELECT u.part_id, p.name, u.qty FROM part_usage u
                                    LEFT JOIN parts p ON p.id=u.part_id
                                    WHERE u.report_id=? AND u.tenant_id=?""",
                                 (report_id, auth["workspace_id"])).fetchall()
        if not meta:
            return self._send(404, {"error": "التقرير مش موجود"})
        meta["parts"] = [{"part_id": r[0], "name": r[1], "qty": r[2]} for r in usage]
        return self._send(200, meta)

    def _report_checkin(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        report_id = self._report_id_from(path)
        if not report_id:
            return self._send(400, {"error": "رقم التقرير غلط"})
        data = self._json_body()
        with bot.db() as conn:
            meta, err = pro3_features.set_meta(conn, auth["workspace_id"], report_id,
                                               data.get("lat"), data.get("lon"),
                                               data.get("at"))
        if err:
            return self._send(400, {"error": err})
        return self._send(200, meta)

    def _report_checkout(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        report_id = self._report_id_from(path)
        if not report_id:
            return self._send(400, {"error": "رقم التقرير غلط"})
        data = self._json_body()
        with bot.db() as conn:
            out, err = pro3_features.checkout(conn, auth["workspace_id"], report_id,
                                              data.get("parts") or [])
            if not err:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"], "checkout",
                                 "report", report_id)
        if err:
            return self._send(400, {"error": err})
        return self._send(200, out)

    def _report_message(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        report_id = self._report_id_from(path)
        if not report_id:
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            token = pro_features.create_share(conn, auth["workspace_id"], "report", report_id, 14)
            link = "https://%s/s/%s" % (self.headers.get("Host") or "localhost", token)
            data = pro3_features.customer_message(conn, auth["workspace_id"], report_id, link)
        if not data:
            return self._send(404, {"error": "التقرير مش موجود"})
        return self._send(200, data)

    def _report_notify(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        report_id = self._report_id_from(path)
        if not report_id:
            return self._send(400, {"error": "رقم التقرير غلط"})
        with bot.db() as conn:
            pro3_features.mark_notified(conn, auth["workspace_id"], report_id)
            pro_features.log(conn, auth["workspace_id"], auth["user_id"], "notify",
                             "report", report_id)
        return self._send(200, {"ok": True})

    # ---------- الفلوس ----------
    def _money_ok(self, auth):
        with bot.db() as conn:
            return pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view")

    def _payments_list(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        try:
            invoice_id = int(query.get("invoice_id", ["0"])[0]) or None
        except ValueError:
            invoice_id = None
        with bot.db() as conn:
            items = pro4_features.payments_list(conn, auth["workspace_id"], invoice_id)
        return self._send(200, {"items": items})

    def _balances(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            items = pro4_features.customer_balances(conn, auth["workspace_id"])
        return self._send(200, {"items": items,
                                "total": round(sum(i["balance"] for i in items), 2)})

    def _aging(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            data = pro4_features.aging(conn, auth["workspace_id"])
        return self._send(200, data)

    def _treasury(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            pro4_features.default_box(conn, auth["workspace_id"])
            data = pro4_features.treasury_summary(conn, auth["workspace_id"])
        return self._send(200, data)

    def _customer_profit(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        parts = [piece for piece in path.split("/") if piece]
        try:
            customer_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم العميل غلط"})
        with bot.db() as conn:
            data = pro4_features.customer_profit(conn, auth["workspace_id"], customer_id)
        if not data:
            return self._send(404, {"error": "العميل مش موجود"})
        return self._send(200, data)

    def _payments_export(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        month = (query.get("month", [""])[0] or "").strip() or None
        with bot.db() as conn:
            text = pro4_features.payments_csv(conn, auth["workspace_id"], month)
        raw = ("\ufeff" + text).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="payments.csv"')
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    # ---------- التشغيل ----------
    def _query_int(self, name, default=0):
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        try:
            return int(query.get(name, [str(default)])[0])
        except ValueError:
            return default

    def _calendar(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            data = pro5_features.calendar(conn, auth["workspace_id"],
                                          self._query_int("year") or None,
                                          self._query_int("month") or None,
                                          self._query_int("technician") or None)
        return self._send(200, data)

    def _reschedule(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        with bot.db() as conn:
            out, err = pro5_features.reschedule(conn, auth["workspace_id"],
                                                data.get("contract_id"), data.get("date"),
                                                data.get("reason") or "")
            if not err:
                pro_features.log(conn, auth["workspace_id"], auth["user_id"], "reschedule",
                                 "contract", data.get("contract_id"))
        if err:
            return self._send(400, {"error": err})
        return self._send(200, out)

    def _alerts(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            data = pro5_features.alerts(conn, auth["workspace_id"])
        return self._send(200, data)

    def _sla(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            data = pro5_features.sla_status(conn, auth["workspace_id"])
        return self._send(200, data)

    def _global_search(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        from urllib.parse import urlparse, parse_qs, unquote
        query = parse_qs(urlparse(self.path).query)
        term = unquote((query.get("q", [""])[0] or ""))
        with bot.db() as conn:
            data = pro5_features.search(conn, auth["workspace_id"], term)
        return self._send(200, data)

    def _sites(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            items = pro5_features.list_sites(conn, auth["workspace_id"],
                                             self._query_int("customer_id") or None)
        return self._send(200, {"items": items})

    def _add_site(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "customer_edit"):
                return self._send(403, {"error": "إضافة المواقع لصاحب الشغل أو اللي عنده صلاحية تعديل العملاء."})
        data = self._json_body()
        try:
            customer_id = int(data.get("customer_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار العميل."})
        with bot.db() as conn:
            site_id, err = pro5_features.add_site(conn, auth["workspace_id"], customer_id,
                                                  data.get("name"), data.get("address"),
                                                  data.get("contact"))
        if err:
            return self._send(400, {"error": err})
        return self._send(200, {"id": site_id})

    def _ops_weekly(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            data = pro5_features.weekly_ops(conn, auth["workspace_id"])
        return self._send(200, data)

    # ---------- المنتج ----------
    STARTED_AT = now_str()

    def _admin_ok(self, auth):
        return bot.is_bot_admin(auth["user_id"])

    def _plans(self):
        """الباقات بسعر الشهر وبسعر السنة (١٠ شهور) — الواجهة بتقرا منها."""
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        items = []
        for plan in bot.list_plans():
            items.append({"code": plan["code"], "name": plan["name"],
                          "price": float(plan["price"] or 0),
                          "price_year": bot.plan_price_for(plan, "year"),
                          "year_months": bot.YEARLY_MONTHS,
                          "max_users": int(plan["max_users"] or 0),
                          "unlimited_quotes": not int(plan["max_quotes"] or 0),
                          "contracts": bool(plan["contracts"]), "ai": bool(plan["ai"])})
        return self._send(200, {"items": items, "trial_days": bot.TRIAL_DAYS,
                                "year_months": bot.YEARLY_MONTHS})

    def _admin_overview(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._admin_ok(auth):
            return self._send(403, {"error": "اللوحة دي لصاحب البرنامج بس."})
        with bot.db() as conn:
            data = pro6_features.overview(conn)
        return self._send(200, data)

    def _admin_set_plan(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._admin_ok(auth):
            return self._send(403, {"error": "اللوحة دي لصاحب البرنامج بس."})
        data = self._json_body()
        with bot.db() as conn:
            out, err = pro6_features.set_plan(conn, data.get("workspace_id"),
                                              data.get("plan") or "workshop",
                                              data.get("days") or 30, data.get("period"))
        if err:
            return self._send(400, {"error": err})
        return self._send(200, out)

    def _admin_make_codes(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._admin_ok(auth):
            return self._send(403, {"error": "اللوحة دي لصاحب البرنامج بس."})
        data = self._json_body()
        with bot.db() as conn:
            days = bot.plan_period_days(data.get("period")) if data.get("period") else (data.get("days") or 30)
            codes = pro6_features.make_codes(conn, data.get("count") or 5, days,
                                             data.get("plan") or "workshop", auth["user_id"])
        return self._send(200, {"codes": codes})

    def _admin_codes_list(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._admin_ok(auth):
            return self._send(403, {"error": "اللوحة دي لصاحب البرنامج بس."})
        with bot.db() as conn:
            items = pro6_features.list_codes(conn)
        return self._send(200, {"items": items})

    def _health(self):
        base = {"ok": True, "time": now_str(), "build": getattr(bot, "BUILD", ""),
                "demo": demo_enabled()}
        auth = self._auth()
        if not auth or not bot.is_bot_admin(auth["user_id"]):
            # أعداد الشركات كلها وحجم القاعدة لمسؤول المنصة بس.
            return self._send(200, base)
        with bot.db() as conn:
            data = pro6_features.health(conn, str(bot.DB_NAME), self.STARTED_AT)
        data.update(base)
        return self._send(200, data)

    def _changelog(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        return self._send(200, {"build": getattr(bot, "BUILD", ""),
                                "items": [{"version": v, "notes": n} for v, n in pro6_features.CHANGELOG]})

    def _trial_notice(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            data = pro6_features.trial_notice(conn, auth["workspace_id"])
        return self._send(200, data)

    def _export_all(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            payload = pro6_features.export_all(conn, auth["workspace_id"])
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition",
                         'attachment; filename="maintpro-export-%s.json"' % now_str()[:10])
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _import_all(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "settings_edit"):
                return self._send(403, {"error": "مالكش صلاحية استيراد بيانات."})
        data = self._json_body()
        target = auth["workspace_id"]
        wanted = data.get("workspace_id")
        if wanted not in (None, "", 0) and self._admin_ok(auth):
            try:
                target = int(wanted)
            except (TypeError, ValueError):
                target = auth["workspace_id"]
        with bot.db() as conn:
            out, err = pro6_features.import_all(conn, target,
                                                data.get("payload") or {}, data.get("mode") or "merge")
        if err:
            return self._send(400, {"error": err})
        return self._send(200, out)

    # ---------- آخر 6 ----------
    def _sessions(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        idle = int(os.getenv("MAINTPRO_APP_IDLE_MINUTES", "43200"))
        with bot.db() as conn:
            items = pro7_features.list_sessions(conn, auth["workspace_id"], auth["token"])
        if not self._is_owner(auth):
            items = [i for i in items if i.get("user_id") == auth["user_id"]]
        return self._send(200, {"items": items, "idle_minutes": idle})

    def _logout_all(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._is_owner(auth):
            return self._send(403, {"error": "قفل كل الجلسات لصاحب الحساب بس."})
        with bot.db() as conn:
            killed = pro7_features.logout_all(conn, auth["workspace_id"], auth["token"])
        return self._send(200, {"closed": killed})

    def _month_arg(self):
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(self.path).query)
        today = datetime.now()
        try:
            year = int(query.get("year", [str(today.year)])[0])
            month = int(query.get("month", [str(today.month)])[0])
        except (TypeError, ValueError):
            year, month = today.year, today.month
        if month < 1 or month > 12:
            month = today.month
        return year, month

    def _vat_return(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        if not self._money_ok(auth):
            return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        year, month = self._month_arg()
        with bot.db() as conn:
            data = pro7_features.vat_return(conn, auth["workspace_id"], year, month,
                                            rate=pro_features.company_vat_rate(conn, auth["workspace_id"]))
        return self._send(200, data)

    def _vat_return_pdf(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        if self.command == "GET":
            from urllib.parse import urlparse, parse_qs
            _q = parse_qs(urlparse(self.path).query)
            data = {"year": (_q.get("year") or [""])[0], "month": (_q.get("month") or [""])[0]}
        else:
            data = self._json_body()
        try:
            year = int(data.get("year") or datetime.now().year)
            month = int(data.get("month") or datetime.now().month)
        except (TypeError, ValueError):
            year, month = datetime.now().year, datetime.now().month
        with bot.db() as conn:
            rate = pro_features.company_vat_rate(conn, auth["workspace_id"])
            report = pro7_features.vat_return(conn, auth["workspace_id"], year, month, rate=rate)
            profile = pro_features.get_profile(conn, auth["workspace_id"])
        buffer = bot.create_vat_return_pdf(profile, report, language=self._pdf_lang())
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition",
                         'inline; filename="vat-return-%s.pdf"' % report["month"])
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _simplified_pdf(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            invoice_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الفاتورة غلط"})
        with bot.db() as conn:
            data, err = pro7_features.simplified_invoice(
                conn, auth["workspace_id"], invoice_id,
                rate=pro_features.company_vat_rate(conn, auth["workspace_id"]))
        if err:
            return self._send(404, {"error": err})
        with bot.db() as conn:
            profile = pro_features.get_profile(conn, auth["workspace_id"])
        if bot.missing_invoice_fields(profile):
            return self._send(409, {"code": "invoice_company_required", "error": bot.INVOICE_PROFILE_REQUIRED})
        customer = bot.get_customer(data["customer_id"])
        buffer = bot.create_simplified_invoice_pdf(customer, data, language=self._pdf_lang(), profile=profile)
        raw = buffer.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition",
                         'inline; filename="receipt-%s.pdf"' % invoice_id)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _report_checks(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الزيارة غلط"})
        with bot.db() as conn:
            data = pro7_features.checks_summary(conn, auth["workspace_id"], report_id)
        data["suggested"] = pro7_features.DEFAULT_CHECKS
        return self._send(200, data)

    def _save_report_checks(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            report_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الزيارة غلط"})
        data = self._json_body()
        with bot.db() as conn:
            out, err = pro7_features.save_checks(conn, auth["workspace_id"], report_id,
                                                 data.get("items") or [])
        if err:
            return self._send(404, {"error": err})
        return self._send(200, out)

    def _recurring_list(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        with bot.db() as conn:
            items = pro7_features.list_recurring(conn, auth["workspace_id"])
        return self._send(200, {"items": items})

    def _add_recurring(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        data = self._json_body()
        try:
            customer_id = int(data.get("customer_id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "اختار العميل"})
        if not bot.get_customer(customer_id):
            return self._send(404, {"error": "العميل مش موجود"})
        items = []
        for raw in (data.get("items") or []):
            description = str(raw.get("description") or "").strip()
            try:
                quantity = float(raw.get("quantity") or 0)
                price = float(raw.get("unit_price") or 0)
            except (TypeError, ValueError):
                continue
            if not description or quantity <= 0 or price < 0:
                continue
            items.append({"description": description, "quantity": quantity, "unit_price": price})
        with bot.db() as conn:
            out, err = pro7_features.add_recurring(
                conn, auth["workspace_id"], customer_id, data.get("title"), items,
                data.get("frequency_days"), data.get("next_date") or
                datetime.now().strftime("%Y-%m-%d"), auth["user_id"])
        if err:
            return self._send(400, {"error": err})
        return self._send(200, out)

    def _run_recurring(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "مالكش صلاحية تعمل عروض أو فواتير."})
        with bot.db() as conn:
            if bot.missing_invoice_profile(conn, auth["workspace_id"]):
                return self._send(409, {"code": "invoice_company_required", "error": bot.INVOICE_PROFILE_REQUIRED})
        made = run_due_recurring(auth["workspace_id"], auth["user_id"])
        return self._send(200, {"ran": len(made), "items": made})

    def _toggle_recurring(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        parts = [piece for piece in path.split("/") if piece]
        try:
            recurring_id = int(parts[2])
        except (IndexError, ValueError):
            return self._send(400, {"error": "رقم الفاتورة المتكررة غلط"})
        data = self._json_body()
        with bot.db() as conn:
            out = pro7_features.toggle_recurring(conn, recurring_id, auth["workspace_id"],
                                                 bool(data.get("active")))
        return self._send(200, out)

    def _eta_export(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "finance_view"):
                return self._send(403, {"error": "مالكش صلاحية تشوف الماليات."})
        year, month = self._month_arg()
        with bot.db() as conn:
            profile = pro_features.get_profile(conn, auth["workspace_id"])
            data = pro7_features.eta_export(conn, auth["workspace_id"], year, month,
                                            rate=pro_features.company_vat_rate(conn, auth["workspace_id"]),
                                            profile=profile)
        raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition",
                         'attachment; filename="eta-%s.json"' % data["month"])
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


    def _demo_login(self):
        """يفتح شركة تجريبية ببيانات جاهزة — للتجربة والعرض بس."""
        if not demo_enabled():
            return self._send(403, {"error": "وضع التجربة مقفول على السيرفر ده."})
        if not self._throttle_ok("demo"):
            return
        self._throttle_fail("demo")
        limit = int(os.getenv("MAINTPRO_DEMO_LIMIT", "200"))
        with bot.db() as conn:
            used = conn.execute("SELECT COUNT(*) FROM workspaces WHERE plan='demo'").fetchone()[0]
        if used >= limit:
            return self._send(429, {"error": "عدد التجارب وصل الحد. كلّم صاحب البرنامج."})
        phone = "0199%07d" % secrets.randbelow(10000000)
        created, err = bot.register_app_account("شركة تجريبية - صيانة",
                                                "زائر تجربة", phone,
                                                secrets.token_urlsafe(12),
                                                fresh_workspace=True, tax_id="000-000-000",
                                                address="١٢ شارع تجريبي، الإسكندرية",
                                                company_phone="01000000000")
        if not created:
            return self._send(400, {"error": err or "مش قادر أفتح تجربة جديدة."})
        workspace_id = int(created["workspace_id"])
        user_id = int(created["user_id"])
        with bot.db() as conn:
            out = pro8_features.seed_demo(conn, workspace_id, user_id)
            conn.execute("UPDATE workspaces SET plan='demo', name=? WHERE id=?",
                         ("شركة تجريبية - صيانة", workspace_id))
            conn.execute("INSERT INTO subscriptions(workspace_id,plan_code,starts_at,expires_at,"
                         "status,source,note,created_at) VALUES(?,?,?,?,'active','demo',?,?)",
                         (workspace_id, "workshop", now_str()[:10],
                          (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d"),
                          "تجربة", now_str()))
            conn.commit()
        token = create_session(user_id, workspace_id)
        return self._send(200, {"token": token, "workspace_id": workspace_id,
                                "seeded": out, "demo": True})


    # ---------- البنود الجاهزة ----------
    def _services(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            items = pro10_features.list_items(conn, auth["workspace_id"])
        return self._send(200, {"items": items})

    def _add_service(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        data = self._json_body()
        with bot.db() as conn:
            item, err = pro10_features.add_item(conn, auth["workspace_id"],
                                                data.get("name"), data.get("unit"),
                                                data.get("price"))
            if err:
                return self._send(400, {"error": err})
            items = pro10_features.list_items(conn, auth["workspace_id"])
        return self._send(200, {"item": item, "items": items})

    def _delete_service(self, path):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            if not pro2_features.allowed(conn, auth["workspace_id"], auth["user_id"], "invoice_create"):
                return self._send(403, {"error": "حذف بنود الأسعار لصاحب الشغل أو اللي عنده صلاحية الفواتير."})
        try:
            item_id = int(path.split("/")[3])
        except (IndexError, ValueError):
            return self._send(400, {"error": "البند مش موجود."})
        with bot.db() as conn:
            ok = pro10_features.delete_item(conn, auth["workspace_id"], item_id)
            items = pro10_features.list_items(conn, auth["workspace_id"])
        if not ok:
            return self._send(404, {"error": "البند مش موجود."})
        return self._send(200, {"items": items})

    # ---------- استرجاع كلمة السر ----------
    def _recovery_list(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            left = pro9_features.remaining(conn, auth["workspace_id"], auth["user_id"])
        return self._send(200, {"remaining": left, "whatsapp": pro9_features.wa_configured()})

    def _recovery_generate(self):
        auth = self._auth()
        if not auth:
            return self._send(401, {"error": "الجلسة انتهت، سجّل دخول تاني"})
        with bot.db() as conn:
            codes = pro9_features.generate_codes(conn, auth["workspace_id"], auth["user_id"], 6)
            bot.log_action(auth["user_id"], "recovery_codes", "member", auth["user_id"])
        return self._send(200, {"codes": codes,
                                "note": "كل كود بيشتغل مرة واحدة. احفظهم بره التطبيق."})

    def _user_by_phone(self, phone):
        digits = "".join(ch for ch in (phone or "") if ch.isdigit())
        if len(digits) < 8:
            return None
        with bot.db() as conn:
            return conn.execute("SELECT telegram_user_id, workspace_id FROM workspace_members "
                                "WHERE phone=? AND phone<>'' LIMIT 1", (digits,)).fetchone()

    def _recovery_forgot(self):
        data = self._json_body()
        phone = (data.get("phone") or "").strip()
        key = "forgot|%s|%s" % (phone, self.client_address[0] if self.client_address else "")
        with bot.db() as conn:
            wait = pro_features.login_locked(conn, key)
        if wait:
            return self._send(429, {"error": "محاولات كتير. جرّب تاني بعد %d دقيقة." % wait})
        with bot.db() as conn:
            pro_features.login_fail(conn, key)
        row = self._user_by_phone(phone)
        sent = False
        detail = ""
        if row and not bot.is_bot_admin(row[0]) and pro9_features.wa_configured():
            with bot.db() as conn:
                code = pro2_features.create_reset_code(conn, row[1], row[0], hours=1)
            if code:
                sent, detail = pro9_features.send_whatsapp(
                    "MaintPro: كود استرجاع كلمة السر بتاعك هو %s (صالح ساعة واحدة)." % code)
        return self._send(200, {"sent": sent, "whatsapp": pro9_features.wa_configured(),
                                "detail": detail if not sent else ""})

    def _recovery_reset(self):
        data = self._json_body()
        phone = (data.get("phone") or "").strip()
        code = (data.get("code") or "").strip()
        password = data.get("password") or ""
        if not self._throttle_ok("recovery", bot.normalize_phone(phone)):
            return
        if not phone or not code or not password:
            return self._send(400, {"error": "اكتب الرقم والكود وكلمة السر الجديدة."})
        row = self._user_by_phone(phone)
        if not row:
            return self._send(400, {"error": "الكود غلط."})
        user_id, workspace_id = int(row[0]), int(row[1])
        with bot.db() as conn:
            ok, err = pro9_features.redeem(conn, user_id, workspace_id, code, password)
        if ok:
            self._throttle_clear("recovery", bot.normalize_phone(phone))
            return self._send(200, {"ok": True, "kind": "recovery"})
        with bot.db() as conn:
            ok2, err2 = pro2_features.redeem_reset_code(conn, workspace_id, user_id, code, password)
        if ok2:
            self._throttle_clear("recovery", bot.normalize_phone(phone))
            return self._send(200, {"ok": True, "kind": "whatsapp"})
        self._throttle_fail("recovery", bot.normalize_phone(phone))
        return self._send(400, {"error": err or err2 or "الكود غلط."})


def provision_platform_admin():
    """Local CLI only. Read the password from stdin, never arguments or logs."""
    company = os.environ.get("MAINTPRO_ADMIN_COMPANY", "")
    name = os.environ.get("MAINTPRO_ADMIN_NAME", "")
    phone = os.environ.get("MAINTPRO_ADMIN_PHONE", "")
    password = sys.stdin.readline().rstrip("\r\n")
    bot.init_db()
    result, err = bot.register_app_account(company, name, phone, password,
                                           _provision_platform_admin=True)
    if err:
        print(err, file=sys.stderr)
        return 1
    if result["created"]:
        print("   platform admin created")
    else:
        print("   platform admin already exists; no account changes")
    return 0


class MaintProHTTPServer(ThreadingHTTPServer):
    """طابور الاتصالات ١٢٨ بدل ٥.

    الافتراضي في socketserver كان ٥، و٢٠ اتصال متزامن كانوا بياخدوا أخطاء شبكة
    (connection reset / refused) قبل ما الطلب يوصل. الطابور الأكبر بيمتص الدفعة.
    """
    request_queue_size = 128
    daemon_threads = True


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    bot.init_db()
    with bot.db() as _conn:
        pro_features.ensure_schema(_conn)
        pro2_features.ensure_schema(_conn)
        pro3_features.ensure_schema(_conn)
        pro4_features.ensure_schema(_conn)
        pro5_features.ensure_schema(_conn)
        pro6_features.ensure_schema(_conn)
        pro7_features.ensure_schema(_conn)
        pro9_features.ensure_schema(_conn)
        pro10_features.ensure_schema(_conn)
        pro11_features.ensure_schema(_conn)
        pro12_features.ensure_schema(_conn)
        pro13_features.ensure_tenant_uids(_conn)
    try:
        fixed = bot.backfill_quote_item_tenants()
        if fixed:
            print("اتظبط %d بند عرض كان من غير رقم شركة." % fixed)
    except Exception as exc:
        print("backfill skipped:", exc)
    code = bot.ensure_claim_code() if hasattr(bot, "ensure_claim_code") else ""
    if code:
        print("كود ربط مساحة العمل الموجودة: %s" % code)
        print("اكتبه في التطبيق ← عندي مساحة عمل قديمة، عشان بياناتك القديمة تفضل معاك.")
    try:
        import threading
        threading.Thread(target=_recurring_worker, daemon=True).start()
    except Exception as exc:
        print("recurring worker skipped:", exc)
    print("مجلد البيانات: %s" % bot.DATA_DIR)
    print("قاعدة البيانات: %s" % bot.DB_NAME)
    public_roots = ("public_html", "www", "htdocs", "public", "wwwroot", "httpdocs")
    for label, path in (("قاعدة البيانات", Path(bot.DB_NAME)), ("مجلد البيانات", Path(bot.DATA_DIR))):
        if any(part.lower() in public_roots for part in Path(path).parts):
            print("تحذير: %s جوه مجلد ويب (%s)." % (label, path))
            print("        على استضافة بتقدّم الفولدر كله، الملفات دي تتفتح من النت.")
            print("        الحل: MAINTPRO_DATA_DIR=~/data (بره مجلد الموقع) وشغّل تاني.")
    if not demo_enabled():
        print("وضع الديمو: مقفول (افتراضي).")
    else:
        print("وضع الديمو: مفتوح. اقفله بـMAINTPRO_DEMO=0 على أي سيرفر فيه بيانات عملاء.")
    server = MaintProHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"MaintPro app on http://0.0.0.0:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    if sys.argv[1:] == ["--provision-platform-admin"]:
        raise SystemExit(provision_platform_admin())
    main()
