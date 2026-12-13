# -*- coding: utf-8 -*-
"""الشغل الميداني: موقع الزيارة، وقت الوصول والمغادرة، قطع الغيار، أوفلاين، إشعار العميل."""
import secrets
from datetime import datetime


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(maintenance_reports)").fetchall()]
    for name, ddl in (("lat", "REAL"), ("lon", "REAL"), ("checkin_at", "TEXT"),
                      ("checkout_at", "TEXT"), ("duration_min", "INTEGER"),
                      ("offline_id", "TEXT"), ("notified_at", "TEXT")):
        if name not in cols:
            conn.execute("ALTER TABLE maintenance_reports ADD COLUMN %s %s" % (name, ddl))
    conn.execute("""CREATE TABLE IF NOT EXISTS part_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
        part_id INTEGER NOT NULL, qty REAL NOT NULL, tenant_id INTEGER NOT NULL,
        created_at TEXT NOT NULL)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_offline "
                 "ON maintenance_reports(tenant_id, offline_id)")
    conn.commit()


def find_by_offline(conn, workspace_id, offline_id):
    if not offline_id:
        return None
    row = conn.execute("""SELECT id FROM maintenance_reports
                          WHERE tenant_id=? AND offline_id=?""",
                       (workspace_id, str(offline_id))).fetchone()
    return row[0] if row else None


def set_meta(conn, workspace_id, report_id, lat=None, lon=None, checkin_at=None):
    row = conn.execute("SELECT id, checkin_at FROM maintenance_reports WHERE id=? AND tenant_id=?",
                       (int(report_id), workspace_id)).fetchone()
    if not row:
        return None, "التقرير مش موجود."
    try:
        if lat not in (None, ""):
            lat = float(lat)
            if not (-90.0 <= lat <= 90.0):
                return None, "إحداثيات الموقع غلط (خط العرض لازم بين -90 و 90)."
        if lon not in (None, ""):
            lon = float(lon)
            if not (-180.0 <= lon <= 180.0):
                return None, "إحداثيات الموقع غلط (خط الطول لازم بين -180 و 180)."
    except (TypeError, ValueError):
        return None, "إحداثيات الموقع غلط."
    checkin = checkin_at or row[1] or now()
    conn.execute("""UPDATE maintenance_reports SET lat=COALESCE(?,lat), lon=COALESCE(?,lon),
                    checkin_at=? WHERE id=? AND tenant_id=?""",
                 (lat, lon, checkin, int(report_id), workspace_id))
    conn.commit()
    return get_meta(conn, workspace_id, report_id), None


def get_meta(conn, workspace_id, report_id):
    row = conn.execute("""SELECT id, lat, lon, checkin_at, checkout_at, duration_min,
                                 COALESCE(offline_id,''), COALESCE(notified_at,'')
                          FROM maintenance_reports WHERE id=? AND tenant_id=?""",
                       (int(report_id), workspace_id)).fetchone()
    if not row:
        return None
    return {"id": row[0], "lat": row[1], "lon": row[2], "checkin_at": row[3],
            "checkout_at": row[4], "duration_min": row[5], "offline_id": row[6],
            "notified_at": row[7]}


def _minutes_between(start, end):
    try:
        a = datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
        b = datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
        return max(0, int((b - a).total_seconds() // 60))
    except Exception:
        return None


def checkout(conn, workspace_id, report_id, parts=None):
    """يقفل الزيارة: يخصم قطع الغيار من المخزون ويحسب المدة."""
    meta = get_meta(conn, workspace_id, report_id)
    if not meta:
        return None, "التقرير مش موجود."
    if meta["checkout_at"]:
        return None, "الزيارة مقفولة بالفعل."
    used = []
    for item in (parts or []):
        try:
            part_id = int(item.get("part_id"))
            qty = float(item.get("qty") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if qty <= 0:
            continue
        row = conn.execute("SELECT name, quantity FROM parts WHERE id=? AND tenant_id=?",
                           (part_id, workspace_id)).fetchone()
        if not row:
            return None, "قطعة رقم %s مش موجودة في المخزون." % part_id
        if float(row[1] or 0) < qty:
            return None, "الكمية المتاحة من «%s» %s بس." % (row[0], row[1])
        conn.execute("UPDATE parts SET quantity=quantity-?, updated_at=? WHERE id=? AND tenant_id=?",
                     (qty, now(), part_id, workspace_id))
        conn.execute("""INSERT INTO part_usage(report_id,part_id,qty,tenant_id,created_at)
                        VALUES(?,?,?,?,?)""", (int(report_id), part_id, qty, workspace_id, now()))
        used.append({"part_id": part_id, "name": row[0], "qty": qty})
    checkin = meta["checkin_at"] or now()
    checkout_at = now()
    duration = _minutes_between(checkin, checkout_at)
    conn.execute("""UPDATE maintenance_reports SET checkout_at=?, duration_min=?,
                    checkin_at=COALESCE(checkin_at,?) WHERE id=? AND tenant_id=?""",
                 (checkout_at, duration, checkin, int(report_id), workspace_id))
    conn.commit()
    return {"checkout_at": checkout_at, "duration_min": duration, "parts": used}, None


def mark_notified(conn, workspace_id, report_id):
    conn.execute("UPDATE maintenance_reports SET notified_at=? WHERE id=? AND tenant_id=?",
                 (now(), int(report_id), workspace_id))
    conn.commit()


def customer_message(conn, workspace_id, report_id, link=None):
    row = conn.execute("""SELECT r.id, r.equipment, r.problem, r.solution, r.report_date,
                                 COALESCE(r.technician,''), c.company, c.name, c.phone
                          FROM maintenance_reports r JOIN customers c ON c.id=r.customer_id
                          WHERE r.id=? AND r.tenant_id=?""",
                       (int(report_id), workspace_id)).fetchone()
    if not row:
        return None
    prof = conn.execute("SELECT name FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
    company = (prof[0] if prof else "") or "MaintPro"
    lines = ["زيارة صيانة من %s" % company,
             "التاريخ: %s" % row[4],
             "المعدة: %s" % row[1],
             "الأعمال: %s" % row[3]]
    if row[5]:
        lines.append("الفني: %s" % row[5])
    if link:
        lines.append("تقرير الزيارة: %s" % link)
    text = "\n".join(lines)
    phone = "".join(ch for ch in (row[8] or "") if ch.isdigit())
    if phone.startswith("00"):
        phone = phone[2:]
    elif phone.startswith("0"):
        phone = "20" + phone[1:]
    return {"customer": row[6] or row[7] or "", "text": text, "phone": phone,
            "wa_url": ("https://wa.me/%s?text=%s" % (phone, _quote(text))) if phone else ""}


def _quote(text):
    import urllib.parse
    return urllib.parse.quote(text)
