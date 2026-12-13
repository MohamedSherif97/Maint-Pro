# -*- coding: utf-8 -*-
"""استرجاع كلمة السر من على جهاز السيرفر نفسه (لما تبقى مقفول بره).

شغّله من فولدر البرنامج:  python reset-password.py
"""
import getpass
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import MaintPro_Arabic as bot  # noqa: E402


def main():
    bot.init_db()
    with bot.db() as conn:
        rows = conn.execute("SELECT m.telegram_user_id, m.workspace_id, COALESCE(m.name,''), "
                            "COALESCE(m.phone,''), COALESCE(m.role,''), COALESCE(w.name,'') "
                            "FROM workspace_members m LEFT JOIN workspaces w ON w.id=m.workspace_id "
                            "WHERE COALESCE(m.phone,'')<>'' ORDER BY m.workspace_id, m.role").fetchall()
    if not rows:
        print("مفيش حسابات على السيرفر ده لسه.")
        return 1
    print("\nالحسابات الموجودة:\n")
    for uid, wid, name, phone, role, ws in rows:
        print("  %-13s %-22s %-28s %s" % (phone, name or "-", ws or "-", role or "-"))
    phone = input("\nاكتب رقم الموبايل اللي عايز تغيّر كلمته: ").strip()
    digits = "".join(ch for ch in phone if ch.isdigit())
    target = [r for r in rows if r[3] == digits]
    if not target:
        print("الرقم ده مش موجود.")
        return 1
    new = getpass.getpass("كلمة السر الجديدة: ")
    again = getpass.getpass("اكتبها تاني: ")
    if new != again:
        print("الكلمتين مش زي بعض.")
        return 1
    if len(new) < 6:
        print("كلمة السر لازم 6 حروف أو أرقام على الأقل.")
        return 1
    with bot.db() as conn:
        conn.execute("UPDATE workspace_members SET password_hash=? WHERE phone=?",
                     (bot.hash_password(new), digits))
        conn.execute("DELETE FROM app_sessions WHERE telegram_user_id=?", (target[0][0],))
        conn.commit()
    print("\nتم. كلمة السر اتغيرت، وكل الجلسات القديمة اتقفلت. ادخل من التطبيق بالكلمة الجديدة.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
