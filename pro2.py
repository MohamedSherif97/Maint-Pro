# -*- coding: utf-8 -*-
"""الدفعة الثانية: صلاحيات، استرجاع كلمة السر، إشعارات دائنة، كشف حساب، تقرير ضريبي."""
import json
import secrets
from datetime import datetime, timedelta

PERM_KEYS = ("finance_view", "invoice_create", "customer_edit", "reports_view", "settings_edit")
PERM_LABELS = {
    "finance_view": "يشوف الأرباح والماليات",
    "invoice_create": "يعمل عروض وفواتير",
    "customer_edit": "يضيف ويعدل عملاء",
    "reports_view": "يسجل زيارات وتقارير",
    "settings_edit": "يغير اعدادات الشركة",
}
ROLE_DEFAULTS = {
    "owner": {k: True for k in PERM_KEYS},
    "manager": {"finance_view": True, "invoice_create": True, "customer_edit": True,
                "reports_view": True, "settings_edit": False},
    "staff": {"finance_view": False, "invoice_create": False, "customer_edit": False,
              "reports_view": True, "settings_edit": False},
}


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(customers)").fetchall()]
    for name in ("tax_id", "cr_no"):
        if name not in cols:
            conn.execute("ALTER TABLE customers ADD COLUMN %s TEXT DEFAULT ''" % name)
    mcols = [r[1] for r in conn.execute("PRAGMA table_info(workspace_members)").fetchall()]
    if "last_ip" not in mcols:
        conn.execute("ALTER TABLE workspace_members ADD COLUMN last_ip TEXT DEFAULT ''")
    conn.execute("""CREATE TABLE IF NOT EXISTS member_perms (
        workspace_id INTEGER NOT NULL, user_id INTEGER NOT NULL, perms TEXT NOT NULL,
        PRIMARY KEY(workspace_id, user_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS reset_codes (
        code TEXT PRIMARY KEY, workspace_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS credit_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL,
        customer_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL, amount REAL NOT NULL,
        vat REAL NOT NULL DEFAULT 0, reason TEXT, created_at TEXT NOT NULL,
        created_by INTEGER NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cn_invoice ON credit_notes(invoice_id, tenant_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cn_customer ON credit_notes(customer_id, tenant_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cn_tenant ON credit_notes(tenant_id)")
    conn.commit()


# ---------------- الصلاحيات ----------------
def member_role(conn, workspace_id, user_id):
    row = conn.execute("""SELECT role FROM workspace_members
                          WHERE workspace_id=? AND telegram_user_id=?""",
                       (workspace_id, int(user_id))).fetchone()
    return (row[0] if row and row[0] else "staff")


def get_perms(conn, workspace_id, user_id):
    role = member_role(conn, workspace_id, user_id)
    base = dict(ROLE_DEFAULTS.get(role, ROLE_DEFAULTS["staff"]))
    row = conn.execute("SELECT perms FROM member_perms WHERE workspace_id=? AND user_id=?",
                       (workspace_id, int(user_id))).fetchone()
    if row and row[0]:
        try:
            base.update({k: bool(v) for k, v in json.loads(row[0]).items() if k in PERM_KEYS})
        except Exception:
            pass
    if role == "owner":
        base = {k: True for k in PERM_KEYS}
    return base


def set_perms(conn, workspace_id, user_id, perms):
    clean = {k: bool(perms.get(k)) for k in PERM_KEYS}
    conn.execute("""INSERT INTO member_perms(workspace_id,user_id,perms) VALUES(?,?,?)
                    ON CONFLICT(workspace_id,user_id) DO UPDATE SET perms=?""",
                 (workspace_id, int(user_id), json.dumps(clean), json.dumps(clean)))
    conn.commit()
    return get_perms(conn, workspace_id, user_id)


def allowed(conn, workspace_id, user_id, key):
    return bool(get_perms(conn, workspace_id, user_id).get(key))


# ---------------- استرجاع كلمة السر ----------------
def has_reset_member(conn, workspace_id, user_id):
    return conn.execute("SELECT 1 FROM workspace_members WHERE workspace_id=? AND telegram_user_id=?",
                        (workspace_id, int(user_id))).fetchone() is not None


def create_reset_code(conn, workspace_id, user_id, hours=24):
    from MaintPro_Arabic import is_bot_admin
    if not has_reset_member(conn, workspace_id, user_id) or is_bot_admin(user_id):
        return None
    code = "%06d" % secrets.randbelow(1000000)
    expires = (datetime.now() + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("DELETE FROM reset_codes WHERE user_id=? AND workspace_id=? AND used=0",
                 (int(user_id), workspace_id))
    conn.execute("""INSERT INTO reset_codes(code,workspace_id,user_id,created_at,expires_at)
                    VALUES(?,?,?,?,?)""",
                 (code, workspace_id, int(user_id), now(), expires))
    conn.commit()
    return code


def redeem_reset_code(conn, workspace_id, user_id, code, new_password):
    from MaintPro_Arabic import is_bot_admin
    from pro import change_password
    row = conn.execute("""SELECT r.user_id, r.expires_at, r.used FROM reset_codes r
                          JOIN workspace_members m ON m.workspace_id=r.workspace_id
                              AND m.telegram_user_id=r.user_id
                          WHERE r.code=? AND r.workspace_id=? AND r.user_id=?""",
                       (str(code).strip(), workspace_id, int(user_id))).fetchone()
    if not row or is_bot_admin(user_id):
        return None, "الكود غلط."
    if row[2]:
        return None, "الكود ده اتستخدم قبل كده."
    try:
        if datetime.strptime(row[1], "%Y-%m-%d %H:%M:%S") < datetime.now():
            return None, "الكود انتهت صلاحيته."
    except ValueError:
        pass
    err = change_password(conn, row[0], "", new_password, check_old=False)
    if err:
        return None, err
    conn.execute("UPDATE reset_codes SET used=1 WHERE code=?", (str(code).strip(),))
    conn.commit()
    return row[0], None


# ---------------- إشعارات دائنة ----------------
def add_credit_note(conn, workspace_id, invoice_id, amount, reason, user_id, vat_rate=None):
    try:
        iid = int(invoice_id)
    except (TypeError, ValueError):
        return None, "الفاتورة مش موجودة."
    row = conn.execute("SELECT customer_id, total FROM invoices WHERE id=? AND tenant_id=?",
                       (iid, workspace_id)).fetchone()
    if not row:
        return None, "الفاتورة مش موجودة."
    try:
        amount = round(float(amount or 0), 2)
    except (TypeError, ValueError):
        return None, "المبلغ غلط."
    if amount <= 0:
        return None, "المبلغ لازم يكون أكبر من صفر."
    paid = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM invoice_payments
                           WHERE invoice_id=? AND tenant_id=?""",
                        (iid, workspace_id)).fetchone()[0]
    credited = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM credit_notes
                               WHERE invoice_id=? AND tenant_id=?""",
                            (iid, workspace_id)).fetchone()[0]
    remaining = float(row[1] or 0) - float(paid or 0) - float(credited or 0)
    if amount > remaining + 0.01:
        return None, "المبلغ أكبر من المتبقي على الفاتورة (%.2f)." % remaining
    rate = 14.0 if vat_rate is None or str(vat_rate).strip() == "" else float(vat_rate)
    vat = round(amount * rate / (100 + rate), 2) if rate else 0.0
    cur = conn.execute("""INSERT INTO credit_notes(invoice_id,customer_id,tenant_id,amount,vat,
                          reason,created_at,created_by) VALUES(?,?,?,?,?,?,?,?)""",
                       (iid, row[0], workspace_id, amount, vat,
                        (reason or "").strip()[:200], now(), int(user_id or 0)))
    conn.commit()
    return cur.lastrowid, None


def list_credit_notes(conn, workspace_id, invoice_id=None):
    sql = """SELECT id, invoice_id, amount, vat, COALESCE(reason,''), created_at
             FROM credit_notes WHERE tenant_id=?"""
    args = [workspace_id]
    if invoice_id:
        sql += " AND invoice_id=?"
        args.append(int(invoice_id))
    sql += " ORDER BY id DESC"
    return [{"id": r[0], "invoice_id": r[1], "amount": r[2], "vat": r[3],
             "reason": r[4], "at": r[5]} for r in conn.execute(sql, args).fetchall()]


def get_credit_note(conn, workspace_id, note_id):
    row = conn.execute("""SELECT id, invoice_id, customer_id, amount, vat,
                                 COALESCE(reason,''), created_at
                          FROM credit_notes WHERE id=? AND tenant_id=?""",
                       (int(note_id), workspace_id)).fetchone()
    if not row:
        return None
    return {"id": row[0], "invoice_id": row[1], "customer_id": row[2], "amount": row[3],
            "vat": row[4], "reason": row[5], "at": row[6]}


# ---------------- كشف حساب + تقرير ضريبي ----------------
def customer_statement(conn, workspace_id, customer_id):
    cust = conn.execute("""SELECT id, company, name, phone, address, COALESCE(tax_id,''),
                                  COALESCE(cr_no,'')
                           FROM customers WHERE id=? AND tenant_id=?""",
                        (int(customer_id), workspace_id)).fetchone()
    if not cust:
        return None
    invoices = conn.execute("""SELECT i.id, i.invoice_date, i.total,
                                      COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                                WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0),
                                      COALESCE((SELECT SUM(c.amount) FROM credit_notes c
                                                WHERE c.invoice_id=i.id AND c.tenant_id=i.tenant_id),0)
                               FROM invoices i WHERE i.customer_id=? AND i.tenant_id=?
                               ORDER BY i.id""",
                            (int(customer_id), workspace_id)).fetchall()
    rows, total, paid, credited = [], 0.0, 0.0, 0.0
    for inv_id, date, amount, p, c in invoices:
        rows.append({"id": inv_id, "date": date, "total": float(amount or 0),
                     "paid": float(p or 0), "credited": float(c or 0),
                     "remaining": round(float(amount or 0) - float(p or 0) - float(c or 0), 2)})
        total += float(amount or 0)
        paid += float(p or 0)
        credited += float(c or 0)
    return {"customer": {"id": cust[0], "company": cust[1], "name": cust[2], "phone": cust[3],
                         "address": cust[4], "tax_id": cust[5], "cr_no": cust[6]},
            "invoices": rows,
            "totals": {"total": round(total, 2), "paid": round(paid, 2),
                       "credited": round(credited, 2),
                       "remaining": round(total - paid - credited, 2)}}


def vat_report(conn, workspace_id, year=None, rate=None):
    year = int(year or datetime.now().year)
    rate = 14.0 if rate is None or str(rate).strip() == "" else float(rate)
    rows = conn.execute("""SELECT substr(invoice_date,1,7) AS month,
                                  COUNT(*), COALESCE(SUM(total),0)
                           FROM invoices WHERE tenant_id=? AND substr(invoice_date,1,4)=?
                           GROUP BY month ORDER BY month""",
                        (workspace_id, str(year))).fetchall()
    out, total_gross, total_net, total_vat = [], 0.0, 0.0, 0.0
    for month, count, gross in rows:
        gross = float(gross or 0)
        net = round(gross / (1 + rate / 100.0), 2) if rate else gross
        vat = round(gross - net, 2)
        out.append({"month": month, "count": count, "gross": round(gross, 2),
                    "net": net, "vat": vat})
        total_gross += gross
        total_net += net
        total_vat += vat
    return {"year": year, "rate": rate, "months": out,
            "totals": {"gross": round(total_gross, 2), "net": round(total_net, 2),
                       "vat": round(total_vat, 2)}}


# ---------------- تنبيه جهاز جديد ----------------
def note_login(conn, workspace_id, user_id, ip):
    row = conn.execute("""SELECT COALESCE(last_ip,'') FROM workspace_members
                          WHERE workspace_id=? AND telegram_user_id=?""",
                       (workspace_id, int(user_id))).fetchone()
    previous = (row[0] if row else "") or ""
    is_new = bool(previous) and previous != (ip or "")
    conn.execute("""UPDATE workspace_members SET last_ip=? WHERE workspace_id=?
                    AND telegram_user_id=?""", (ip or "", workspace_id, int(user_id)))
    conn.commit()
    return is_new
