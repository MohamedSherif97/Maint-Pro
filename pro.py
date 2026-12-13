# -*- coding: utf-8 -*-
"""طبقة الميزات الاحترافية لـ MaintPro: ضريبة وترقيم و QR، نسخ واسترجاع،
سجل نشاط، حماية الدخول، تغيير كلمة السر، استيراد CSV، روابط مشاركة، صور الزيارات."""
import base64
import csv
import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import struct
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _data_dir():
    env = (os.getenv("MAINTPRO_DATA_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return HERE / "data"


DATA_DIR = _data_dir()


def _photo_dir():
    """صور الزيارات: data/visit_photos، وتنصيبة قديمة بمجلد فيه صور بتفضل زي ما هي."""
    legacy = HERE / "visit_photos"
    try:
        if legacy.is_dir() and any(legacy.iterdir()):
            return legacy
    except OSError:
        pass
    return DATA_DIR / "visit_photos"


PHOTO_DIR = _photo_dir()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn):
    """ينشئ الجداول والأعمدة الجديدة مرة واحدة، وأمن للنداء المتكرر."""
    cols = [row[1] for row in conn.execute("PRAGMA table_info(workspaces)").fetchall()]
    wanted = [
        ("tax_id", "TEXT"), ("address", "TEXT"), ("company_phone", "TEXT"),
        ("vat_rate", "REAL NOT NULL DEFAULT 14"), ("inv_prefix", "TEXT DEFAULT 'INV'"),
        ("inv_seq", "INTEGER NOT NULL DEFAULT 0"), ("quote_prefix", "TEXT DEFAULT 'QT'"),
        ("quote_seq", "INTEGER NOT NULL DEFAULT 0"),
    ]
    for name, ddl in wanted:
        if name not in cols:
            conn.execute("ALTER TABLE workspaces ADD COLUMN %s %s" % (name, ddl))
    conn.execute("""CREATE TABLE IF NOT EXISTS share_links (
        token TEXT PRIMARY KEY, kind TEXT NOT NULL, entity_id INTEGER NOT NULL,
        tenant_id INTEGER NOT NULL, created_at TEXT NOT NULL, expires_at TEXT,
        views INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS login_throttle (
        key TEXT PRIMARY KEY, fails INTEGER NOT NULL DEFAULT 0,
        first_at TEXT NOT NULL, locked_until TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS visit_photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
        tenant_id INTEGER NOT NULL, filename TEXT NOT NULL, mime TEXT,
        caption TEXT, created_at TEXT NOT NULL)""")
    conn.commit()


# ---------------- بيانات الشركة ----------------
DEFAULT_VAT_RATE = 14.0


def company_vat_rate(conn, workspace_id):
    """نسبة الضريبة بتاعة الشركة — نفس المصدر اللي فاتورة الـPDF بتقرأ منه.

    النسبة مش متسجلة (NULL أو فاضية أو رقم غلط) → ١٤. النسبة ٠ متسجلة بتفضل ٠
    (شركة مش مسجلة في الضريبة)، مش بنحوّلها لـ١٤.
    """
    row = conn.execute("SELECT vat_rate FROM workspaces WHERE id=?",
                       (int(workspace_id),)).fetchone()
    if not row or row[0] is None or str(row[0]).strip() == "":
        return DEFAULT_VAT_RATE
    try:
        value = float(row[0])
    except (TypeError, ValueError):
        return DEFAULT_VAT_RATE
    if value < 0 or value > 100:
        return DEFAULT_VAT_RATE
    return value


def get_profile(conn, workspace_id):
    row = conn.execute("""SELECT name, COALESCE(tax_id,''), COALESCE(address,''),
                                 COALESCE(company_phone,''), COALESCE(vat_rate,14),
                                 COALESCE(inv_prefix,'INV'), COALESCE(inv_seq,0),
                                 COALESCE(quote_prefix,'QT'), COALESCE(quote_seq,0)
                          FROM workspaces WHERE id=?""", (workspace_id,)).fetchone()
    if not row:
        return {"name": "", "tax_id": "", "address": "", "phone": "", "vat_rate": 14,
                "inv_prefix": "INV", "inv_seq": 0, "quote_prefix": "QT", "quote_seq": 0}
    return {"name": row[0] or "", "tax_id": row[1], "address": row[2], "phone": row[3],
            "vat_rate": (float(row[4]) if row[4] is not None and str(row[4]).strip() != ""
                         else DEFAULT_VAT_RATE),
            "inv_prefix": row[5] or "INV", "inv_seq": row[6] or 0,
            "quote_prefix": row[7] or "QT", "quote_seq": row[8] or 0}


def save_profile(conn, workspace_id, data):
    prof = get_profile(conn, workspace_id)
    vat = data.get("vat_rate")
    try:
        vat = float(vat) if vat not in (None, "") else prof["vat_rate"]
    except (TypeError, ValueError):
        vat = prof["vat_rate"]
    if vat < 0 or vat > 100:
        return None, "نسبة الضريبة لازم تكون بين 0 و 100."
    conn.execute("""UPDATE workspaces SET tax_id=?, address=?, company_phone=?, vat_rate=?
                    WHERE id=?""",
                 ((data.get("tax_id") or "").strip(), (data.get("address") or "").strip(),
                  (data.get("phone") or "").strip(), vat, workspace_id))
    new_name = (data.get("name") or "").strip()
    if new_name:
        conn.execute("UPDATE workspaces SET name=? WHERE id=?", (new_name[:120], workspace_id))
    conn.commit()
    return get_profile(conn, workspace_id), None


# ---------------- ترقيم المستندات ----------------
def next_doc_number(conn, workspace_id, kind):
    """يرجّع رقم مستند متسلسل زي INV-2026-0007 ويزوّد العداد بأمان."""
    prof = get_profile(conn, workspace_id)
    year = datetime.now().year
    if kind == "invoice":
        prefix, seq = prof["inv_prefix"], prof["inv_seq"] + 1
        conn.execute("UPDATE workspaces SET inv_seq=? WHERE id=?", (seq, workspace_id))
    else:
        prefix, seq = prof["quote_prefix"], prof["quote_seq"] + 1
        conn.execute("UPDATE workspaces SET quote_seq=? WHERE id=?", (seq, workspace_id))
    conn.commit()
    return "%s-%d-%04d" % (prefix or ("INV" if kind == "invoice" else "QT"), year, seq)


def doc_number_for(conn, workspace_id, kind, entity_id):
    """رقم ثابت للمستند: مش بنزوّد العداد كل مرة نفتح الـPDF."""
    prof = get_profile(conn, workspace_id)
    if kind == "invoice":
        return "%s-%d-%04d" % (prof["inv_prefix"] or "INV", datetime.now().year, entity_id)
    return "%s-%d-%04d" % (prof["quote_prefix"] or "QT", datetime.now().year, entity_id)


# ---------------- ضريبة ----------------
def vat_split(total, rate):
    total = float(total or 0)
    rate = float(rate or 0)
    if rate <= 0:
        return {"net": total, "vat": 0.0, "gross": total, "rate": 0.0}
    net = round(total / (1 + rate / 100.0), 2)
    vat = round(total - net, 2)
    return {"net": net, "vat": vat, "gross": round(total, 2), "rate": rate}


# ---------------- حماية الدخول ----------------
MAX_FAILS = 5
LOCK_MINUTES = 10


def login_locked(conn, key):
    row = conn.execute("SELECT fails, locked_until FROM login_throttle WHERE key=?", (key,)).fetchone()
    if not row:
        return 0
    if row[1]:
        try:
            until = datetime.strptime(row[1], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            until = None
        if until and until > datetime.now():
            return int((until - datetime.now()).total_seconds() // 60) + 1
        conn.execute("DELETE FROM login_throttle WHERE key=?", (key,))
        conn.commit()
    return 0


def login_fail(conn, key):
    row = conn.execute("SELECT fails, first_at FROM login_throttle WHERE key=?", (key,)).fetchone()
    fails = (row[0] if row else 0) + 1
    first = row[1] if row else now()
    locked = None
    if fails >= MAX_FAILS:
        locked = (datetime.now() + timedelta(minutes=LOCK_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("""INSERT INTO login_throttle(key,fails,first_at,locked_until) VALUES(?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET fails=?, first_at=?, locked_until=?""",
                 (key, fails, first, locked, fails, first, locked))
    conn.commit()
    return MAX_FAILS - fails if not locked else 0


def login_ok(conn, key):
    conn.execute("DELETE FROM login_throttle WHERE key=?", (key,))
    conn.commit()


# ---------------- كلمة السر ----------------
def _hash(password):
    import hashlib
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                 salt.encode("utf-8"), 120000)
    return "pbkdf2$120000$%s$%s" % (salt, digest.hex())


def _verify(password, stored):
    import hashlib
    try:
        algo, rounds, salt, digest = (stored or "").split("$")
        if algo != "pbkdf2":
            return False
        check = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                    salt.encode("utf-8"), int(rounds))
        return secrets.compare_digest(check.hex(), digest)
    except Exception:
        return False


def change_password(conn, user_id, old_password, new_password, check_old=True):
    if not new_password or len(new_password) < 6:
        return "كلمة السر الجديدة لازم 6 حروف أو أرقام على الأقل."
    row = conn.execute("SELECT password_hash FROM workspace_members WHERE telegram_user_id=?",
                       (int(user_id),)).fetchone()
    if not row:
        return "الحساب مش موجود."
    if check_old and not _verify(old_password, row[0]):
        return "كلمة السر الحالية غلط."
    conn.execute("UPDATE workspace_members SET password_hash=? WHERE telegram_user_id=?",
                 (_hash(new_password), int(user_id)))
    conn.commit()
    return None


# ---------------- سجل النشاط ----------------
ACTION_AR = {
    "customer_add": "أضاف عميل", "customer_update": "عدّل عميل", "quote_create": "أنشأ عرض سعر",
    "invoice_create": "أنشأ فاتورة", "payment": "سجّل تحصيل", "expense": "سجّل مصروف",
    "part_add": "أضاف قطعة", "staff_add": "أضاف موظف", "report": "سجّل زيارة",
    "contract": "عقد صيانة", "login": "دخول", "password": "غيّر كلمة السر",
    "restore": "استرجع نسخة", "import": "استورد عملاء", "share": "شارك مستند",
    "backup": "عمل نسخة احتياطية", "create_invoice": "أنشأ فاتورة",
    "create_quote": "أنشأ عرض سعر", "add_customer": "أضاف عميل",
    "update_customer": "عدّل عميل", "add_payment": "سجّل تحصيل",
    "add_expense": "سجّل مصروف", "add_report": "سجّل زيارة",
    "save_quote": "أنشأ عرض سعر", "add_maintenance_report": "سجّل زيارة",
    "add_quote": "أنشأ عرض سعر", "invoice_from_quote": "أنشأ فاتورة",
    "record_payment": "سجّل تحصيل", "payment_record": "سجّل تحصيل",
}


def activity_list(conn, workspace_id, limit=60):
    rows = conn.execute("""SELECT a.created_at, a.action, a.entity, a.entity_id, a.actor_id,
                                  COALESCE(m.name,'')
                           FROM audit_log a LEFT JOIN workspace_members m
                             ON m.telegram_user_id=a.actor_id AND m.workspace_id=a.tenant_id
                           WHERE a.tenant_id=? ORDER BY a.id DESC LIMIT ?""",
                        (workspace_id, int(limit))).fetchall()
    out = []
    for created, action, entity, entity_id, actor, name in rows:
        out.append({"at": created, "action": action, "label": ACTION_AR.get(action, action or ""),
                    "entity": entity, "entity_id": entity_id, "actor": name or ("#%s" % actor)})
    return out


def log(conn, workspace_id, actor_id, action, entity=None, entity_id=None):
    try:
        conn.execute("""INSERT INTO audit_log(actor_id,action,entity,entity_id,created_at,tenant_id)
                        VALUES(?,?,?,?,?,?)""",
                     (int(actor_id or 0), action, entity, entity_id, now(), workspace_id))
        conn.commit()
    except Exception:
        pass


# ---------------- نسخ واسترجاع ----------------
# النسخة الكاملة ملف زيب واحد فيه: القاعدة + صور الزيارات + التوقيعات + manifest.json
# (بصمة sha256 لكل ملف). الزيب بيخلي النسخة ملف واحد ينفع ينتقل على فلاشة أو يتبعت،
# والبيان بيخلي الاسترجاع يرفض أي نسخة ناقصة أو متغيرة قبل ما يلمس بيانات حد.
BACKUP_FORMAT = "maintpro-backup/2"
BACKUP_DB = "maintpro.db"
BACKUP_MANIFEST = "manifest.json"
BACKUP_PHOTOS = "visit_photos"
BACKUP_SIGNATURES = "signatures"
BACKUP_README = "اقرأني.txt"
SIGNATURE_DIR = DATA_DIR / "signatures"
LEGACY_WARNING = ("نسخة قديمة (من .129 أو أقدم): فيها بيانات القاعدة بس، من غير صور الزيارة "
                  "والتوقيعات. الصور والتوقيعات اللي على الجهاز مش هتتغير.")


class BackupError(Exception):
    """النسخة نفسها فيها مشكلة — بتطلع للمستخدم كرسالة واضحة."""


def backup_dir():
    """مجلد النسخ: MAINTPRO_BACKUP_DIR لو متحدد، وإلا مجلد backups جنب البرنامج."""
    env = (os.getenv("MAINTPRO_BACKUP_DIR") or "").strip()
    legacy = HERE / "backups"
    if env:
        path = Path(env).expanduser().resolve()
    else:
        try:
            has_old = legacy.is_dir() and any(legacy.iterdir())
        except OSError:
            has_old = False
        path = legacy if has_old else (DATA_DIR / "backups")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = DATA_DIR / "backups"
        path.mkdir(parents=True, exist_ok=True)
    return path


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _free_name(folder, stem, suffix):
    target = Path(folder) / (stem + suffix)
    bump = 2
    while target.exists():
        target = Path(folder) / ("%s-%d%s" % (stem, bump, suffix))
        bump += 1
    return target


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _db_snapshot(db_path, target):
    """نسخة متسقة من القاعدة بواجهة SQLite نفسها — آمنة والسيرفر شغال."""
    source = sqlite3.connect(str(db_path), timeout=30)
    dest = sqlite3.connect(str(target))
    try:
        with dest:
            source.backup(dest)
    finally:
        source.close()
        dest.close()


def _files_in(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return [path for path in sorted(folder.rglob("*")) if path.is_file()]


def _backup_readme(build, created):
    """ملف مقروء جوه الزيب: إيه اللي جوّاه وإزاي يترجّع — يفضل مع النسخة لو اتبعتت لحد تاني."""
    return ("\n".join([
        "نسخة MaintPro الاحتياطية",
        "========================",
        "",
        "اتعملت: %s" % created,
        "الإصدار: %s" % (build or "-"),
        "",
        "اللي جوّه الملف:",
        "  maintpro.db      قاعدة البيانات كلها (الحسابات وكل الشركات)",
        "  visit_photos/    صور الزيارات",
        "  signatures/      توقيعات العملاء",
        "  manifest.json    بيان فيه حجم وبصمة sha256 لكل ملف (الاسترجاع بيقارن بيه)",
        "  اقرأني.txt       الملف ده",
        "",
        "إزاي ترجّع النسخة:",
        "  1) اقفل البرنامج.",
        "  2) من مجلد البرنامج شغّل:",
        "     python3 restore-backup.py \"مسار النسخة.zip\"",
        "     ولو مجلد البيانات في مكان تاني:",
        "     python3 restore-backup.py \"النسخة.zip\" --data-dir ~/data",
        "  3) شغّل البرنامج تاني.",
        "",
        "أو من جوه البرنامج: شاشة البيانات ← النسخ الاحتياطي ← «استرجاع»",
        "(لازم تكون داخل بحساب مسؤول المنصة، ودي مش متاحة على تنصيبة فاضية).",
        "",
        "لو الملف ناقص أو اتغير أي بايت فيه، الاسترجاع بيرفضه ويقول أي ملف ناقص،",
        "والبيانات اللي على الجهاز بتفضل زي ما هي.",
        "",
    ]) + "\n").encode("utf-8")


def make_backup(db_path, keep=10):
    """نسخة القاعدة بس — اللي بتتاخد تلقائي قبل ترقية السكيما (الترقية مش بتلمس الملفات)."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return None, "قاعدة البيانات مش موجودة."
    dest = _free_name(backup_dir(), "maintpro-" + _stamp(), ".db")
    try:
        _db_snapshot(db_path, dest)
    except Exception as exc:
        return None, "فشل النسخ: %s" % exc
    files = sorted(backup_dir().glob("maintpro-2*.db"), reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest, None


def make_full_backup(db_path, keep=10, build="", photo_dir=None, signature_dir=None):
    """نسخة كاملة في زيب واحد: القاعدة + صور الزيارات + التوقيعات.

    بيرجّع (path, err). جوه الزيب manifest.json فيه الحجم وبصمة sha256 لكل ملف،
    والاسترجاع بيقارن بيهم قبل ما يلمس أي بيانات.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        return None, "قاعدة البيانات مش موجودة."
    photo_dir = Path(photo_dir or PHOTO_DIR)
    signature_dir = Path(signature_dir or SIGNATURE_DIR)
    work = Path(tempfile.mkdtemp(prefix="maintpro-backup-"))
    try:
        snapshot = work / BACKUP_DB
        try:
            _db_snapshot(db_path, snapshot)
        except Exception as exc:
            return None, "فشل النسخ: %s" % exc
        check = sqlite3.connect(str(snapshot))
        try:
            state = check.execute("PRAGMA integrity_check").fetchone()
        finally:
            check.close()
        if not state or state[0] != "ok":
            return None, "قاعدة البيانات فيها مشكلة، النسخة اتلغت."
        created = now()
        readme = _backup_readme(build, created)
        entries = [{"path": BACKUP_DB, "size": snapshot.stat().st_size,
                    "sha256": _sha256_file(snapshot)},
                   {"path": BACKUP_README, "size": len(readme),
                    "sha256": hashlib.sha256(readme).hexdigest()}]
        photos = _files_in(photo_dir)
        signatures = _files_in(signature_dir)
        folders = ((BACKUP_PHOTOS, photo_dir, photos),
                   (BACKUP_SIGNATURES, signature_dir, signatures))
        for label, folder, files in folders:
            for path in files:
                entries.append({"path": "%s/%s" % (label, path.relative_to(folder).as_posix()),
                                "size": path.stat().st_size,
                                "sha256": _sha256_file(path)})
        manifest = {"format": BACKUP_FORMAT,
                    "build": build or "",
                    "created_at": created,
                    "database": {"path": BACKUP_DB, "size": snapshot.stat().st_size,
                                 "sha256": entries[0]["sha256"]},
                    "counts": {BACKUP_PHOTOS: len(photos), BACKUP_SIGNATURES: len(signatures)},
                    "files": entries}
        dest = _free_name(backup_dir(), "maintpro-backup-" + _stamp(), ".zip")
        try:
            with zipfile.ZipFile(str(dest), "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(BACKUP_MANIFEST,
                                 json.dumps(manifest, ensure_ascii=False, indent=1))
                archive.writestr(BACKUP_README, readme)
                archive.write(str(snapshot), BACKUP_DB)
                for label, folder, files in folders:
                    for path in files:
                        archive.write(str(path),
                                      "%s/%s" % (label, path.relative_to(folder).as_posix()))
            with zipfile.ZipFile(str(dest)) as archive:
                if archive.testzip() is not None:
                    raise BackupError("الزيب اتكتب ناقص")
        except Exception as exc:
            try:
                dest.unlink()
            except OSError:
                pass
            return None, "فشل النسخ: %s" % exc
        kept = sorted(backup_dir().glob("maintpro-backup-*.zip"), reverse=True)
        for old in kept[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
        return dest, None
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def list_backups():
    """كل النسخ اللي في المجلد: الكاملة (.zip) والقديمة (.db) — القديمة بتفضل قابلة للاسترجاع."""
    folder = backup_dir()
    rows = []
    for path in folder.glob("maintpro-backup-*.zip"):
        try:
            stat = path.stat()
        except OSError:
            continue
        item = {"name": path.name, "size": stat.st_size, "kind": "full", "legacy": False,
                "photos": 0, "signatures": 0, "build": "",
                "at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")}
        try:
            with zipfile.ZipFile(str(path)) as archive:
                manifest = json.loads(archive.read(BACKUP_MANIFEST).decode("utf-8"))
            counts = manifest.get("counts") or {}
            item["photos"] = int(counts.get(BACKUP_PHOTOS) or 0)
            item["signatures"] = int(counts.get(BACKUP_SIGNATURES) or 0)
            item["build"] = str(manifest.get("build") or "")
        except Exception:
            item["kind"] = "damaged"
        rows.append((stat.st_mtime, item))
    for path in folder.glob("maintpro-*.db"):
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append((stat.st_mtime, {"name": path.name, "size": stat.st_size, "kind": "db",
                                     "legacy": True, "photos": 0, "signatures": 0, "build": "",
                                     "at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")}))
    rows.sort(key=lambda row: row[0], reverse=True)
    return [item for _mtime, item in rows]


def _looks_like_db(path):
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        row = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()
        conn.close()
        return bool(row and row[0] >= 5)
    except Exception:
        return False


def _read_manifest(archive):
    try:
        raw = archive.read(BACKUP_MANIFEST)
    except KeyError:
        raise BackupError("الملف ده مش نسخة كاملة — جوّاه مفيش manifest.json. "
                          "لو ده ملف قاعدة قديم، استرجعه من اسمه اللي بينتهي بـ.db.")
    except Exception:
        raise BackupError("ملف البيان اللي جوه النسخة تالف.")
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        raise BackupError("ملف البيان اللي جوه النسخة تالف.")


def _verify_full_backup(source, work):
    """يفك النسخة في مجلد مؤقت ويتأكد إن كل ملف موجود بنفس الحجم والبصمة، والقاعدة سليمة."""
    try:
        archive = zipfile.ZipFile(str(source))
    except zipfile.BadZipFile:
        raise BackupError("النسخة تالفة — مش ملف زيب سليم.")
    with archive:
        names = archive.namelist()
        for name in names:
            pure = Path(name)
            if pure.is_absolute() or ".." in pure.parts:
                raise BackupError("النسخة فيها مسار غريب: %s" % name)
        manifest = _read_manifest(archive)
        if manifest.get("format") != BACKUP_FORMAT:
            raise BackupError("صيغة النسخة مش معروفة (%s)." % (manifest.get("format") or "؟"))
        entries = manifest.get("files") or []
        if not entries:
            raise BackupError("النسخة ناقصة: البيان مفيهوش قائمة ملفات.")
        missing = [str(entry.get("path")) for entry in entries
                   if str(entry.get("path")) not in names]
        if missing:
            raise BackupError("النسخة ناقصة: %s ملف مش موجود (%s)."
                              % (len(missing), ", ".join(missing[:3])))
        archive.extractall(str(work), members=names)
    damaged = []
    for entry in entries:
        target = work / str(entry.get("path"))
        if not target.is_file():
            damaged.append(str(entry.get("path")))
            continue
        if (target.stat().st_size != int(entry.get("size") or -1)
                or _sha256_file(target) != str(entry.get("sha256") or "")):
            damaged.append(str(entry.get("path")))
    if damaged:
        raise BackupError("النسخة ناقصة أو متغيرة: %s ملف مش مطابق (%s)."
                          % (len(damaged), ", ".join(damaged[:3])))
    db_file = work / BACKUP_DB
    if not db_file.is_file():
        raise BackupError("النسخة مفيهاش قاعدة بيانات.")
    try:
        conn = sqlite3.connect(str(db_file))
        try:
            state = conn.execute("PRAGMA integrity_check").fetchone()
            tables = conn.execute("SELECT count(*) FROM sqlite_master "
                                  "WHERE type='table'").fetchone()
        finally:
            conn.close()
    except Exception:
        raise BackupError("قاعدة البيانات اللي جوه النسخة مش بتتفتح.")
    if not state or state[0] != "ok" or not tables or tables[0] < 5:
        raise BackupError("قاعدة البيانات اللي جوه النسخة تالفة.")
    return manifest


def _swap_dir(live, prepared, work, tag):
    """يبدّل مجلد كامل بالجاهز من النسخة، وبيرجّع مكان القديم عشان نقدر نرجّعه."""
    live = Path(live)
    stash = None
    if live.exists():
        stash = Path(work) / ("previous-" + tag)
        if stash.exists():
            shutil.rmtree(str(stash), ignore_errors=True)
        os.replace(str(live), str(stash))
    live.parent.mkdir(parents=True, exist_ok=True)
    prepared = Path(prepared)
    if prepared.is_dir():
        os.replace(str(prepared), str(live))
    else:
        live.mkdir(parents=True, exist_ok=True)
    return stash


def _undo_swap(live, stash):
    live = Path(live)
    if live.exists():
        shutil.rmtree(str(live), ignore_errors=True)
    if stash is not None and Path(stash).exists():
        os.replace(str(stash), str(live))


def _repair_signature_paths(conn, signature_dir):
    """بعد الاسترجاع على جهاز تاني: مسار التوقيع المطلق بيتظبط على مجلد الجهاز الحالي."""
    folder = Path(signature_dir)
    fixed = 0
    try:
        rows = conn.execute("SELECT id, signature_path FROM maintenance_reports "
                            "WHERE COALESCE(signature_path,'') <> ''").fetchall()
    except sqlite3.Error:
        return 0
    for report_id, stored in rows:
        target = folder / Path(stored).name
        if target.is_file() and str(target) != stored:
            conn.execute("UPDATE maintenance_reports SET signature_path=? WHERE id=?",
                         (str(target), report_id))
            fixed += 1
    if fixed:
        conn.commit()
    return fixed


def _restore_legacy(db_path, source, photo_dir, signature_dir):
    """نسخة .129 أو أقدم: قاعدة بس. بترجع زي ما هي، وبتقول للمستخدم إن مفيش صور ولا توقيعات."""
    if not _looks_like_db(source):
        return None, "الملف ده مش نسخة صالحة.", None
    safety = None
    if Path(db_path).is_file():
        safety, err = make_full_backup(db_path, keep=20, photo_dir=photo_dir,
                                       signature_dir=signature_dir)
        if err:
            return None, "مش قادر أعمل نسخة أمان قبل الاسترجاع: %s" % err, None
    try:
        src = sqlite3.connect(str(source))
        dst = sqlite3.connect(str(db_path), timeout=30)
        try:
            with dst:
                src.backup(dst)
            fixed = _repair_signature_paths(dst, signature_dir)
        finally:
            src.close()
            dst.close()
    except Exception as exc:
        return None, "فشل الاسترجاع: %s" % exc, None
    return safety, None, {"kind": "legacy", "photos": 0, "signatures": 0,
                          "signatures_repaired": fixed, "build": "",
                          "warning": LEGACY_WARNING}


def restore_from_path(db_path, source, photo_dir=None, signature_dir=None):
    """بيرجّع (safety, err, info). بيقبل نسخة كاملة (.zip) أو نسخة قاعدة قديمة (.db).

    النسخة الكاملة: بتتحقق كلها الأول (حجم + بصمة + سلامة القاعدة)، وبعدين بتعمل
    نسخة أمان من الحالة الحالية، وبعدين بترجع القاعدة والصور والتوقيعات.
    أي نسخة ناقصة أو تالفة بترجع برسالة واضحة من غير ما تلمس البيانات الموجودة.
    """
    db_path = Path(db_path)
    source = Path(source)
    if not source.is_file():
        return None, "النسخة مش موجودة.", None
    photo_dir = Path(photo_dir or PHOTO_DIR)
    signature_dir = Path(signature_dir or SIGNATURE_DIR)
    suffix = source.suffix.lower()
    if suffix == ".db":
        return _restore_legacy(db_path, source, photo_dir, signature_dir)
    if suffix != ".zip":
        return None, "صيغة النسخة مش معروفة: لازم .zip (نسخة كاملة) أو .db (نسخة قديمة).", None
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    work = Path(tempfile.mkdtemp(prefix=".maintpro-restore-", dir=str(db_path.parent)))
    try:
        try:
            manifest = _verify_full_backup(source, work)
        except BackupError as exc:
            return None, str(exc), None
        safety = None
        if db_path.is_file():
            safety, err = make_full_backup(db_path, keep=20, photo_dir=photo_dir,
                                           signature_dir=signature_dir)
            if err:
                return None, "مش قادر أعمل نسخة أمان قبل الاسترجاع: %s" % err, None
        stash_photos = _swap_dir(photo_dir, work / BACKUP_PHOTOS, work, "photos")
        try:
            stash_signatures = _swap_dir(signature_dir, work / BACKUP_SIGNATURES,
                                         work, "signatures")
            try:
                source_db = sqlite3.connect(str(work / BACKUP_DB))
                target_db = sqlite3.connect(str(db_path), timeout=30)
                try:
                    with target_db:
                        source_db.backup(target_db)
                    fixed = _repair_signature_paths(target_db, signature_dir)
                finally:
                    source_db.close()
                    target_db.close()
            except Exception:
                _undo_swap(signature_dir, stash_signatures)
                raise
        except Exception as exc:
            _undo_swap(photo_dir, stash_photos)
            return None, "فشل الاسترجاع: %s" % exc, None
        counts = manifest.get("counts") or {}
        return safety, None, {"kind": "full",
                              "photos": int(counts.get(BACKUP_PHOTOS) or 0),
                              "signatures": int(counts.get(BACKUP_SIGNATURES) or 0),
                              "signatures_repaired": fixed,
                              "build": str(manifest.get("build") or ""),
                              "warning": ""}
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def restore_backup(db_path, name, photo_dir=None, signature_dir=None):
    """استرجاع نسخة من مجلد النسخ بالاسم اللي المستخدم شايفه في القائمة."""
    return restore_from_path(db_path, backup_dir() / Path(name).name, photo_dir, signature_dir)


# ---------------- استيراد عملاء CSV ----------------
def import_customers_csv(conn, workspace_id, raw_text, actor_id=0):
    """يقبل أعمدة: company,name,phone,address بأي ترتيب، ويرجّع تقرير."""
    if isinstance(raw_text, bytes):
        raw_text = raw_text.decode("utf-8-sig", errors="replace")
    text = (raw_text or "").strip()
    if not text:
        return None, "الملف فاضي."
    sample = text.splitlines()[0]
    delimiter = ","
    for cand in (",", ";", "\t"):
        if sample.count(cand) >= sample.count(delimiter):
            delimiter = cand
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    headers = [h.strip().lower() for h in (reader.fieldnames or [])]
    if not headers:
        return None, "مفيش عناوين أعمدة في أول سطر."
    def pick(row, names):
        for key, value in row.items():
            if key and key.strip().lower() in names:
                return (value or "").strip()
        return ""
    added, skipped, errors = 0, 0, []
    for index, row in enumerate(reader, start=2):
        company = pick(row, {"company", "الشركة", "اسم الشركة", "company name"})
        name = pick(row, {"name", "الاسم", "اسم العميل", "contact"})
        phone = pick(row, {"phone", "الهاتف", "الموبايل", "mobile", "tel"})
        address = pick(row, {"address", "العنوان", "title"})
        if not (company or name or phone):
            skipped += 1
            continue
        phone_digits = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
        try:
            exists = conn.execute("""SELECT id FROM customers WHERE tenant_id=?
                                     AND (COALESCE(company,'')=? AND COALESCE(name,'')=?)""",
                                  (workspace_id, company, name)).fetchone()
            if exists:
                skipped += 1
                continue
            conn.execute("""INSERT INTO customers(company,name,phone,address,tenant_id)
                            VALUES(?,?,?,?,?)""",
                         (company, name, phone_digits, address, workspace_id))
            added += 1
        except Exception as exc:
            errors.append("سطر %d: %s" % (index, exc))
    conn.commit()
    log(conn, workspace_id, actor_id, "import", "customers", added)
    return {"added": added, "skipped": skipped, "errors": errors[:5]}, None


# ---------------- روابط مشاركة ----------------
def create_share(conn, workspace_id, kind, entity_id, days=14):
    token = secrets.token_urlsafe(18)
    expires = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("""INSERT INTO share_links(token,kind,entity_id,tenant_id,created_at,expires_at)
                    VALUES(?,?,?,?,?,?)""",
                 (token, kind, int(entity_id), workspace_id, now(), expires))
    conn.commit()
    return token


def resolve_share(conn, token):
    row = conn.execute("""SELECT kind, entity_id, tenant_id, expires_at FROM share_links
                          WHERE token=?""", (token,)).fetchone()
    if not row:
        return None, "الرابط مش موجود."
    if row[3]:
        try:
            if datetime.strptime(row[3], "%Y-%m-%d %H:%M:%S") < datetime.now():
                return None, "الرابط انتهت صلاحيته."
        except ValueError:
            pass
    conn.execute("UPDATE share_links SET views=views+1 WHERE token=?", (token,))
    conn.commit()
    return {"kind": row[0], "entity_id": row[1], "workspace_id": row[2]}, None


# ---------------- صور الزيارات ----------------
IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
               (b"\xff\xd8\xff", ".jpg", "image/jpeg"))


def image_kind(data):
    """نوع الصورة من أول بايتات الملف — مش من اسم الملف ولا من اللي بيقوله العميل."""
    for magic, ext, mime in IMAGE_MAGIC:
        if data[:len(magic)] == magic:
            return ext, mime
    return None, None


def save_visit_photo(conn, workspace_id, report_id, filename, data, mime="image/jpeg", caption=""):
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    # الصورة لازم تكون على زيارة من نفس الشركة.
    owner = conn.execute("SELECT id FROM maintenance_reports WHERE id=? AND tenant_id=?",
                         (int(report_id), int(workspace_id))).fetchone()
    if not owner:
        return None
    ext, real_mime = image_kind(data)
    if not ext:
        return None
    safe = "r%s-%s%s" % (report_id, secrets.token_hex(4), ext)
    target = PHOTO_DIR / safe
    target.write_bytes(data)
    conn.execute("""INSERT INTO visit_photos(report_id,tenant_id,filename,mime,caption,created_at)
                    VALUES(?,?,?,?,?,?)""",
                 (int(report_id), workspace_id, safe, real_mime, caption, now()))
    conn.commit()
    return safe


def list_visit_photos(conn, workspace_id, report_id):
    rows = conn.execute("""SELECT id, filename, mime, COALESCE(caption,'') FROM visit_photos
                           WHERE tenant_id=? AND report_id=? ORDER BY id""",
                        (workspace_id, int(report_id))).fetchall()
    return [{"id": r[0], "file": r[1], "mime": r[2], "caption": r[3]} for r in rows]


def photo_path(filename):
    return PHOTO_DIR / Path(filename).name


# ---------------- QR للفاتورة الضريبية ----------------
def _tlv(tag, value):
    raw = str(value).encode("utf-8")
    return struct.pack(">B", tag) + struct.pack(">B", len(raw)) + raw


def einvoice_qr(seller_name, tax_id, stamp, total, vat_total):
    """QR بصيغة الفاتورة الإلكترونية (TLV + Base64): الاسم، الرقم الضريبي، الوقت، الإجمالي، الضريبة."""
    payload = b"".join([
        _tlv(1, seller_name or ""),
        _tlv(2, tax_id or ""),
        _tlv(3, stamp or now()),
        _tlv(4, "%.2f" % float(total or 0)),
        _tlv(5, "%.2f" % float(vat_total or 0)),
    ])
    return base64.b64encode(payload).decode("ascii")


def qr_drawing(data, size=92):
    try:
        from reportlab.graphics.barcode.qr import QrCodeWidget
        from reportlab.graphics.shapes import Drawing
        widget = QrCodeWidget(data, barLevel="M")
        bounds = widget.getBounds()
        width = (bounds[2] - bounds[0]) or 1
        height = (bounds[3] - bounds[1]) or 1
        drawing = Drawing(size, size, transform=[size / width, 0, 0, size / height, 0, 0])
        drawing.add(widget)
        return drawing
    except Exception:
        return None
