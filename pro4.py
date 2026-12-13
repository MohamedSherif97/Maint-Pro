# -*- coding: utf-8 -*-
"""الفلوس: تحصيلات، أرصدة، تقادم ديون، خزنة، ربح العميل."""
import csv
import io
from datetime import datetime


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    for table in ("invoice_payments", "expenses"):
        existing = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if "box_id" not in existing:
            conn.execute("ALTER TABLE %s ADD COLUMN box_id INTEGER" % table)
    ecols = [r[1] for r in conn.execute("PRAGMA table_info(expenses)").fetchall()]
    if "customer_id" not in ecols:
        conn.execute("ALTER TABLE expenses ADD COLUMN customer_id INTEGER")
    conn.execute("""CREATE TABLE IF NOT EXISTS treasury (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
        name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'cash',
        opening REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS treasury_moves (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
        box_id INTEGER NOT NULL, direction TEXT NOT NULL, amount REAL NOT NULL,
        ref_kind TEXT, ref_id INTEGER, note TEXT, created_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tm_tenant ON treasury_moves(tenant_id)")
    conn.commit()


def default_box(conn, workspace_id):
    row = conn.execute("SELECT id FROM treasury WHERE tenant_id=? ORDER BY id LIMIT 1",
                       (workspace_id,)).fetchone()
    if row:
        return row[0]
    cur = conn.execute("""INSERT INTO treasury(tenant_id,name,kind,opening,created_at)
                          VALUES(?,?,?,?,?)""", (workspace_id, "الخزنة الرئيسية", "cash", 0, now()))
    conn.commit()
    return cur.lastrowid


def move(conn, workspace_id, box_id, direction, amount, ref_kind=None, ref_id=None, note=""):
    box_id = box_id or default_box(conn, workspace_id)
    conn.execute("""INSERT INTO treasury_moves(tenant_id,box_id,direction,amount,ref_kind,ref_id,note,created_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                 (workspace_id, int(box_id), direction, float(amount), ref_kind,
                  ref_id, note or "", now()))
    conn.commit()
    return box_id


def treasury_summary(conn, workspace_id):
    boxes = conn.execute("SELECT id, name, kind, opening FROM treasury WHERE tenant_id=? ORDER BY id",
                         (workspace_id,)).fetchall()
    out = []
    for box_id, name, kind, opening in boxes:
        ins = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM treasury_moves
                              WHERE tenant_id=? AND box_id=? AND direction='in'""",
                           (workspace_id, box_id)).fetchone()[0]
        outs = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM treasury_moves
                               WHERE tenant_id=? AND box_id=? AND direction='out'""",
                            (workspace_id, box_id)).fetchone()[0]
        balance = float(opening or 0) + float(ins or 0) - float(outs or 0)
        out.append({"id": box_id, "name": name, "kind": kind, "in": round(float(ins or 0), 2),
                    "out": round(float(outs or 0), 2), "balance": round(balance, 2)})
    return {"boxes": out, "total": round(sum(b["balance"] for b in out), 2)}


def payments_list(conn, workspace_id, invoice_id=None, limit=200):
    sql = """SELECT p.id, p.invoice_id, p.amount, p.payment_date, COALESCE(p.method,''),
                    COALESCE(c.company,c.name), p.box_id
             FROM invoice_payments p
             JOIN invoices i ON i.id=p.invoice_id
             JOIN customers c ON c.id=i.customer_id
             WHERE p.tenant_id=?"""
    args = [workspace_id]
    if invoice_id:
        sql += " AND p.invoice_id=?"
        args.append(int(invoice_id))
    sql += " ORDER BY p.id DESC LIMIT ?"
    args.append(int(limit))
    rows = conn.execute(sql, args).fetchall()
    return [{"id": r[0], "invoice_id": r[1], "amount": r[2], "date": r[3],
             "method": r[4], "customer": r[5], "box_id": r[6]} for r in rows]


def customer_balances(conn, workspace_id):
    rows = conn.execute("""SELECT c.id, COALESCE(c.company,c.name) FROM customers c
                           WHERE c.tenant_id=? ORDER BY c.id""", (workspace_id,)).fetchall()
    out = []
    for cid, name in rows:
        total = conn.execute("SELECT COALESCE(SUM(total),0) FROM invoices WHERE customer_id=? AND tenant_id=?",
                             (cid, workspace_id)).fetchone()[0]
        paid = conn.execute("""SELECT COALESCE(SUM(p.amount),0) FROM invoice_payments p
                               JOIN invoices i ON i.id=p.invoice_id
                               WHERE i.customer_id=? AND p.tenant_id=?""",
                            (cid, workspace_id)).fetchone()[0]
        credited = conn.execute("SELECT COALESCE(SUM(amount),0) FROM credit_notes WHERE customer_id=? AND tenant_id=?",
                                (cid, workspace_id)).fetchone()[0]
        out.append({"customer_id": cid, "customer": name,
                    "invoiced": round(float(total or 0), 2),
                    "paid": round(float(paid or 0), 2),
                    "credited": round(float(credited or 0), 2),
                    "balance": round(float(total or 0) - float(paid or 0) - float(credited or 0), 2)})
    return out


def aging(conn, workspace_id):
    rows = conn.execute("""SELECT i.id, COALESCE(c.company,c.name), i.invoice_date, i.total,
                                  COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                            WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0),
                                  COALESCE((SELECT SUM(cn.amount) FROM credit_notes cn
                                            WHERE cn.invoice_id=i.id AND cn.tenant_id=i.tenant_id),0)
                           FROM invoices i JOIN customers c ON c.id=i.customer_id
                           WHERE i.tenant_id=? ORDER BY i.id""", (workspace_id,)).fetchall()
    buckets = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "+90": 0.0}
    items = []
    for inv_id, customer, inv_date, total, paid, credited in rows:
        remaining = float(total or 0) - float(paid or 0) - float(credited or 0)
        if remaining <= 0.01:
            continue
        try:
            days = (datetime.now() - datetime.strptime(str(inv_date)[:10], "%Y-%m-%d")).days
        except Exception:
            days = 0
        key = "0-30" if days <= 30 else ("31-60" if days <= 60 else ("61-90" if days <= 90 else "+90"))
        buckets[key] += remaining
        items.append({"invoice_id": inv_id, "customer": customer, "date": inv_date,
                      "remaining": round(remaining, 2), "days": days, "bucket": key})
    totals = {k: round(v, 2) for k, v in buckets.items()}
    return {"buckets": totals, "items": items, "total": round(sum(totals.values()), 2)}


def customer_profit(conn, workspace_id, customer_id):
    row = conn.execute("SELECT COALESCE(c.company,c.name) FROM customers c WHERE c.id=? AND c.tenant_id=?",
                       (int(customer_id), workspace_id)).fetchone()
    if not row:
        return None
    invoiced = conn.execute("SELECT COALESCE(SUM(total),0) FROM invoices WHERE customer_id=? AND tenant_id=?",
                            (int(customer_id), workspace_id)).fetchone()[0]
    collected = conn.execute("""SELECT COALESCE(SUM(p.amount),0) FROM invoice_payments p
                                JOIN invoices i ON i.id=p.invoice_id
                                WHERE i.customer_id=? AND p.tenant_id=?""",
                             (int(customer_id), workspace_id)).fetchone()[0]
    credited = conn.execute("SELECT COALESCE(SUM(amount),0) FROM credit_notes WHERE customer_id=? AND tenant_id=?",
                            (int(customer_id), workspace_id)).fetchone()[0]
    parts_cost = conn.execute("""SELECT COALESCE(SUM(u.qty * COALESCE(pt.unit_cost,0)),0)
                                 FROM part_usage u
                                 JOIN parts pt ON pt.id=u.part_id
                                 JOIN maintenance_reports r ON r.id=u.report_id
                                 WHERE r.customer_id=? AND u.tenant_id=?""",
                              (int(customer_id), workspace_id)).fetchone()[0]
    expenses = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM expenses
                               WHERE tenant_id=? AND customer_id=?""",
                            (workspace_id, int(customer_id))).fetchone()[0]
    revenue = float(collected or 0)
    cost = float(parts_cost or 0) + float(expenses or 0)
    return {"customer_id": int(customer_id), "customer": row[0],
            "invoiced": round(float(invoiced or 0), 2), "collected": round(revenue, 2),
            "credited": round(float(credited or 0), 2),
            "parts_cost": round(float(parts_cost or 0), 2),
            "expenses": round(float(expenses or 0), 2),
            "profit": round(revenue - cost, 2)}


def payments_csv(conn, workspace_id, month=None):
    rows = payments_list(conn, workspace_id, None, 1000)
    if month:
        rows = [r for r in rows if str(r["date"]).startswith(month)]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["invoice_id", "date", "customer", "amount", "method"])
    for r in rows:
        writer.writerow([r["invoice_id"], r["date"], r["customer"], r["amount"], r["method"]])
    return buf.getvalue()
