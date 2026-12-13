# -*- coding: utf-8 -*-
"""البنود الجاهزة: بنود أسعار محفوظة تتحط في عرض السعر بضغطة."""
from datetime import datetime


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


DEFAULTS = [
    ("زيارة معاينة وفحص", "زيارة", 150.0),
    ("زيارة صيانة (ساعة عمل)", "ساعة", 250.0),
    ("تغيير سير / بلي", "قطعة", 400.0),
    ("تنظيف مكيف + شحن فريون", "وحدة", 600.0),
    ("تركيب مروحة سقف", "قطعة", 200.0),
    ("شغل كهرباء (نقطة)", "نقطة", 180.0),
    ("شغل سباكة (نقطة)", "نقطة", 200.0),
    ("دهان حوائط", "متر", 45.0),
    ("تركيب ستائر / أثاث", "قطعة", 300.0),
    ("قطع غيار (حسب الفاتورة)", "قطعة", 0.0),
]


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS service_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        unit TEXT NOT NULL DEFAULT 'قطعة',
        price REAL NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_service_ws ON service_items(workspace_id)")
    conn.commit()


def _clean_name(v):
    return " ".join((v or "").split())[:120]


def seed_defaults(conn, workspace_id):
    row = conn.execute("SELECT COUNT(*) FROM service_items WHERE workspace_id=?",
                       (int(workspace_id),)).fetchone()
    if row and row[0]:
        return 0
    for name, unit, price in DEFAULTS:
        conn.execute("INSERT INTO service_items(workspace_id,name,unit,price,created_at) "
                     "VALUES(?,?,?,?,?)", (int(workspace_id), name, unit, float(price), now()))
    conn.commit()
    return len(DEFAULTS)


def list_items(conn, workspace_id):
    seed_defaults(conn, workspace_id)
    rows = conn.execute("SELECT id,name,unit,price FROM service_items WHERE workspace_id=? "
                        "ORDER BY id", (int(workspace_id),)).fetchall()
    return [{"id": int(r[0]), "name": r[1], "unit": r[2], "price": float(r[3])} for r in rows]


def add_item(conn, workspace_id, name, unit, price):
    name = _clean_name(name)
    if not name:
        return None, "اكتب اسم البند."
    try:
        price = float(price or 0)
    except (TypeError, ValueError):
        return None, "السعر لازم يكون رقم."
    if price < 0:
        return None, "السعر ما ينفعش يكون سالب."
    if price > 10000000:
        return None, "السعر كبير أوي، راجع الرقم."
    unit = _clean_name(unit) or "قطعة"
    dup = conn.execute("SELECT id FROM service_items WHERE workspace_id=? AND name=?",
                       (int(workspace_id), name)).fetchone()
    if dup:
        return None, "البند ده موجود بالفعل."
    cur = conn.execute("INSERT INTO service_items(workspace_id,name,unit,price,created_at) "
                       "VALUES(?,?,?,?,?)", (int(workspace_id), name, unit, price, now()))
    conn.commit()
    return {"id": int(cur.lastrowid), "name": name, "unit": unit, "price": price}, None


def delete_item(conn, workspace_id, item_id):
    cur = conn.execute("DELETE FROM service_items WHERE id=? AND workspace_id=?",
                       (int(item_id), int(workspace_id)))
    conn.commit()
    return cur.rowcount > 0


def open_quotes(conn, workspace_id, days_old=0, limit=50):
    """عروض أسعار لسه ما اتحولتش لفاتورة — دي الفلوس اللي مستنية رد."""
    rows = conn.execute("""
        SELECT q.id, q.quote_date, q.total, c.company, c.name, c.phone,
               (SELECT i.id FROM invoices i WHERE i.quote_id=q.id AND i.tenant_id=q.tenant_id) AS invoice_id,
               COALESCE(q.accepted_at,''), COALESCE(q.accepted_by,'')
        FROM quote_headers q
        LEFT JOIN customers c ON c.id=q.customer_id
        WHERE q.tenant_id=?
        ORDER BY q.id DESC
        LIMIT 300""", (int(workspace_id),)).fetchall()
    today = datetime.now().date()
    out = []
    for r in rows:
        if r[6]:
            continue
        try:
            qd = datetime.strptime(str(r[1])[:10], "%Y-%m-%d").date()
            age = (today - qd).days
        except (ValueError, TypeError):
            age = 0
        out.append({"id": int(r[0]), "date": str(r[1])[:10], "total": float(r[2] or 0),
                    "customer": " - ".join(x for x in (r[3], r[4]) if x) or "غير مسجل",
                    "phone": r[5] or "", "age": age,
                    "accepted_at": r[7] or "", "accepted_by": r[8] or ""})
    out.sort(key=lambda x: (-x["age"], -x["total"]))
    return out[:limit]
