# -*- coding: utf-8 -*-
"""التشغيل: تقويم، تأجيل، تنبيهات، SLA، بحث شامل، مواقع، تقرير أسبوعي."""
from datetime import datetime, timedelta


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(contracts)").fetchall()]
    for name, ddl in (("sla_days", "INTEGER"), ("reschedule_reason", "TEXT")):
        if name not in cols:
            conn.execute("ALTER TABLE contracts ADD COLUMN %s %s" % (name, ddl))
    conn.execute("""CREATE TABLE IF NOT EXISTS customer_sites (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
        customer_id INTEGER NOT NULL, name TEXT NOT NULL, address TEXT,
        contact TEXT, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ops_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
        kind TEXT NOT NULL, ref_id INTEGER, note TEXT, created_at TEXT NOT NULL)""")
    conn.commit()


def calendar(conn, workspace_id, year=None, month=None, technician_id=None):
    today = datetime.now()
    year = int(year or today.year)
    month = int(month or today.month)
    start = datetime(year, month, 1)
    nxt = datetime(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
    rows = conn.execute("""SELECT c.id, c.next_due, COALESCE(cu.company,cu.name), COALESCE(c.equipment,''),
                                  COALESCE(c.technician,''), c.technician_id, COALESCE(c.sla_days,0)
                           FROM contracts c JOIN customers cu ON cu.id=c.customer_id
                           WHERE c.tenant_id=? AND c.active=1 AND c.next_due>=? AND c.next_due<?""",
                        (workspace_id, start.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d"))).fetchall()
    days = {}
    for cid, due, customer, equipment, tech, tech_id, sla in rows:
        if technician_id and tech_id not in (None, int(technician_id)):
            continue
        days.setdefault(str(due)[:10], []).append({
            "contract_id": cid, "customer": customer, "equipment": equipment,
            "technician": tech or "", "sla_days": sla})
    return {"year": year, "month": month, "days": days}


def reschedule(conn, workspace_id, contract_id, new_date, reason=""):
    try:
        cid = int(contract_id)
    except (TypeError, ValueError):
        return None, "اختار العقد الأول."
    row = conn.execute("SELECT next_due FROM contracts WHERE id=? AND tenant_id=?",
                       (cid, workspace_id)).fetchone()
    if not row:
        return None, "العقد مش موجود."
    try:
        datetime.strptime(str(new_date)[:10], "%Y-%m-%d")
    except Exception:
        return None, "التاريخ غلط (YYYY-MM-DD)."
    conn.execute("UPDATE contracts SET next_due=?, reschedule_reason=? WHERE id=? AND tenant_id=?",
                 (str(new_date)[:10], (reason or "")[:200], cid, workspace_id))
    conn.execute("INSERT INTO ops_log(tenant_id,kind,ref_id,note,created_at) VALUES(?,?,?,?,?)",
                 (workspace_id, "reschedule", cid,
                  "%s -> %s (%s)" % (row[0], str(new_date)[:10], reason or ""), now()))
    conn.commit()
    return {"contract_id": cid, "old": row[0], "new": str(new_date)[:10]}, None


def sla_status(conn, workspace_id):
    rows = conn.execute("""SELECT c.id, COALESCE(cu.company,cu.name), c.next_due,
                                  COALESCE(c.sla_days,0), COALESCE(c.technician,'')
                           FROM contracts c JOIN customers cu ON cu.id=c.customer_id
                           WHERE c.tenant_id=? AND c.active=1 ORDER BY c.next_due""",
                        (workspace_id,)).fetchall()
    items, ok, late = [], 0, 0
    for cid, customer, due, sla, tech in rows:
        try:
            days = (datetime.now() - datetime.strptime(str(due)[:10], "%Y-%m-%d")).days
        except Exception:
            days = 0
        if days <= 0:
            status = "in_time"
            ok += 1
        elif sla and days <= sla:
            status = "grace"
        else:
            status = "breach"
            late += 1
        items.append({"contract_id": cid, "customer": customer, "due": due,
                      "days_late": max(0, days), "sla_days": sla, "status": status,
                      "technician": tech})
    return {"items": items, "in_time": ok, "breached": late, "total": len(items)}


def alerts(conn, workspace_id):
    out = []
    for row in conn.execute("""SELECT c.id, COALESCE(cu.company,cu.name), c.next_due
                               FROM contracts c JOIN customers cu ON cu.id=c.customer_id
                               WHERE c.tenant_id=? AND c.active=1""", (workspace_id,)).fetchall():
        try:
            days = (datetime.now() - datetime.strptime(str(row[2])[:10], "%Y-%m-%d")).days
        except Exception:
            continue
        if days > 0:
            out.append({"kind": "overdue_visit", "level": "high" if days > 7 else "med",
                        "text": "زيارة متأخرة %d يوم — %s" % (days, row[1]),
                        "ref": {"contract_id": row[0]}})
    for row in conn.execute("""SELECT id, name, quantity, min_quantity FROM parts
                               WHERE tenant_id=? AND min_quantity>0 AND quantity<=min_quantity""",
                            (workspace_id,)).fetchall():
        out.append({"kind": "low_stock", "level": "med",
                    "text": "المخزون تحت الحد — %s (باقي %s)" % (row[1], row[2]),
                    "ref": {"part_id": row[0]}})
    for row in conn.execute("""SELECT i.id, COALESCE(cu.company,cu.name), i.invoice_date, i.total,
                                      COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                                WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0)
                               FROM invoices i JOIN customers cu ON cu.id=i.customer_id
                               WHERE i.tenant_id=?""", (workspace_id,)).fetchall():
        remaining = float(row[3] or 0) - float(row[4] or 0)
        if remaining > 0.01:
            try:
                days = (datetime.now() - datetime.strptime(str(row[2])[:10], "%Y-%m-%d")).days
            except Exception:
                days = 0
            if days > 30:
                out.append({"kind": "unpaid_invoice", "level": "high" if days > 60 else "med",
                            "text": "فاتورة غير محصّلة %.2f — %s (%d يوم)" % (remaining, row[1], days),
                            "ref": {"invoice_id": row[0]}})
    order = {"high": 0, "med": 1, "low": 2}
    out.sort(key=lambda a: order.get(a["level"], 3))
    return {"items": out, "count": len(out)}


# ---------- بحث شامل ----------
def search(conn, workspace_id, term):
    term = (term or "").strip()
    if len(term) < 2:
        return {"query": term, "results": []}
    like = "%" + term + "%"
    out = []
    for cid, company, name, phone in conn.execute(
            """SELECT id, company, name, COALESCE(phone,'') FROM customers
               WHERE tenant_id=? AND (company LIKE ? OR name LIKE ? OR phone LIKE ?) LIMIT 15""",
            (workspace_id, like, like, like)).fetchall():
        out.append({"type": "customer", "id": cid, "title": company or name,
                    "sub": phone, "route": "customer"})
    for iid, total, date in conn.execute(
            """SELECT i.id, i.total, i.invoice_date FROM invoices i
               JOIN customers c ON c.id=i.customer_id
               WHERE i.tenant_id=? AND (CAST(i.id AS TEXT) LIKE ? OR c.company LIKE ? OR c.name LIKE ?)
               LIMIT 15""", (workspace_id, like, like, like)).fetchall():
        out.append({"type": "invoice", "id": iid, "title": "فاتورة %s" % iid,
                    "sub": "%s · %.2f" % (date, total), "route": "invoices"})
    for rid, equipment, problem, cust in conn.execute(
            """SELECT r.id, r.equipment, r.problem, r.customer_id FROM maintenance_reports r
               WHERE r.tenant_id=? AND (r.equipment LIKE ? OR r.problem LIKE ? OR r.solution LIKE ?)
               LIMIT 15""", (workspace_id, like, like, like)).fetchall():
        out.append({"type": "report", "id": rid, "title": equipment, "sub": problem,
                    "route": "reports", "customer_id": cust})
    for pid, name, qty in conn.execute(
            """SELECT id, name, quantity FROM parts WHERE tenant_id=? AND name LIKE ? LIMIT 10""",
            (workspace_id, like)).fetchall():
        out.append({"type": "part", "id": pid, "title": name, "sub": "باقي %s" % qty,
                    "route": "parts"})
    return {"query": term, "results": out, "count": len(out)}


# ---------- مواقع العميل ----------
def add_site(conn, workspace_id, customer_id, name, address="", contact=""):
    if not (name or "").strip():
        return None, "اكتب اسم الموقع."
    cur = conn.execute("""INSERT INTO customer_sites(tenant_id,customer_id,name,address,contact,created_at)
                          VALUES(?,?,?,?,?,?)""",
                       (workspace_id, int(customer_id), name.strip(), address or "", contact or "", now()))
    conn.commit()
    return cur.lastrowid, None


def list_sites(conn, workspace_id, customer_id=None):
    sql = """SELECT s.id, s.customer_id, s.name, COALESCE(s.address,''), COALESCE(s.contact,''),
                    COALESCE(c.company,c.name)
             FROM customer_sites s JOIN customers c ON c.id=s.customer_id
             WHERE s.tenant_id=?"""
    args = [workspace_id]
    if customer_id:
        sql += " AND s.customer_id=?"
        args.append(int(customer_id))
    sql += " ORDER BY s.id DESC"
    return [{"id": r[0], "customer_id": r[1], "name": r[2], "address": r[3],
             "contact": r[4], "customer": r[5]} for r in conn.execute(sql, args).fetchall()]


# ---------- تقرير تشغيلي أسبوعي ----------
def weekly_ops(conn, workspace_id, days=7):
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    visits = conn.execute("""SELECT COUNT(*) FROM maintenance_reports
                             WHERE tenant_id=? AND report_date>=?""",
                          (workspace_id, since)).fetchone()[0]
    done_contracts = conn.execute("""SELECT COUNT(*) FROM contracts
                                     WHERE tenant_id=? AND last_done>=?""",
                                  (workspace_id, since)).fetchone()[0]
    overdue = conn.execute("""SELECT COUNT(*) FROM contracts WHERE tenant_id=? AND active=1
                              AND next_due<?""", (workspace_id, datetime.now().strftime("%Y-%m-%d"))).fetchone()[0]
    sla = sla_status(conn, workspace_id)
    collected = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM invoice_payments
                                WHERE tenant_id=? AND payment_date>=?""",
                             (workspace_id, since)).fetchone()[0]
    spent = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM expenses
                            WHERE tenant_id=? AND expense_date>=?""",
                         (workspace_id, since)).fetchone()[0]
    return {"since": since, "visits": visits, "contracts_done": done_contracts,
            "overdue": overdue, "sla_in_time": sla["in_time"], "sla_breached": sla["breached"],
            "collected": round(float(collected or 0), 2), "spent": round(float(spent or 0), 2)}
