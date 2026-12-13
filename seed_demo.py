# -*- coding: utf-8 -*-
"""seed_demo.py — بيانات تجريبية لـ MaintPro (شركة وهمية بالكامل).

    python seed_demo.py                 # ينشئ شركة تجريبية جاهزة للعرض
    python seed_demo.py --delete        # يشيل كل الشركات التجريبية ويرجّع القاعدة زي ما كانت
    python seed_demo.py --phone 01000000009 --password mypass

مفيش أي بيانات حقيقية هنا: كل الأسماء والأرقام والملفات وهمية ومولّدة للنشر.
البيانات بتتحفظ في نفس قاعدة البرنامج (MAINTPRO_DB أو maintpro.db جنب الملفات).
"""
import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import api_server as app  # noqa: E402  (بيحمّل البرنامج الأساسي + وحدات الميزات)

bot = app.bot

DEMO_COMPANY = "شركة النور لصيانة المصاعد (بيانات تجريبية)"
DEMO_OWNER = "زائر تجربة"
DEMO_PHONE = "01000000001"
DEMO_PASSWORD = "demo1234"
DEMO_MARK = "demo_seed"

VAT_RATE = 14.0

CUSTOMERS = [
    ("فندق النور - سموحة (تجريبي)", "م. سارة عبد الله", "01000000011",
     "١٢ شارع تجريبي، سموحة، الإسكندرية", "100-200-300", "CR-000111"),
    ("مصنع الدلتا للبلاستيك (تجريبي)", "م. كريم فؤاد", "01000000012",
     "المنطقة الصناعية، العجمي، الإسكندرية", "100-200-301", ""),
    ("برج الياسمين - سيدي جابر (تجريبي)", "د. منى حسن", "01000000013",
     "٧ شارع تجريبي، سيدي جابر، الإسكندرية", "", ""),
]

QUOTE_ITEMS = [
    ("صيانة دورية شهرية للمصعد", 1, 1400),
    ("تغيير فلتر زيت المصعد", 2, 145),
    ("فحص وتظبيط لوحة التحكم", 1, 300),
]

VISIT_CHECKS = [
    ("check.arrival", 1, ""),
    ("check.visual", 1, ""),
    ("check.run", 0, "الصوت أقل، بس لسه موجود"),
    ("check.lube", 1, ""),
    ("check.final", 1, ""),
]


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def day(offset=0):
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


def prepare_db():
    """نفس خطوات تشغيل الخادم: الجداول الأساسية وبعدها جداول الميزات."""
    bot.init_db()
    with bot.db() as conn:
        for module in (app.pro_features, app.pro2_features, app.pro3_features,
                       app.pro4_features, app.pro5_features, app.pro6_features,
                       app.pro7_features, app.pro8_features, app.pro9_features,
                       app.pro10_features, app.pro11_features, app.pro12_features):
            ensure = getattr(module, "ensure_schema", None)
            if ensure:
                ensure(conn)


def create_demo(phone, password, owner_name):
    phone = bot.normalize_phone(phone)
    if len(phone) < 8:
        return None, "رقم الموبايل لازم يكون 8 أرقام على الأقل."
    if len(password or "") < 6:
        return None, "كلمة السر لازم 6 حروف أو أرقام على الأقل."

    with bot.db() as conn:
        exists = conn.execute("SELECT id FROM workspaces WHERE name=?",
                              (DEMO_COMPANY,)).fetchone()
        if exists:
            return None, "الشركة التجريبية موجودة بالفعل (رقم %d). شيلها الأول: python seed_demo.py --delete" % exists[0]
        taken = conn.execute("SELECT 1 FROM workspace_members WHERE phone=? AND phone<>''",
                             (phone,)).fetchone()
        if taken:
            return None, "الرقم %s متسجل لحساب تاني. استخدم --phone برقم مختلف." % phone

    user_id = int(bot._next_app_user_id())
    tenant = None
    try:
        with bot.db() as conn:
            cur = conn.execute(
                """INSERT INTO workspaces(name,created_at,plan,tax_id,address,company_phone,
                                          vat_rate,inv_prefix,inv_seq,quote_prefix,quote_seq)
                   VALUES(?,?,'demo',?,?,?,?,?,0,?,0)""",
                (DEMO_COMPANY, now(), "000-000-000", "١٢ شارع تجريبي، سموحة، الإسكندرية",
                 "01000000000", VAT_RATE, "INV", "QT"))
            tenant = int(cur.lastrowid)

            conn.execute("""INSERT INTO workspace_members(workspace_id,telegram_user_id,role,
                                                          joined_at,name,phone,password_hash)
                            VALUES(?,?,'owner',?,?,?,?)""",
                         (tenant, user_id, now(), owner_name, phone,
                          bot.hash_password(password)))

            conn.execute("""INSERT INTO subscriptions(workspace_id,plan_code,starts_at,expires_at,
                                                      status,source,note,created_at)
                            VALUES(?,?,?,?, 'active','demo','بيانات تجريبية',?)""",
                         (tenant, "workshop", day(0), day(30), now()))
            conn.execute("INSERT OR REPLACE INTO settings(tenant_id,key,value,created_at) VALUES(?,?,?,?)",
                         (tenant, DEMO_MARK, "1", now()))
            conn.execute("INSERT OR REPLACE INTO settings(tenant_id,key,value,created_at) VALUES(?,?,?,?)",
                         (tenant, "demo_created_at", now(), now()))

            # ---------- ٣ عملاء ----------
            customer_ids = []
            for company, name, cust_phone, address, tax_id, cr_no in CUSTOMERS:
                cur = conn.execute(
                    """INSERT INTO customers(company,name,phone,address,tenant_id,tax_id,cr_no)
                       VALUES(?,?,?,?,?,?,?)""",
                    (company, name, cust_phone, address, tenant, tax_id, cr_no))
                customer_ids.append(int(cur.lastrowid))

            # ---------- عرض سعر ----------
            subtotal = round(sum(qty * price for _, qty, price in QUOTE_ITEMS), 2)
            cur = conn.execute("""INSERT INTO quote_headers(customer_id,quote_date,total,tenant_id)
                                  VALUES(?,?,?,?)""",
                               (customer_ids[0], day(-7), subtotal, tenant))
            quote_id = int(cur.lastrowid)
            for description, qty, price in QUOTE_ITEMS:
                conn.execute("""INSERT INTO quote_items(quote_id,description,quantity,unit_price,
                                                        total,cost,tenant_id)
                                VALUES(?,?,?,?,?,0,?)""",
                             (quote_id, description, qty, price, round(qty * price, 2), tenant))
            conn.execute("UPDATE workspaces SET quote_seq=1 WHERE id=?", (tenant,))

            # ---------- فاتورة ضريبية + دفعة ----------
            gross = round(subtotal * (1 + VAT_RATE / 100), 2)
            cur = conn.execute("""INSERT INTO invoices(quote_id,customer_id,invoice_date,due_date,
                                                       total,status,tenant_id,created_by)
                                  VALUES(?,?,?,?,?,'unpaid',?,?)""",
                               (quote_id, customer_ids[0], day(-6), day(9), gross, tenant, user_id))
            invoice_id = int(cur.lastrowid)
            conn.execute("UPDATE workspaces SET inv_seq=1 WHERE id=?", (tenant,))

            box_id = int(app.pro4_features.default_box(conn, tenant))
            paid = round(gross * 0.4, 2)
            cur = conn.execute("""INSERT INTO invoice_payments(invoice_id,amount,payment_date,method,
                                                               note,tenant_id,box_id)
                                  VALUES(?,?,?,?,?,?,?)""",
                               (invoice_id, paid, day(-2), "تحويل بنكي", "دفعة مقدمة (تجريبية)",
                                tenant, box_id))
            app.pro4_features.move(conn, tenant, box_id, "in", paid, "payment",
                                   int(cur.lastrowid), "تحويل بنكي")

            # ---------- زيارة ببنود فحص ----------
            cur = conn.execute(
                """INSERT INTO maintenance_reports(customer_id,equipment,problem,solution,spare_parts,
                                                   technician,report_date,tenant_id,checkin_at,
                                                   checkout_at,duration_min)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (customer_ids[0], "مصعد ١ - فندق النور (تجريبي)", "صوت غير طبيعي في الماكينة",
                 "تزييت وتعديل السير", "فلتر زيت × ١", "فني تجريبي", day(-2), tenant,
                 now(), now(), 45))
            report_id = int(cur.lastrowid)
            for position, (label, ok, note) in enumerate(VISIT_CHECKS):
                conn.execute("""INSERT INTO report_checks(report_id,tenant_id,label,ok,note,position)
                                VALUES(?,?,?,?,?,?)""",
                             (report_id, tenant, label, ok, note, position))

            # ---------- عقد دوري ----------
            conn.execute("""INSERT INTO contracts(tenant_id,customer_id,site,equipment,frequency_days,
                                                  next_due,visit_value,notes,active,created_at,sla_days)
                            VALUES(?,?,?,?,?,?,?,?,1,?,?)""",
                         (tenant, customer_ids[1], "المبنى الرئيسي", "مضخة الحريق", 30, day(12),
                          900, "عقد سنوي (تجريبي)", now(), 3))

            # ---------- قطعة غيار + مصروف ----------
            conn.execute("""INSERT INTO parts(name,quantity,unit_cost,min_quantity,updated_at,tenant_id)
                            VALUES(?,?,?,?,?,?)""",
                         ("فلتر زيت مصعد", 6, 145, 2, now(), tenant))
            conn.execute("""INSERT INTO expenses(description,amount,category,expense_date,created_by,
                                                  tenant_id,created_at,vat_amount)
                            VALUES(?,?,?,?,?,?,?,?)""",
                         ("قطع غيار من المورد (تجريبي)", 800, "قطع غيار", day(-3), user_id,
                          tenant, now(), round(800 * VAT_RATE / 100, 2)))

            conn.execute("""INSERT INTO audit_log(actor_id,action,entity,entity_id,created_at,tenant_id)
                            VALUES(?,?,?,?,?,?)""",
                         (user_id, "seed_demo", "workspace", tenant, now(), tenant))
            conn.commit()
    except Exception:
        if tenant:
            with bot.db() as conn:
                _wipe_tenant(conn, [tenant])
        raise

    return {
        "workspace_id": tenant, "phone": phone, "password": password,
        "customers": len(CUSTOMERS), "quote_id": quote_id, "invoice_id": invoice_id,
        "invoice_total": gross, "paid": paid, "report_id": report_id,
    }, ""


def _demo_tenant_ids(conn):
    rows = conn.execute("SELECT id FROM workspaces WHERE plan='demo'").fetchall()
    return [int(r[0]) for r in rows]


def _wipe_tenant(conn, tenant_ids):
    """بيمسح كل صفوف الشركات التجريبية من كل جدول فيه tenant_id أو workspace_id."""
    if not tenant_ids:
        return 0
    marks = ",".join("?" for _ in tenant_ids)
    # بنطفي فحص المفاتيح الأجنبية وقت المسح: بنمسح الأب والابن في نفس العملية،
    # والترتيب الأبجدي للجداول مش ترتيب التبعية.
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
    except Exception:
        pass
    skip = {"workspaces", "plans", "platform_admins", "platform_settings", "login_throttle"}
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    deleted = 0
    for table in tables:
        if table in skip:
            continue
        columns = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        for column in ("tenant_id", "workspace_id"):
            if column in columns:
                cur = conn.execute("DELETE FROM %s WHERE %s IN (%s)" % (table, column, marks),
                                   tenant_ids)
                deleted += cur.rowcount or 0
    conn.execute("DELETE FROM workspaces WHERE id IN (%s)" % marks, tenant_ids)
    conn.commit()
    try:
        conn.execute("PRAGMA foreign_keys=ON")
    except Exception:
        pass
    return deleted


def delete_demo():
    prepare_db()
    with bot.db() as conn:
        ids = _demo_tenant_ids(conn)
        if not ids:
            return {"deleted": 0, "workspaces": []}, ""
        deleted = _wipe_tenant(conn, ids)
    return {"deleted": deleted, "workspaces": ids}, ""


def main():
    parser = argparse.ArgumentParser(description="MaintPro demo data (create / delete).")
    parser.add_argument("--delete", action="store_true",
                        help="امسح كل الشركات التجريبية (plan=demo) وسيب البيانات الحقيقية زي ما هي.")
    parser.add_argument("--phone", default=DEMO_PHONE, help="رقم دخول الشركة التجريبية.")
    parser.add_argument("--password", default=DEMO_PASSWORD, help="كلمة سر الشركة التجريبية.")
    parser.add_argument("--name", default=DEMO_OWNER, help="اسم صاحب الحساب التجريبي.")
    parser.add_argument("--force", action="store_true",
                        help="اسمح بالتشغيل حتى لو القاعدة فيها شركة حقيقية (مش مستحسن).")
    args = parser.parse_args()

    print("قاعدة البيانات: %s" % bot.DB_NAME)

    if args.delete:
        result, error = delete_demo()
        if error:
            print("خطأ:", error)
            return 1
        if not result["deleted"]:
            print("مفيش شركات تجريبية في القاعدة. مفيش حاجة اتشالت.")
            return 0
        print("اتشالوا %d صف من الشركات التجريبية %s." % (result["deleted"], result["workspaces"]))
        print("البيانات الحقيقية زي ما هي — المسح بيتمسك بـ plan='demo' بس.")
        return 0

    prepare_db()
    with bot.db() as conn:
        real = conn.execute("""SELECT COUNT(*) FROM workspaces w WHERE w.plan<>'demo'
                               AND (EXISTS(SELECT 1 FROM workspace_members m WHERE m.workspace_id=w.id)
                                    OR EXISTS(SELECT 1 FROM customers c WHERE c.tenant_id=w.id)
                                    OR EXISTS(SELECT 1 FROM invoices i WHERE i.tenant_id=w.id))""").fetchone()[0]
    if real and not args.force:
        print("القاعدة دي فيها %d شركة حقيقية." % real)
        print("الديمو بيعمل حساب بكلمة سر معروفة (01000000001)، فمينفعش يتشغّل على قاعدة عملاء.")
        print("لو انت متأكد إن ده مش سيرفر حقيقي: python seed_demo.py --force")
        return 2

    result, error = create_demo(args.phone, args.password, args.name)
    if error:
        print("مش عملت الشركة التجريبية:", error)
        return 1

    print("")
    print("الشركة التجريبية جاهزة (رقم %d):" % result["workspace_id"])
    print("  عملاء: %d | عرض سعر: #%d | فاتورة: #%d بإجمالي %.2f ج.م ومدفوع %.2f"
          % (result["customers"], result["quote_id"], result["invoice_id"],
             result["invoice_total"], result["paid"]))
    print("  زيارة ببنود فحص: #%d | عقد دوري | قطعة غيار | مصروف" % result["report_id"])
    print("")
    print("الدخول: %s / %s" % (result["phone"], result["password"]))
    print("امسحها في أي وقت: python seed_demo.py --delete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
