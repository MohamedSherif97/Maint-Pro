# -*- coding: utf-8 -*-
"""قبول عرض السعر من العميل: العميل بيفتح اللينك ويضغط «أوافق»."""
from datetime import datetime


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(quote_headers)").fetchall()]
    if "accepted_at" not in cols:
        conn.execute("ALTER TABLE quote_headers ADD COLUMN accepted_at TEXT")
    if "accepted_by" not in cols:
        conn.execute("ALTER TABLE quote_headers ADD COLUMN accepted_by TEXT")
    conn.commit()


def accept(conn, workspace_id, quote_id, name):
    row = conn.execute("SELECT id, total, accepted_at FROM quote_headers WHERE id=? AND tenant_id=?",
                       (int(quote_id), int(workspace_id))).fetchone()
    if not row:
        return None, "عرض السعر مش موجود."
    if row[2]:
        return {"already": True, "at": row[2]}, None
    who = " ".join((name or "").split())[:80]
    conn.execute("UPDATE quote_headers SET accepted_at=?, accepted_by=? WHERE id=? AND tenant_id=?",
                 (now(), who, int(quote_id), int(workspace_id)))
    conn.commit()
    return {"already": False, "at": now(), "by": who, "total": float(row[1] or 0)}, None


def state(conn, workspace_id, quote_id):
    row = conn.execute("SELECT accepted_at, accepted_by FROM quote_headers WHERE id=? AND tenant_id=?",
                       (int(quote_id), int(workspace_id))).fetchone()
    if not row:
        return None
    return {"at": row[0] or "", "by": row[1] or ""}
