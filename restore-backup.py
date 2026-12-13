#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""استرجاع نسخة احتياطية من غير ما تفتح البرنامج — للتنصيبة النضيفة بالذات.

    python3 restore-backup.py backups/maintpro-backup-20261213-1800.zip
    python3 restore-backup.py backup.zip --data-dir ~/data
    python3 restore-backup.py maintpro-2026-12-13-09-30.db     # نسخة قديمة: قاعدة بس

بيقبل تلات أنواع:
  * نسخة شركة واحدة (.131): بترجع الشركة دي بس جوّه مساحة عملها. لو المساحة مش موجودة
    على الجهاز ده بتتعمل مساحة جديدة، وبيانات أي شركة تانية على الجهاز مش بتتلمس.
  * نسخة كاملة (.130): القاعدة كلها + الصور + التوقيعات (كل الشركات).
  * نسخة قاعدة قديمة (.db من .129 أو أقدم): قاعدة بس، من غير صور ولا توقيعات.
لو الملف ناقص أو تالف بيرفض من غير ما يلمس البيانات الموجودة، ولو فيه قاعدة موجودة
بيعمل نسخة أمان منها الأول.
"""
import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(
        description="استرجاع نسخة MaintPro الاحتياطية (قاعدة + صور + توقيعات).")
    parser.add_argument("backup", help="مسار ملف النسخة (.zip كاملة أو .db قديمة)")
    parser.add_argument("--data-dir", default="",
                        help="مجلد البيانات (لو مش افتراضي). البرنامج لازم يكون مقفول.")
    parser.add_argument("--yes", action="store_true", help="من غير سؤال تأكيد")
    args = parser.parse_args()

    if args.data_dir:
        data_dir = Path(args.data_dir).expanduser().resolve()
        os.environ["MAINTPRO_DATA_DIR"] = str(data_dir)
        # لو MAINTPRO_DB متظبط في البيئة بنحترمه، وإلا القاعدة الافتراضية جوه مجلد البيانات
        if not (os.environ.get("MAINTPRO_DB") or "").strip():
            os.environ["MAINTPRO_DB"] = str(data_dir / "maintpro.db")
    sys.path.insert(0, str(HERE))
    import MaintPro_Arabic as bot
    import pro as pro_features
    import pro13 as tenant_features

    # على تنصيبة نضيفة مفيش قاعدة ولا جداول: بنعمل السكيما الأول عشان نسخة الشركة
    # تلاقي مساحة عمل ترجع جوّاها.
    bot.init_db()

    source = Path(args.backup).expanduser()
    if not source.is_absolute():
        candidate = Path.cwd() / source
        source = candidate if candidate.is_file() else (HERE / source)
    if not source.is_file():
        print("مش لاقي الملف: %s" % args.backup)
        return 2

    manifest = {}
    is_tenant = False
    print("النسخة: %s (%d كيلوبايت)" % (source.name, source.stat().st_size // 1024))
    print("قاعدة البيانات: %s" % bot.DB_NAME)
    print("مجلد البيانات: %s" % bot.DATA_DIR)
    if source.suffix.lower() == ".zip":
        import json
        import zipfile
        try:
            with zipfile.ZipFile(str(source)) as archive:
                manifest = json.loads(archive.read(pro_features.BACKUP_MANIFEST).decode("utf-8"))
            is_tenant = str(manifest.get("scope") or "") == "tenant"
            counts = manifest.get("counts") or {}
            if is_tenant:
                tenant = manifest.get("tenant") or {}
                print("جوّاها: شركة واحدة — «%s» · %s صف · %s صورة · %s توقيع (اتعملت %s · إصدار %s)"
                      % (tenant.get("name") or "-", counts.get("total_rows", 0),
                         counts.get("visit_photos", 0), counts.get("signatures", 0),
                         manifest.get("created_at") or "-", manifest.get("build") or "-"))
                print("الاسترجاع بيكتب جوّه مساحة العمل دي بس؛ باقي الشركات مش هتتلمس.")
            else:
                print("جوّاها: القاعدة كلها + %s صورة + %s توقيع (اتعملت %s · إصدار %s)"
                      % (counts.get(pro_features.BACKUP_PHOTOS, 0),
                         counts.get(pro_features.BACKUP_SIGNATURES, 0),
                         manifest.get("created_at") or "-", manifest.get("build") or "-"))
        except Exception:
            print("مش قادر أقرا بيان النسخة — لو الملف تالف الاسترجاع هيرفضه.")
    if Path(bot.DB_NAME).is_file() and not args.yes:
        if is_tenant:
            question = ("فيه قاعدة بيانات موجودة. نسخة الشركة دي هتترجع جوّاه، وباقي الشركات "
                        "مش هتتلمس. تكمّل؟ اكتب yes: ")
        else:
            question = "فيه قاعدة بيانات موجودة وهتتبدل. تكمّل؟ اكتب yes: "
        answer = input(question).strip().lower()
        if answer not in ("yes", "y", "نعم", "ايوه", "أيوه"):
            print("اتلغى. مفيش حاجة اتغيرت.")
            return 1

    if is_tenant:
        safety, err, info = tenant_features.restore_tenant(
            bot.DB_NAME, source, workspace_id=None,
            photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
    else:
        safety, err, info = pro_features.restore_from_path(
            bot.DB_NAME, source,
            photo_dir=pro_features.PHOTO_DIR, signature_dir=bot.SIGNATURE_DIR)
    if err:
        print("الاسترجاع اترفض: %s" % err)
        print("البيانات اللي على الجهاز زي ما هي.")
        return 1
    print("الاسترجاع تم.")
    if safety:
        print("نسخة أمان من الحالة اللي قبل الاسترجاع: %s" % safety)
    if info:
        if info.get("kind") == "tenant":
            print("رجع: شركة «%s» — %s صف و%s صورة و%s توقيع و%s حساب دخول."
                  % (info.get("tenant") or "-", info.get("rows", 0), info.get("photos", 0),
                     info.get("signatures", 0), info.get("members", 0)))
            if info.get("created_workspace"):
                print("اتعملت مساحة عمل جديدة للشركة دي على الجهاز ده.")
        else:
            print("رجع: %s صورة و%s توقيع." % (info.get("photos", 0), info.get("signatures", 0)))
        if info.get("members_skipped"):
            print("%s حساب مبيرجعش لأن رقم موبايله مستخدم في شركة تانية على الجهاز ده."
                  % info["members_skipped"])
        if info.get("signatures_repaired"):
            print("اتظبط مسار %s توقيع على مجلد الجهاز الحالي." % info["signatures_repaired"])
        if info.get("warning"):
            print(info["warning"])
    print("شغّل البرنامج تاني.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
