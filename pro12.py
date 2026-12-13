# -*- coding: utf-8 -*-
"""العميل يقول «حوّلت المبلغ» من لينك الفاتورة، وصاحب البرنامج يأكّد التحصيل."""
from datetime import datetime


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS payment_claims (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL,
        invoice_id INTEGER NOT NULL,
        claimed_by TEXT,
        amount REAL NOT NULL DEFAULT 0,
        note TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        resolved_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_claims_ws ON payment_claims(tenant_id, status)")
    conn.commit()


def _remaining(conn, workspace_id, invoice_id):
    row = conn.execute("""SELECT i.total
                                - COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                            WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0)
                                - COALESCE((SELECT SUM(cn.amount) FROM credit_notes cn
                                            WHERE cn.invoice_id=i.id AND cn.tenant_id=i.tenant_id),0)
                          FROM invoices i WHERE i.id=? AND i.tenant_id=?""",
                       (int(invoice_id), int(workspace_id))).fetchone()
    if not row:
        return None
    return round(float(row[0] or 0), 2)


def claim(conn, workspace_id, invoice_id, name, amount, note):
    remaining = _remaining(conn, workspace_id, invoice_id)
    if remaining is None:
        return None, "الفاتورة مش موجودة."
    if remaining <= 0:
        return None, "الفاتورة محصّلة بالكامل."
    pend = conn.execute("""SELECT id, amount, created_at FROM payment_claims
                           WHERE tenant_id=? AND invoice_id=? AND status='pending'
                           ORDER BY id DESC LIMIT 1""",
                        (int(workspace_id), int(invoice_id))).fetchone()
    if pend:
        return {"already": True, "id": pend[0], "amount": float(pend[1] or 0)}, None
    try:
        value = round(float(amount or remaining), 2)
    except (TypeError, ValueError):
        value = remaining
    if value <= 0:
        value = remaining
    if value > remaining + 0.01:
        value = remaining
    who = " ".join((name or "").split())[:80]
    cur = conn.execute("""INSERT INTO payment_claims(tenant_id, invoice_id, claimed_by, amount, note,
                                                     status, created_at)
                          VALUES(?,?,?,?,?,'pending',?)""",
                       (int(workspace_id), int(invoice_id), who, value,
                        " ".join((note or "").split())[:200], now()))
    conn.commit()
    return {"already": False, "id": cur.lastrowid, "amount": value, "remaining": remaining}, None


def pending(conn, workspace_id):
    rows = conn.execute("""SELECT c.id, c.invoice_id, c.claimed_by, c.amount, c.note, c.created_at,
                                  COALESCE(i.total,0),
                                  COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                            WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0),
                                  COALESCE(i.customer_id,0)
                           FROM payment_claims c JOIN invoices i ON i.id=c.invoice_id
                           WHERE c.tenant_id=? AND c.status='pending'
                           ORDER BY c.id DESC LIMIT 50""",
                        (int(workspace_id),)).fetchall()
    out = []
    for r in rows:
        cust = None
        try:
            cust = _customer_name(conn, workspace_id, r[8])
        except Exception:
            cust = ""
        out.append({"id": int(r[0]), "invoice_id": int(r[1]), "by": r[2] or "",
                    "amount": float(r[3] or 0), "note": r[4] or "", "at": r[5],
                    "total": float(r[6] or 0), "paid": float(r[7] or 0),
                    "remaining": round(float(r[6] or 0) - float(r[7] or 0), 2),
                    "customer": cust or ""})
    return out


def _customer_name(conn, workspace_id, customer_id):
    row = conn.execute("SELECT COALESCE(company,''), COALESCE(name,'') FROM customers "
                       "WHERE id=? AND tenant_id=?", (int(customer_id), int(workspace_id))).fetchone()
    if not row:
        return ""
    return " - ".join(x for x in row if x) or ""


def resolve(conn, workspace_id, claim_id, status):
    row = conn.execute("""SELECT id, invoice_id, amount FROM payment_claims
                          WHERE id=? AND tenant_id=? AND status='pending'""",
                       (int(claim_id), int(workspace_id))).fetchone()
    if not row:
        return None, "الطلب مش موجود أو اتحل خلاص."
    conn.execute("UPDATE payment_claims SET status=?, resolved_at=? WHERE id=? AND tenant_id=?",
                 (status, now(), int(claim_id), int(workspace_id)))
    conn.commit()
    return {"id": int(row[0]), "invoice_id": int(row[1]), "amount": float(row[2] or 0)}, None


def claim_state(conn, workspace_id, invoice_id):
    row = conn.execute("""SELECT id, amount, created_at FROM payment_claims
                          WHERE tenant_id=? AND invoice_id=? AND status='pending'
                          ORDER BY id DESC LIMIT 1""",
                       (int(workspace_id), int(invoice_id))).fetchone()
    if not row:
        return None
    return {"id": int(row[0]), "amount": float(row[1] or 0), "at": row[2]}
