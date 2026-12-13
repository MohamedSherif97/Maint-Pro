# -*- coding: utf-8 -*-
"""استرجاع كلمة السر: أكواد احتياطية + إرسال كود على واتساب (اختياري)."""
import hashlib
import os
import secrets
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS recovery_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL, code_hash TEXT NOT NULL,
        created_at TEXT NOT NULL, used_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recovery_user ON recovery_codes(user_id)")
    conn.commit()


def _hash(code):
    return hashlib.sha256(("maintpro-recovery:" + str(code).strip().upper()).encode("utf-8")).hexdigest()


def _pretty():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
    return raw[:4] + "-" + raw[4:]


def generate_codes(conn, workspace_id, user_id, count=6):
    conn.execute("DELETE FROM recovery_codes WHERE user_id=? AND workspace_id=? AND used_at IS NULL",
                 (int(user_id), int(workspace_id)))
    codes = []
    for _ in range(max(1, min(10, int(count or 6)))):
        code = _pretty()
        conn.execute("INSERT INTO recovery_codes(workspace_id,user_id,code_hash,created_at) "
                     "VALUES(?,?,?,?)", (int(workspace_id), int(user_id), _hash(code), now()))
        codes.append(code)
    conn.commit()
    return codes


def remaining(conn, workspace_id, user_id):
    return conn.execute("SELECT COUNT(*) FROM recovery_codes WHERE user_id=? AND workspace_id=? "
                        "AND used_at IS NULL", (int(user_id), int(workspace_id))).fetchone()[0]


def redeem(conn, user_id, workspace_id, code, new_password):
    from pro import change_password
    code = (code or "").strip().upper()
    if len(code) < 6:
        return None, "الكود قصير."
    row = conn.execute("SELECT id FROM recovery_codes WHERE user_id=? AND workspace_id=? "
                       "AND used_at IS NULL AND code_hash=?",
                       (int(user_id), int(workspace_id), _hash(code))).fetchone()
    if not row:
        return None, "الكود غلط أو مستخدم قبل كده."
    err = change_password(conn, int(user_id), "", new_password, check_old=False)
    if err:
        return None, err
    conn.execute("UPDATE recovery_codes SET used_at=? WHERE id=?", (now(), row[0]))
    conn.commit()
    return int(user_id), None


# ---------- إرسال كود على واتساب (CallMeBot، اختياري) ----------
def wa_configured():
    return bool(os.getenv("MAINTPRO_WA_PHONE", "").strip() and os.getenv("MAINTPRO_WA_KEY", "").strip())


def send_whatsapp(text):
    """بيبعت رسالة واتساب لرقم صاحب البرنامج. بيرجع (ok, detail)."""
    if not wa_configured():
        return False, "واتساب مش متظبط."
    phone = os.getenv("MAINTPRO_WA_PHONE", "").strip()
    key = os.getenv("MAINTPRO_WA_KEY", "").strip()
    url = ("https://api.callmebot.com/whatsapp.php?phone=%s&text=%s&apikey=%s"
           % (urllib.parse.quote(phone), urllib.parse.quote(text), urllib.parse.quote(key)))
    try:
        with urllib.request.urlopen(url, timeout=12) as resp:
            body = resp.read(400).decode("utf-8", "replace")
        return True, body
    except Exception as exc:
        return False, str(exc)
