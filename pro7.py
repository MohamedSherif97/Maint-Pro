import sqlite3
# -*- coding: utf-8 -*-
"""آخر 6: أمان الجلسات، الورق المصري (فاتورة مبسطة + ETA + إقرار ض.ق.م)،
قائمة فحص الزيارة، والفواتير المتكررة."""
import json
from datetime import datetime, timedelta

DEFAULT_RATE = 14.0  # fallback بس لو الشركة مش مسجّلة نسبة


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(expenses)").fetchall()]
    if cols and "vat_amount" not in cols:
        conn.execute("ALTER TABLE expenses ADD COLUMN vat_amount REAL NOT NULL DEFAULT 0")
    conn.execute("""CREATE TABLE IF NOT EXISTS report_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
        tenant_id INTEGER NOT NULL, label TEXT NOT NULL, ok INTEGER NOT NULL DEFAULT 1,
        note TEXT, position INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS recurring_invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
        customer_id INTEGER NOT NULL, title TEXT NOT NULL, items_json TEXT NOT NULL,
        frequency_days INTEGER NOT NULL DEFAULT 30, next_date TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL,
        created_at TEXT NOT NULL, last_run TEXT, runs INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_due ON recurring_invoices(tenant_id, active, next_date)")
    # مفتاح التكرار: قالب + تاريخ الاستحقاق. القيد الفريد بيمنع فاتورتين لنفس الدورة.
    conn.execute("""CREATE TABLE IF NOT EXISTS recurring_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL, recurring_id INTEGER NOT NULL,
        period_date TEXT NOT NULL, invoice_id INTEGER, created_at TEXT NOT NULL,
        UNIQUE(tenant_id, recurring_id, period_date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_activity (
        token TEXT PRIMARY KEY, last_seen TEXT NOT NULL)""")
    conn.commit()
    try:
        migrate_check_labels(conn)
    except Exception:
        pass


# ---------- 1) أمان الجلسات ----------
def touch_session(conn, token, idle_minutes=120):
    """نسجل آخر نشاط، ونقفل الجلسة لو عدت مدة الخمول."""
    stamp = now()
    row = conn.execute("SELECT last_seen FROM session_activity WHERE token=?", (token,)).fetchone()
    if row:
        try:
            last = datetime.strptime(row[0][:19], "%Y-%m-%d %H:%M:%S")
        except Exception:
            last = None
        if last and (datetime.now() - last) > timedelta(minutes=int(idle_minutes)):
            conn.execute("DELETE FROM app_sessions WHERE token=?", (token,))
            conn.execute("DELETE FROM session_activity WHERE token=?", (token,))
            conn.commit()
            return False
        conn.execute("UPDATE session_activity SET last_seen=? WHERE token=?", (stamp, token))
    else:
        conn.execute("INSERT OR REPLACE INTO session_activity(token,last_seen) VALUES(?,?)",
                     (token, stamp))
    conn.commit()
    return True


def list_sessions(conn, workspace_id, current_token=""):
    rows = conn.execute("SELECT s.token, s.telegram_user_id, COALESCE(m.name,''), s.created_at, "
                        "s.expires_at, COALESCE(a.last_seen,'') "
                        "FROM app_sessions s "
                        "LEFT JOIN workspace_members m ON m.telegram_user_id=s.telegram_user_id "
                        "LEFT JOIN session_activity a ON a.token=s.token "
                        "WHERE s.workspace_id=? ORDER BY s.created_at DESC LIMIT 50",
                        (int(workspace_id),)).fetchall()
    items = []
    for token, uid, name, created, expires, seen in rows:
        items.append({"user_id": uid, "name": name or ("مستخدم %s" % uid),
                      "created_at": created, "expires_at": expires,
                      "last_seen": seen, "current": token == current_token})
    return items


def logout_all(conn, workspace_id, keep_token=""):
    rows = conn.execute("SELECT token FROM app_sessions WHERE workspace_id=?",
                        (int(workspace_id),)).fetchall()
    killed = 0
    for (token,) in rows:
        if token == keep_token:
            continue
        conn.execute("DELETE FROM app_sessions WHERE token=?", (token,))
        conn.execute("DELETE FROM session_activity WHERE token=?", (token,))
        killed += 1
    conn.commit()
    return killed


# ---------- 2) فاتورة مبسطة ----------
def simplified_invoice(conn, workspace_id, invoice_id, rate=None):
    rate = DEFAULT_RATE if rate is None else float(rate)
    row = conn.execute("SELECT i.id, i.invoice_date, i.total, c.id, COALESCE(c.company,c.name), "
                       "COALESCE(c.phone,''), COALESCE(c.address,'') "
                       "FROM invoices i JOIN customers c ON c.id=i.customer_id "
                       "WHERE i.id=? AND i.tenant_id=?",
                       (int(invoice_id), int(workspace_id))).fetchone()
    if not row:
        return None, "الفاتورة مش موجودة."
    lines = conn.execute("SELECT qi.description, qi.quantity, qi.unit_price, qi.total "
                         "FROM quote_items qi "
                         "WHERE qi.quote_id=(SELECT quote_id FROM invoices WHERE id=? AND tenant_id=?) "
                         "AND qi.tenant_id=? ORDER BY qi.id",
                         (int(invoice_id), int(workspace_id), int(workspace_id))).fetchall()
    gross = float(row[2] or 0)
    net = round(gross * 100.0 / (100.0 + float(rate or 0)), 2)
    vat = round(gross - net, 2)
    return {"invoice_id": row[0], "date": row[1], "customer_id": row[3],
            "customer": row[4], "phone": row[5], "address": row[6],
            "lines": [{"description": l[0], "quantity": float(l[1] or 0),
                       "unit_price": float(l[2] or 0), "total": float(l[3] or 0)} for l in lines],
            "net": net, "vat": vat, "gross": gross, "rate": float(rate or 0)}, None


# ---------- 3) تصدير الفاتورة الإلكترونية ----------
def eta_export(conn, workspace_id, year, month, rate=None, profile=None):
    rate = DEFAULT_RATE if rate is None else float(rate)
    start = "%04d-%02d-01" % (int(year), int(month))
    nxt = datetime(int(year) + (1 if int(month) == 12 else 0),
                   1 if int(month) == 12 else int(month) + 1, 1).strftime("%Y-%m-%d")
    rows = conn.execute("SELECT i.id, i.invoice_date, i.total, COALESCE(c.company,''), c.name, "
                        "COALESCE(c.tax_id,''), COALESCE(c.address,'') "
                        "FROM invoices i JOIN customers c ON c.id=i.customer_id "
                        "WHERE i.tenant_id=? AND i.invoice_date>=? AND i.invoice_date<? "
                        "ORDER BY i.id",
                        (int(workspace_id), start, nxt)).fetchall()
    profile = profile or {}
    docs = []
    for inv_id, date, total, company, name, tax_id, address in rows:
        gross = float(total or 0)
        net = round(gross * 100.0 / (100.0 + float(rate or 0)), 2)
        lines = conn.execute("SELECT qi.description, qi.quantity, qi.unit_price, qi.total "
                             "FROM quote_items qi "
                             "WHERE qi.quote_id=(SELECT quote_id FROM invoices WHERE id=? AND tenant_id=?) "
                             "AND qi.tenant_id=? ORDER BY qi.id",
                             (inv_id, int(workspace_id), int(workspace_id))).fetchall()
        docs.append({
            "documentType": "I", "documentNumber": str(inv_id),
            "dateTimeIssued": str(date),
            "seller": {"name": profile.get("name") or "", "taxId": profile.get("tax_id") or "",
                       "address": profile.get("address") or ""},
            "buyer": {"name": company or name or "", "taxId": tax_id or "", "address": address or ""},
            "totalAmount": round(gross, 2), "netAmount": net,
            "totalTax": round(gross - net, 2),
            "lines": [{"description": l[0], "quantity": float(l[1] or 0),
                       "unitPrice": float(l[2] or 0), "lineTotal": float(l[3] or 0)} for l in lines]})
    return {"month": start[:7], "count": len(docs), "documents": docs}


# ---------- 4) إقرار ض.ق.م الشهري ----------
def vat_return(conn, workspace_id, year, month, rate=None):
    rate = DEFAULT_RATE if rate is None else float(rate)
    start = "%04d-%02d-01" % (int(year), int(month))
    nxt = datetime(int(year) + (1 if int(month) == 12 else 0),
                   1 if int(month) == 12 else int(month) + 1, 1).strftime("%Y-%m-%d")
    inv = conn.execute("""SELECT COALESCE(SUM(total),0), COUNT(*) FROM invoices
                          WHERE tenant_id=? AND invoice_date>=? AND invoice_date<?""",
                       (int(workspace_id), start, nxt)).fetchone()
    credits = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM credit_notes
                              WHERE tenant_id=? AND substr(created_at,1,10)>=? AND substr(created_at,1,10)<?""",
                           (int(workspace_id), start, nxt)).fetchone()
    exp = conn.execute("""SELECT COALESCE(SUM(amount),0), COALESCE(SUM(vat_amount),0)
                          FROM expenses WHERE tenant_id=? AND expense_date>=? AND expense_date<?""",
                       (int(workspace_id), start, nxt)).fetchone()
    gross_sales = float(inv[0] or 0) - float(credits[0] or 0)
    net_sales = round(gross_sales * 100.0 / (100.0 + float(rate or 0)), 2)
    sales_vat = round(gross_sales - net_sales, 2)
    purchases_vat = round(float(exp[1] or 0), 2)
    net_due = round(sales_vat - purchases_vat, 2)
    return {"month": start[:7], "rate": float(rate or 0),
            "invoices": int(inv[1] or 0),
            "sales_gross": round(gross_sales, 2), "sales_net": net_sales,
            "sales_vat": sales_vat, "credits": round(float(credits[0] or 0), 2),
            "purchases_total": round(float(exp[0] or 0), 2),
            "purchases_vat": purchases_vat,
            "net_due": net_due,
            "state": "مستحق" if net_due >= 0 else "رصيد ليك"}


# ---------- 5) قائمة فحص الزيارة ----------
# بنود القائمة بتتخزن بمفتاح ثابت (check.*) مش بنص عربي، عشان الشاشة والطباعة
# يقدروا يعرضوها بأي لغة. CHECK_LABELS فيه (المفتاح: (عربي، إنجليزي)).
CHECK_LABELS = {
    "check.arrival": ("الوصول للموقع والسلامة", "Site access and safety"),
    "check.visual": ("فحص المعدة بصريًا", "Visual equipment check"),
    "check.run": ("تشغيل المعدة واختبارها", "Run and test the equipment"),
    "check.lube": ("تزييت / تنظيف / شد", "Lubricate / clean / tighten"),
    "check.parts": ("قطع غيار متغيرة", "Parts replaced"),
    "check.final": ("تجربة نهائية مع العميل", "Final test with the customer"),
    "check.new": ("بند جديد", "New item"),
}
DEFAULT_CHECKS = ["check.arrival", "check.visual", "check.run",
                  "check.lube", "check.parts", "check.final"]


def check_key(label):
    """بنحوّل أي ليبل (مفتاح أو نص عربي أو إنجليزي) لمفتاح البند.
    الليبل المخصص اللي المستخدم كتبه بنسيبه زي ما هو."""
    text = str(label or "").strip()
    if not text:
        return ""
    if text in CHECK_LABELS:
        return text
    for key, pair in CHECK_LABELS.items():
        if text == pair[0] or text == pair[1]:
            return key
    return text


def check_label(key, language="ar"):
    """نص البند باللغة المطلوبة (لو المفتاح معروف)."""
    pair = CHECK_LABELS.get(str(key or "").strip())
    if not pair:
        return str(key or "")
    return pair[1] if str(language or "ar").lower().startswith("en") else pair[0]


def migrate_check_labels(conn):
    """ترحيل: بنود محفوظة بالنص العربي (أو الإنجليزي) بتتحول لمفاتيح."""
    fixed = 0
    for key, pair in CHECK_LABELS.items():
        for text in pair:
            if text == key:
                continue
            cur = conn.execute("UPDATE report_checks SET label=? WHERE label=?", (key, text))
            fixed += cur.rowcount or 0
    conn.commit()
    return fixed


def report_checks(conn, workspace_id, report_id):
    rows = conn.execute("""SELECT label, ok, COALESCE(note,'') FROM report_checks
                           WHERE report_id=? AND tenant_id=? ORDER BY position, id""",
                        (int(report_id), int(workspace_id))).fetchall()
    return [{"label": r[0], "ok": bool(r[1]), "note": r[2]} for r in rows]


def save_checks(conn, workspace_id, report_id, items):
    row = conn.execute("SELECT id FROM maintenance_reports WHERE id=? AND tenant_id=?",
                       (int(report_id), int(workspace_id))).fetchone()
    if not row:
        return None, "الزيارة مش موجودة."
    conn.execute("DELETE FROM report_checks WHERE report_id=? AND tenant_id=?",
                 (int(report_id), int(workspace_id)))
    placed = 0
    for pos, item in enumerate(items or []):
        label = check_key((item or {}).get("label"))
        if not label:
            continue
        conn.execute("""INSERT INTO report_checks(report_id,tenant_id,label,ok,note,position)
                        VALUES(?,?,?,?,?,?)""",
                     (int(report_id), int(workspace_id), label,
                      1 if (item or {}).get("ok") else 0,
                      str((item or {}).get("note") or "")[:200], pos))
        placed += 1
    conn.commit()
    return {"report_id": int(report_id), "saved": placed}, None


def checks_summary(conn, workspace_id, report_id):
    items = report_checks(conn, workspace_id, report_id)
    done = len([i for i in items if i["ok"]])
    return {"items": items, "total": len(items), "ok": done,
            "failed": len(items) - done}


# ---------- 6) الفواتير المتكررة ----------
def add_recurring(conn, workspace_id, customer_id, title, items, frequency_days,
                  next_date, user_id):
    title = (title or "").strip()
    if not title:
        return None, "اكتب اسم الفاتورة المتكررة."
    if not items:
        return None, "ضيف بند واحد على الأقل."
    if frequency_days in (None, ""):
        freq = 30
    else:
        try:
            freq = int(frequency_days)
        except (TypeError, ValueError):
            return None, "التكرار لازم يكون رقم أيام."
    if freq < 1:
        return None, "التكرار لازم يوم على الأقل."
    try:
        datetime.strptime(str(next_date)[:10], "%Y-%m-%d")
    except Exception:
        return None, "تاريخ البداية غلط (YYYY-MM-DD)."
    cur = conn.execute("INSERT INTO recurring_invoices(tenant_id,customer_id,title,items_json,"
                       "frequency_days,next_date,active,created_by,created_at,runs) "
                       "VALUES(?,?,?,?,?,?,1,?,?,0)",
                       (int(workspace_id), int(customer_id), title, json.dumps(items, ensure_ascii=False),
                        freq, str(next_date)[:10], int(user_id), now()))
    conn.commit()
    return {"id": cur.lastrowid, "title": title, "next_date": str(next_date)[:10],
            "frequency_days": freq}, None


def list_recurring(conn, workspace_id):
    rows = conn.execute("SELECT r.id, r.customer_id, COALESCE(c.company,c.name), r.title, "
                        "r.frequency_days, r.next_date, r.active, r.runs, COALESCE(r.last_run,'') "
                        "FROM recurring_invoices r LEFT JOIN customers c ON c.id=r.customer_id "
                        "WHERE r.tenant_id=? ORDER BY r.active DESC, r.next_date LIMIT 100",
                        (int(workspace_id),)).fetchall()
    return [{"id": r[0], "customer_id": r[1], "customer": r[2], "title": r[3],
             "frequency_days": r[4], "next_date": r[5], "active": bool(r[6]),
             "runs": r[7], "last_run": r[8]} for r in rows]


def due_recurring_all(conn, today=None):
    """كل القوالب المستحقة على كل الشركات — للتشغيل التلقائي من السيرفر."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    rows = conn.execute("SELECT DISTINCT tenant_id FROM recurring_invoices "
                        "WHERE active=1 AND next_date<=?", (str(today)[:10],)).fetchall()
    return [int(r[0]) for r in rows]


def due_recurring(conn, workspace_id, today=None):
    today = today or datetime.now().strftime("%Y-%m-%d")
    rows = conn.execute("SELECT id, customer_id, title, items_json, frequency_days, next_date "
                        "FROM recurring_invoices WHERE tenant_id=? AND active=1 AND next_date<=? "
                        "ORDER BY next_date LIMIT 50", (int(workspace_id), str(today)[:10])).fetchall()
    return [{"id": r[0], "customer_id": r[1], "title": r[2],
             "items": json.loads(r[3] or "[]"), "frequency_days": r[4],
             "next_date": r[5]} for r in rows]


def claim_due(conn, recurring_id, workspace_id, expected_next, when=None):
    """حجز ذري: مفيش اتنين يعملوا نفس الفاتورة في نفس اللحظة."""
    freq_row = conn.execute("SELECT frequency_days, next_date FROM recurring_invoices "
                            "WHERE id=? AND tenant_id=? AND active=1",
                            (int(recurring_id), int(workspace_id))).fetchone()
    if not freq_row:
        return None
    freq, current = int(freq_row[0] or 30), str(freq_row[1])[:10]
    if expected_next and str(expected_next)[:10] != current:
        return None
    try:
        base = datetime.strptime(current, "%Y-%m-%d")
    except Exception:
        base = datetime.now()
    upcoming = (base + timedelta(days=freq)).strftime("%Y-%m-%d")
    cur = conn.execute("UPDATE recurring_invoices SET next_date=?, last_run=?, runs=runs+1 "
                       "WHERE id=? AND tenant_id=? AND next_date=? AND active=1",
                       (upcoming, when or now(), int(recurring_id), int(workspace_id), current))
    conn.commit()
    if cur.rowcount != 1:
        return None
    return {"id": int(recurring_id), "next_date": upcoming, "previous": current}


def claim_period(conn, recurring_id, workspace_id, period_date, when=None):
    """حجز دورة واحدة ذريًا. لو الدورة اتعملت قبل كده بيرجع None (مفيش تكرار)."""
    try:
        cur = conn.execute("INSERT INTO recurring_runs(tenant_id,recurring_id,period_date,created_at) "
                           "VALUES(?,?,?,?)",
                           (int(workspace_id), int(recurring_id), str(period_date)[:10],
                            when or now()))
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None
    except Exception:
        return None


def attach_invoice(conn, run_id, invoice_id):
    conn.execute("UPDATE recurring_runs SET invoice_id=? WHERE id=?", (int(invoice_id), int(run_id)))
    conn.commit()
    return True


def drop_period(conn, run_id):
    conn.execute("DELETE FROM recurring_runs WHERE id=?", (int(run_id),))
    conn.commit()
    return True


def release_claim(conn, recurring_id, workspace_id, previous):
    conn.execute("UPDATE recurring_invoices SET next_date=?, runs=CASE WHEN runs>0 THEN runs-1 ELSE 0 END "
                 "WHERE id=? AND tenant_id=?", (str(previous)[:10], int(recurring_id), int(workspace_id)))
    conn.commit()
    return True


def mark_ran(conn, recurring_id, workspace_id, when=None):
    row = conn.execute("SELECT frequency_days, next_date FROM recurring_invoices "
                       "WHERE id=? AND tenant_id=?",
                       (int(recurring_id), int(workspace_id))).fetchone()
    if not row:
        return None
    freq, next_date = int(row[0] or 30), str(row[1])[:10]
    try:
        base = datetime.strptime(next_date, "%Y-%m-%d")
    except Exception:
        base = datetime.now()
    upcoming = (base + timedelta(days=freq)).strftime("%Y-%m-%d")
    conn.execute("UPDATE recurring_invoices SET next_date=?, last_run=?, runs=runs+1 "
                 "WHERE id=? AND tenant_id=?",
                 (upcoming, when or now(), int(recurring_id), int(workspace_id)))
    conn.commit()
    return {"id": int(recurring_id), "next_date": upcoming}


def toggle_recurring(conn, recurring_id, workspace_id, active):
    conn.execute("UPDATE recurring_invoices SET active=? WHERE id=? AND tenant_id=?",
                 (1 if active else 0, int(recurring_id), int(workspace_id)))
    conn.commit()
    return {"id": int(recurring_id), "active": bool(active)}
