# -*- coding: utf-8 -*-
"""بيانات تجريبية: شركة صيانة جاهزة عشان أي حد يفتح البرنامج يلاقي شغل مش شاشة فاضية."""
import random
from datetime import datetime, timedelta

DEMO_TAG = "demo"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def day(offset=0):
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


CUSTOMERS = [
    ("فندق النخيل - سموحة", "م. هدى عبد الرحمن", "01123456701", "١٢ شارع فوزي معاذ، سموحة", "512-345-678"),
    ("مصنع الدلتا للبلاستيك", "م. كريم السيد", "01001234502", "المنطقة الصناعية، العجمي", "731-902-114"),
    ("برج الأطباء - سيدي جابر", "د. منى فتحي", "01234567803", "٢٧ شارع مصطفى كامل، سيدي جابر", ""),
    ("مول سيتي سنتر", "أ. أحمد الشاذلي", "01555667704", "طريق الحرية، سبورتنج", "998-112-330"),
    ("مدرسة النيل الدولية", "أ. سارة منير", "01199887705", "٤٥ شارع الجيش، مصطفى كامل", ""),
]

PARTS = [
    ("زيت هيدروليك ٥ لتر", 12, 320, 4),
    ("فلتر زيت مصعد", 20, 145, 6),
    ("سير ماكينة", 8, 480, 3),
    ("كونتاكتور ٣ فاز", 6, 650, 2),
    ("شاحن بطارية إنذار", 15, 210, 5),
]

EXPENSES = [
    ("قطع غيار من الوكيل", 2450, "خامات", 301),
    ("بنزين زيارات", 380, "انتقالات", 0),
    ("أجور فني مساعد", 1500, "أجور", 0),
    ("مصاريف ورشة", 620, "أخرى", 76),
]


def _insert(conn, sql, params):
    cur = conn.execute(sql, params)
    return cur.lastrowid


def seed_demo(conn, workspace_id, user_id):
    """بيملا مساحة عمل فاضية ببيانات شركة صيانة واقعية."""
    existing = conn.execute("SELECT COUNT(*) FROM customers WHERE tenant_id=?",
                            (int(workspace_id),)).fetchone()[0]
    if existing:
        return {"seeded": False, "reason": "المساحة فيها بيانات بالفعل."}

    tenant = int(workspace_id)
    uid = int(user_id)
    customer_ids = []
    for company, name, phone, address, tax_id in CUSTOMERS:
        customer_ids.append(_insert(
            conn, "INSERT INTO customers(company,name,phone,address,tenant_id,tax_id,cr_no) "
                  "VALUES(?,?,?,?,?,?,?)",
            (company, name, phone, address, tenant, tax_id, "")))

    for name, qty, cost, min_qty in PARTS:
        _insert(conn, "INSERT INTO parts(name,quantity,unit_cost,min_quantity,updated_at,tenant_id) "
                      "VALUES(?,?,?,?,?,?)", (name, qty, cost, min_qty, now(), tenant))

    for description, amount, category, vat in EXPENSES:
        _insert(conn, "INSERT INTO expenses(description,amount,category,expense_date,created_by,"
                      "tenant_id,created_at,vat_amount) VALUES(?,?,?,?,?,?,?,?)",
                (description, amount, category, day(-3), uid, tenant, now(), vat))

    works = [
        ("صيانة شهرية - مصعد ١", "صيانة دورية شهرية للمصعد", 1400),
        ("صيانة شهرية - مصعد ٢", "صيانة دورية شهرية للمصعد الثاني", 1400),
        ("إصلاح باب المصعد", "تغيير رولمان البلي وتعديل الباب", 950),
        ("صيانة مضخة الحريق", "فحص وتشحيم مضخة الحريق", 700),
        ("تركيب كاميرات", "تركيب ٤ كاميرات وشاشة", 3200),
    ]
    quote_ids = []
    for idx, (title, desc, price) in enumerate(works):
        customer_id = customer_ids[idx % len(customer_ids)]
        qid = _insert(conn, "INSERT INTO quote_headers(customer_id,quote_date,total,tenant_id) "
                            "VALUES(?,?,?,?)", (customer_id, day(-10 + idx), price, tenant))
        _insert(conn, "INSERT INTO quote_items(quote_id,description,quantity,unit_price,total,tenant_id) "
                      "VALUES(?,?,?,?,?,?)", (qid, desc, 1, price, price, tenant))
        quote_ids.append((qid, customer_id, price))

    invoice_ids = []
    for qid, customer_id, price in quote_ids[:4]:
        gross = round(price * 1.14, 2)
        inv_id = _insert(conn, "INSERT INTO invoices(quote_id,customer_id,invoice_date,due_date,total,"
                               "status,tenant_id,created_by) VALUES(?,?,?,?,?,?,?,?)",
                         (qid, customer_id, day(-6), day(9), gross, "unpaid", tenant, uid))
        invoice_ids.append((inv_id, gross))

    if invoice_ids:
        _insert(conn, "INSERT INTO invoice_payments(invoice_id,amount,payment_date,method,note,tenant_id) "
                      "VALUES(?,?,?,?,?,?)", (invoice_ids[0][0], invoice_ids[0][1], day(-2),
                                              "نقدي", "دفعة كاملة", tenant))
        _insert(conn, "INSERT INTO invoice_payments(invoice_id,amount,payment_date,method,note,tenant_id) "
                      "VALUES(?,?,?,?,?,?)", (invoice_ids[1][0], round(invoice_ids[1][1] * 0.4, 2),
                                              day(-1), "إنستاباي", "دفعة مقدمة", tenant))

    for idx, (qid, customer_id, price) in enumerate(quote_ids[:3]):
        _insert(conn, "INSERT INTO contracts(tenant_id,customer_id,site,equipment,frequency_days,"
                      "next_due,visit_value,notes,active,created_at,sla_days) "
                      "VALUES(?,?,?,?,?,?,?,?,1,?,?)",
                (tenant, customer_id, "المبنى الرئيسي", "مصعد " + str(idx + 1), 30,
                 day(3 + idx * 4), 1400, "عقد سنوي", now(), 3))

    visits = [
        ("مصعد ١", "صوت في الماكينة", "تزييت وتعديل السير", "أحمد الفني"),
        ("مضخة الحريق", "تسريب خفيف", "تغيير الجوان", "محمود الفني"),
        ("باب المصعد", "الباب بيفتح بالعافية", "تغيير رولمان", "أحمد الفني"),
    ]
    for equipment, problem, solution, tech in visits:
        rid = _insert(conn, "INSERT INTO maintenance_reports(customer_id,equipment,problem,solution,"
                            "spare_parts,technician,report_date,tenant_id,checkin_at,checkout_at,"
                            "duration_min) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (customer_ids[0], equipment, problem, solution, "", tech, day(-4),
                       tenant, now(), now(), 45))
        for pos, label in enumerate(["الوصول للموقع والسلامة", "فحص المعدة بصريًا",
                                     "اختبار التشغيل", "تزييت وتنظيف", "تجربة نهائية مع العميل"]):
            conn.execute("INSERT INTO report_checks(report_id,tenant_id,label,ok,note,position) "
                         "VALUES(?,?,?,?,?,?)",
                         (rid, tenant, label, 1 if pos != 2 else 0,
                          "" if pos != 2 else "الصوت أقل لكن لسه موجود", pos))
    # عرض مقبول من العميل — بيبان في «خطة النهاردة» بعلامة «العميل وافق»
    if len(quote_ids) > 4:
        try:
            conn.execute("UPDATE quote_headers SET accepted_at=?, accepted_by=? WHERE id=? AND tenant_id=?",
                         (now(), "أ. أحمد الشاذلي", quote_ids[4][0], tenant))
        except Exception:
            pass

    # عميل قال إنه حوّل المبلغ ولسه مستني تأكيد — بيبان في «عملاء قالوا إنهم دفعتوا»
    try:
        unpaid = conn.execute("""SELECT i.id, i.total - COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                                     WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0) AS left
                                 FROM invoices i WHERE i.tenant_id=? ORDER BY i.id LIMIT 5""",
                              (tenant,)).fetchall()
        for inv_id, left in unpaid:
            if left and float(left) > 0:
                conn.execute("""INSERT INTO payment_claims(tenant_id,invoice_id,claimed_by,amount,note,
                                                           status,created_at)
                                VALUES(?,?,?,?,?,'pending',?)""",
                             (tenant, inv_id, "أ. أحمد الشاذلي", float(left),
                              "انستاباي ٧٧٢٤", now()))
                break
    except Exception:
        pass

    conn.commit()
    return {"seeded": True, "customers": len(customer_ids), "invoices": len(invoice_ids),
            "contracts": min(3, len(quote_ids)), "parts": len(PARTS)}
