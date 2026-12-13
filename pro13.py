# -*- coding: utf-8 -*-
"""نسخة كاملة لكل شركة لوحدها + استرجاع محدود بمساحة الجلسة (.131).

الملف اللي بيتعمل فيه صفوف الشركة بس (قاعدة مصفّاة) + صورها + توقيعاتها، في زيب واحد
بنفس شكل .130: manifest.json + اقرأني.txt + maintpro.db + مجلدات الملفات.

الهوية: رقم المساحة مش هوية (الرقم ١ على تنصيبة تانية ممكن يكون شركة تانية)، فكل مساحة
ليها tenant_uid عشوائي بيتكتب في البيان. الـuid للتشخيص والتحذير، مش شرط قبول:
القاعدة اللي بتحمي البيانات إن الاسترجاع بيكتب جوّه مساحة الجلسة بس، ومبيلمسش صف
شركة تانية ولا ملفها — لا بالحذف ولا بالإدخال.
"""
import base64
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import pro as pro_features

TENANT_FORMAT = "maintpro-backup/3"
TENANT_SCOPE = "tenant"
TENANT_KEEP = 7
TENANT_MAX_BYTES = 300 * 1024 * 1024
TENANT_SAFETY_KEEP = 3
TENANT_ROOT = "tenants"
TENANT_SAFETY = "safety"
TENANT_DB = pro_features.BACKUP_DB
TENANT_MANIFEST = pro_features.BACKUP_MANIFEST
TENANT_README = pro_features.BACKUP_README
TENANT_PHOTOS = pro_features.BACKUP_PHOTOS
TENANT_SIGNATURES = pro_features.BACKUP_SIGNATURES
OTHER_INSTALL_WARNING = ("النسخة دي اتعملت على تنصيبة تانية (أو مساحة عمل تانية). رجعت جوّه "
                         "مساحتك انت، وبيانات أي شركة تانية على الجهاز ده مش اتلمست.")

# الجداول اللي بتتنسخ مع الشركة = أي جدول فيه عمود tenant_id (بيتحدد من السكيما نفسها).
# ترتيب الإدخال: الأب قبل الابن (المفاتيح بتترقّم من جديد عند التعارض).
FK_PARENTS = {
    "quote_headers": {"customer_id": "customers"},
    "quotes": {"customer_id": "customers"},
    "maintenance_reports": {"customer_id": "customers"},
    "consultations": {"customer_id": "customers"},
    "contracts": {"customer_id": "customers"},
    "invoices": {"quote_id": "quote_headers", "customer_id": "customers"},
    "invoice_payments": {"invoice_id": "invoices"},
    "quote_items": {"quote_id": "quote_headers"},
    "visit_photos": {"report_id": "maintenance_reports"},
}
INSERT_ORDER = ("customers", "parts", "quote_headers", "quotes", "quote_items",
                "maintenance_reports", "contracts", "consultations", "invoices",
                "invoice_payments", "expenses", "settings", "audit_log", "error_log",
                "notify_queue", "share_links", "visit_photos")
# جداول مش بتاعة الشركة: جلسات وأكواد ومحاسبة المنصة وإعداداتها واشتراكات.
NOT_TENANT_DATA = ("app_codes", "app_sessions", "login_throttle", "platform_admins",
                   "platform_settings", "user_preferences", "workspace_invites",
                   "subscriptions", "activation_codes")


class TenantBackupError(Exception):
    """النسخة نفسها فيها مشكلة — بتطلع للمستخدم كرسالة واضحة."""


# ---------------- أدوات صغيرة ----------------
def _columns(conn, table):
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
    except sqlite3.DatabaseError:
        return []


def _table_exists(conn, table):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (table,)).fetchone())


def tenant_tables(conn):
    """جداول الشركة: كل جدول فيه tenant_id — يعني جدول جديد بيدخل النسخة لوحده."""
    names = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return [name for name in names if "tenant_id" in _columns(conn, name)]


def _insert_order(tables):
    known = [name for name in INSERT_ORDER if name in tables]
    return known + sorted(name for name in tables if name not in INSERT_ORDER)


def _safe_uid(uid):
    clean = re.sub(r"[^0-9A-Za-z_-]", "", str(uid or ""))[:64]
    return clean or "unknown"


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def backup_name(folder):
    """اسم مرتب بالزمن: الأحدث دايمًا بعد الأقدم، حتى لو اتنين في نفس الثانية."""
    folder = Path(folder)
    stamp = _stamp()
    prefix = "maintpro-tenant-%s-" % stamp
    seq = 1
    for path in folder.glob(prefix + "*.zip"):
        try:
            seq = max(seq, int(path.name[len(prefix):len(prefix) + 4]) + 1)
        except (ValueError, IndexError):
            continue
    # الذيل العشوائي بيمنع اتنين نسخ في نفس اللحظة من الكتابة على نفس الملف،
    # والتسلسل بيمنع الترتيب العشوائي عشان الأقدم يتشال الأول.
    return folder / ("maintpro-tenant-%s-%04d-%s.zip" % (stamp, seq, uuid.uuid4().hex[:4]))


# ---------------- هوية الشركة ----------------
def ensure_tenant_uids(conn):
    """عمود tenant_uid على workspaces: معرّف ثابت للشركة عبر التنصيبات. آمن للنداء المتكرر."""
    if not _columns(conn, "workspaces"):
        return 0
    if "tenant_uid" not in _columns(conn, "workspaces"):
        conn.execute("ALTER TABLE workspaces ADD COLUMN tenant_uid TEXT NOT NULL DEFAULT ''")
    pending = [row[0] for row in conn.execute(
        "SELECT id FROM workspaces WHERE COALESCE(tenant_uid,'')=''")]
    for workspace_id in pending:
        conn.execute("UPDATE workspaces SET tenant_uid=? WHERE id=? "
                     "AND COALESCE(tenant_uid,'')=''", (uuid.uuid4().hex, int(workspace_id)))
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_workspaces_uid "
                     "ON workspaces(tenant_uid) WHERE COALESCE(tenant_uid,'')<>''")
    except sqlite3.DatabaseError:
        pass
    conn.commit()
    return len(pending)


def workspace_uid(conn, workspace_id):
    ensure_tenant_uids(conn)
    row = conn.execute("SELECT tenant_uid FROM workspaces WHERE id=?",
                       (int(workspace_id),)).fetchone()
    return str(row[0]) if row and row[0] else ""


def tenant_dir(uid, create=True):
    """مجلد نسخ الشركة: backups/tenants/<uid> — كل شركة في مجلدها، فمفيش مسار مشترك."""
    folder = Path(pro_features.backup_dir()) / TENANT_ROOT / _safe_uid(uid)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def safety_dir(uid):
    folder = tenant_dir(uid) / TENANT_SAFETY
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# ---------------- تجهيز النسخة ----------------
def _tenant_files(conn, tenant_id, photo_dir, signature_dir):
    """صور الشركة وتوقيعاتها من على القرص — من صفوفها هي بس."""
    photos = []
    seen = set()
    for (name,) in conn.execute("SELECT filename FROM visit_photos WHERE tenant_id=? ORDER BY id",
                                (int(tenant_id),)).fetchall():
        base = Path(str(name or "")).name
        if not base or base in seen:
            continue
        path = Path(photo_dir) / base
        if path.is_file():
            seen.add(base)
            photos.append((base, path))
    signatures = []
    for report_id, stored in conn.execute(
            "SELECT id, COALESCE(signature_path,'') FROM maintenance_reports "
            "WHERE tenant_id=? AND COALESCE(signature_path,'')<>'' ORDER BY id",
            (int(tenant_id),)).fetchall():
        base = Path(str(stored)).name
        path = Path(signature_dir) / base
        if base and path.is_file():
            signatures.append((int(report_id), base, path))
    return photos, signatures


def _filter_snapshot(path, tenant_id, tables):
    """اللقطة بتتقص على الشركة: أي صف مش بتاعها بيتشال من الزيب نفسه، مش وقت الاسترجاع بس."""
    conn = sqlite3.connect(str(path), timeout=30)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        for table in tables:
            conn.execute("DELETE FROM %s WHERE COALESCE(tenant_id,-1)<>?" % table,
                         (int(tenant_id),))
        for table in NOT_TENANT_DATA:
            if _table_exists(conn, table):
                conn.execute("DELETE FROM %s" % table)
        conn.execute("DELETE FROM workspaces WHERE id<>?", (int(tenant_id),))
        conn.execute("DELETE FROM workspace_members WHERE workspace_id<>?", (int(tenant_id),))
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def _snapshot_problem(path, tenant_id, tables):
    """فحص ذاتي بعد التقص: مفيش صف ولا حساب ولا مساحة لشركة تانية جوه الملف."""
    conn = sqlite3.connect(str(path), timeout=30)
    try:
        state = conn.execute("PRAGMA integrity_check").fetchone()
        if not state or state[0] != "ok":
            return "قاعدة البيانات فيها مشكلة، النسخة اتلغت."
        for table in tables:
            extra = conn.execute("SELECT COUNT(*) FROM %s WHERE COALESCE(tenant_id,-1)<>?"
                                 % table, (int(tenant_id),)).fetchone()[0]
            if extra:
                return "نسخة الشركة طلع فيها %d صف مش بتاعها في %s — اتلغت." % (extra, table)
        spaces = [int(row[0]) for row in conn.execute("SELECT id FROM workspaces")]
        if spaces != [int(tenant_id)]:
            return "نسخة الشركة طلع فيها مساحة عمل تانية — اتلغت."
        members = conn.execute("SELECT COUNT(*) FROM workspace_members WHERE workspace_id<>?",
                               (int(tenant_id),)).fetchone()[0]
        if members:
            return "نسخة الشركة طلع فيها حسابات مساحة تانية — اتلغت."
        return ""
    finally:
        conn.close()


def _canon(value):
    if isinstance(value, bytes):
        return {"b64": base64.b64encode(value).decode("ascii")}
    if value is None or isinstance(value, (int, float, str)):
        return value
    return str(value)


def tenant_digest(conn, tenant_id, tables):
    """بصمة محتوى الشركة: أي تعديل في صف واحد بيغيّرها، حتى لو البصمات اتحسبت من جديد."""
    digest = hashlib.sha256()
    digest.update(b"maintpro-tenant/1\n")
    for table in sorted(tables):
        cols = _columns(conn, table)
        rows = conn.execute("SELECT * FROM %s WHERE COALESCE(tenant_id,-1)=? ORDER BY rowid"
                            % table, (int(tenant_id),)).fetchall()
        digest.update(("%s|%d|%s\n" % (table, len(rows), ",".join(cols))).encode("utf-8"))
        for row in rows:
            digest.update(json.dumps([_canon(cell) for cell in row],
                                     ensure_ascii=False).encode("utf-8"))
            digest.update(b"\n")
    for table, key in (("workspaces", "id"), ("workspace_members", "workspace_id")):
        cols = _columns(conn, table)
        if not cols:
            continue
        rows = conn.execute("SELECT * FROM %s WHERE %s=? ORDER BY rowid" % (table, key),
                            (int(tenant_id),)).fetchall()
        digest.update(("%s|%d|%s\n" % (table, len(rows), ",".join(cols))).encode("utf-8"))
        for row in rows:
            digest.update(json.dumps([_canon(cell) for cell in row],
                                     ensure_ascii=False).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _tenant_readme(name, build, created, uid, photos, signatures, rows):
    return ("\n".join([
        "نسخة MaintPro الاحتياطية — شركة واحدة",
        "====================================",
        "",
        "الشركة: %s" % (name or "-"),
        "اتعملت: %s" % created,
        "الإصدار: %s" % (build or "-"),
        "معرّف الشركة: %s" % (uid or "-"),
        "",
        "اللي جوّه الملف:",
        "  maintpro.db      قاعدة بيانات الشركة دي بس (%d صف في %d جدول)" % (rows, 1),
        "  visit_photos/    صور الزيارات (%d)" % photos,
        "  signatures/      توقيعات العملاء (%d)" % signatures,
        "  manifest.json    بيان فيه حجم وبصمة sha256 لكل ملف وبصمة محتوى الشركة",
        "  اقرأني.txt       الملف ده",
        "",
        "الملف ده فيه بيانات شركة واحدة. مفيش فيه أي صف ولا صورة ولا توقيع لشركة تانية،",
        "ومفيش فيه اشتراك ولا باقة (دي بتاعة المنصة، مش بتاعة الشركة).",
        "",
        "تنبيه خصوصية: الملف فيه بيانات عملاء الشركة وحسابات دخول فريقها،",
        "فاحفظه كملف سري ومتشاركوش مع حد بره الشركة.",
        "",
        "إزاي ترجّع النسخة:",
        "  من جوه البرنامج: ادخل بحساب صاحب الشركة ← البيانات ← النسخ الاحتياطية ← استرجاع.",
        "  (الاسترجاع بيكتب جوّه مساحة العمل اللي انت داخل بيها بس.)",
        "  من بره البرنامج (تنصيبة نضيفة أو سيرفر جديد):",
        "     python3 restore-backup.py \"مسار النسخة.zip\"",
        "     ولو مجلد البيانات في مكان تاني: --data-dir ~/data",
        "",
        "لو الملف ناقص أو اتغير أي بايت أو أي صف فيه، الاسترجاع بيرفضه ويقول السبب،",
        "وبيانات الجهاز بتفضل زي ما هي.",
        "",
    ]) + "\n").encode("utf-8")


def make_tenant_backup(conn, db_path, workspace_id, build="", photo_dir=None,
                       signature_dir=None, keep=TENANT_KEEP, max_bytes=TENANT_MAX_BYTES,
                       folder=None):
    """نسخة كاملة لشركة واحدة: صفوفها في كل الجداول + صورها + توقيعاتها في زيب واحد.

    بيرجّع (path, err). الزيب نفسه مصفّى: مش جواه أي صف لشركة تانية.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        return None, "قاعدة البيانات مش موجودة."
    photo_dir = Path(photo_dir or pro_features.PHOTO_DIR)
    signature_dir = Path(signature_dir or pro_features.SIGNATURE_DIR)
    row = conn.execute("SELECT name FROM workspaces WHERE id=?", (int(workspace_id),)).fetchone()
    if not row:
        return None, "مساحة العمل مش موجودة."
    name = str(row[0] or "")
    uid = workspace_uid(conn, workspace_id)
    tables = tenant_tables(conn)
    photos, signatures = _tenant_files(conn, workspace_id, photo_dir, signature_dir)
    work = Path(tempfile.mkdtemp(prefix="maintpro-tenant-backup-"))
    try:
        snapshot = work / TENANT_DB
        try:
            pro_features._db_snapshot(db_path, snapshot)
        except Exception as exc:
            return None, "فشل النسخ: %s" % exc
        try:
            _filter_snapshot(snapshot, int(workspace_id), tables)
        except Exception as exc:
            return None, "فشل تجهيز نسخة الشركة: %s" % exc
        problem = _snapshot_problem(snapshot, int(workspace_id), tables)
        if problem:
            return None, problem
        counts = {}
        check = sqlite3.connect(str(snapshot))
        try:
            for table in tables:
                counts[table] = int(check.execute(
                    "SELECT COUNT(*) FROM %s WHERE tenant_id=?" % table,
                    (int(workspace_id),)).fetchone()[0])
            digest = tenant_digest(check, int(workspace_id), tables)
        finally:
            check.close()
        created = pro_features.now()
        total_rows = sum(counts.values())
        readme = _tenant_readme(name, build, created, uid, len(photos), len(signatures),
                                total_rows)
        entries = [{"path": TENANT_DB, "size": snapshot.stat().st_size,
                    "sha256": pro_features._sha256_file(snapshot)},
                   {"path": TENANT_README, "size": len(readme),
                    "sha256": hashlib.sha256(readme).hexdigest()}]
        for base, path in photos:
            entries.append({"path": "%s/%s" % (TENANT_PHOTOS, base),
                            "size": path.stat().st_size,
                            "sha256": pro_features._sha256_file(path)})
        for _report_id, base, path in signatures:
            entries.append({"path": "%s/%s" % (TENANT_SIGNATURES, base),
                            "size": path.stat().st_size,
                            "sha256": pro_features._sha256_file(path)})
        manifest = {"format": TENANT_FORMAT,
                    "scope": TENANT_SCOPE,
                    "build": build or "",
                    "created_at": created,
                    "tenant": {"id": int(workspace_id), "uid": uid, "name": name},
                    "database": {"path": TENANT_DB, "size": snapshot.stat().st_size,
                                 "sha256": entries[0]["sha256"]},
                    "counts": {"rows": counts, "total_rows": total_rows,
                               "visit_photos": len(photos),
                               "signatures": len(signatures)},
                    "tenant_digest": digest,
                    "files": entries}
        target_dir = Path(folder) if folder else tenant_dir(uid)
        dest = backup_name(target_dir)
        try:
            with zipfile.ZipFile(str(dest), "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(TENANT_MANIFEST,
                                 json.dumps(manifest, ensure_ascii=False, indent=1))
                archive.writestr(TENANT_README, readme)
                archive.write(str(snapshot), TENANT_DB)
                for base, path in photos:
                    archive.write(str(path), "%s/%s" % (TENANT_PHOTOS, base))
                for _report_id, base, path in signatures:
                    archive.write(str(path), "%s/%s" % (TENANT_SIGNATURES, base))
            with zipfile.ZipFile(str(dest)) as archive:
                if archive.testzip() is not None:
                    raise TenantBackupError("الزيب اتكتب ناقص")
        except Exception as exc:
            try:
                dest.unlink()
            except OSError:
                pass
            return None, "فشل النسخ: %s" % exc
        prune_tenant_backups(target_dir, keep=keep, max_bytes=max_bytes, protect=dest)
        return dest, None
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def prune_tenant_backups(folder, keep=TENANT_KEEP, max_bytes=TENANT_MAX_BYTES, protect=None):
    """الاحتفاظ: ٧ نسخ و٣٠٠ ميجا للشركة، والأقدم بيتشال الأول. الأحدث عمره ما بيتشال."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("*.zip"), key=lambda path: path.name)
    keep_one = Path(protect) if protect is not None else None
    removed = []
    while len(files) > max(1, int(keep)):
        if keep_one is not None and files[0] == keep_one:
            break
        oldest = files.pop(0)
        try:
            oldest.unlink()
            removed.append(oldest.name)
        except OSError:
            pass
    total = sum(path.stat().st_size for path in files if path.exists())
    while len(files) > 1 and total > int(max_bytes):
        if keep_one is not None and files[0] == keep_one:
            break
        oldest = files.pop(0)
        size = oldest.stat().st_size if oldest.exists() else 0
        try:
            oldest.unlink()
            removed.append(oldest.name)
            total -= size
        except OSError:
            pass
    return removed


def list_tenant_backups(conn, workspace_id):
    """قائمة نسخ الشركة + إجمالي المساحة اللي واخداها على القرص."""
    uid = workspace_uid(conn, workspace_id)
    folder = tenant_dir(uid, create=False)
    items = []
    total = 0
    for path in folder.glob("*.zip") if folder.is_dir() else []:
        try:
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        item = {"name": path.name, "size": stat.st_size, "kind": "tenant",
                "photos": 0, "signatures": 0, "rows": 0, "build": "", "tenant": "",
                "at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")}
        try:
            with zipfile.ZipFile(str(path)) as archive:
                manifest = json.loads(archive.read(TENANT_MANIFEST).decode("utf-8"))
            counts = manifest.get("counts") or {}
            item["photos"] = int(counts.get("visit_photos") or 0)
            item["signatures"] = int(counts.get("signatures") or 0)
            item["rows"] = int(counts.get("total_rows") or 0)
            item["build"] = str(manifest.get("build") or "")
            item["tenant"] = str((manifest.get("tenant") or {}).get("name") or "")
        except Exception:
            item["kind"] = "damaged"
        items.append(item)
    items.sort(key=lambda row: row["name"], reverse=True)
    safety = folder / TENANT_SAFETY
    safety_bytes = 0
    if safety.is_dir():
        for path in safety.glob("*.zip"):
            try:
                safety_bytes += path.stat().st_size
            except OSError:
                pass
    return {"items": items, "count": len(items), "total_bytes": total,
            "total_mb": round(total / 1048576.0, 2), "safety_bytes": safety_bytes,
            "keep": TENANT_KEEP, "max_bytes": TENANT_MAX_BYTES,
            "max_mb": int(TENANT_MAX_BYTES // (1024 * 1024)),
            "uid": uid}


# ---------------- فحص النسخة قبل أي كتابة ----------------
def _read_manifest(archive):
    try:
        raw = archive.read(TENANT_MANIFEST)
    except KeyError:
        raise TenantBackupError("الملف ده مش نسخة كاملة — جوّاه مفيش manifest.json.")
    except Exception:
        raise TenantBackupError("ملف البيان اللي جوه النسخة تالف.")
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        raise TenantBackupError("ملف البيان اللي جوه النسخة تالف.")


def verify_tenant_zip(source, work):
    """يفك الزيب ويتأكد إنه نسخة شركة واحدة سليمة ومش متعدلة، ويرجّع البيان."""
    try:
        archive = zipfile.ZipFile(str(source))
    except zipfile.BadZipFile:
        raise TenantBackupError("النسخة تالفة — مش ملف زيب سليم.")
    with archive:
        names = archive.namelist()
        for name in names:
            pure = Path(name)
            if pure.is_absolute() or ".." in pure.parts:
                raise TenantBackupError("النسخة فيها مسار غريب: %s" % name)
        manifest = _read_manifest(archive)
        if str(manifest.get("scope") or "system") != TENANT_SCOPE:
            raise TenantBackupError(
                "الملف ده نسخة كاملة للمنظومة (كل الشركات) مش نسخة شركة واحدة — "
                "مينفعش يترجع من شاشة الشركة. النسخة الكاملة بتترجع من شاشة مسؤول المنصة.")
        if str(manifest.get("format") or "") != TENANT_FORMAT:
            raise TenantBackupError("صيغة النسخة مش معروفة (%s)."
                                    % (manifest.get("format") or "؟"))
        entries = manifest.get("files") or []
        if not entries:
            raise TenantBackupError("النسخة ناقصة: البيان مفيهوش قائمة ملفات.")
        missing = [str(entry.get("path")) for entry in entries
                   if str(entry.get("path")) not in names]
        if missing:
            raise TenantBackupError("النسخة ناقصة: %s ملف مش موجود (%s)."
                                    % (len(missing), ", ".join(missing[:3])))
        archive.extractall(str(work), members=names)
    damaged = []
    for entry in entries:
        target = Path(work) / str(entry.get("path"))
        if not target.is_file():
            damaged.append(str(entry.get("path")))
            continue
        if (target.stat().st_size != int(entry.get("size") or -1)
                or pro_features._sha256_file(target) != str(entry.get("sha256") or "")):
            damaged.append(str(entry.get("path")))
    if damaged:
        raise TenantBackupError("النسخة ناقصة أو متغيرة: %s ملف مش مطابق (%s)."
                                % (len(damaged), ", ".join(damaged[:3])))
    db_file = Path(work) / TENANT_DB
    if not db_file.is_file():
        raise TenantBackupError("النسخة مفيهاش قاعدة بيانات.")
    tenant = manifest.get("tenant") or {}
    try:
        tenant_id = int(tenant.get("id") or 0)
    except (TypeError, ValueError):
        tenant_id = 0
    if tenant_id <= 0:
        raise TenantBackupError("البيان مفيهوش رقم الشركة.")
    try:
        conn = sqlite3.connect(str(db_file))
    except sqlite3.DatabaseError:
        raise TenantBackupError("قاعدة البيانات اللي جوه النسخة مش بتتفتح.")
    try:
        state = conn.execute("PRAGMA integrity_check").fetchone()
        if not state or state[0] != "ok":
            raise TenantBackupError("قاعدة البيانات اللي جوه النسخة تالفة.")
        tables = tenant_tables(conn)
        if len(tables) < 5:
            raise TenantBackupError("قاعدة البيانات اللي جوه النسخة مش سكيما MaintPro.")
        for table in tables:
            extra = conn.execute("SELECT COUNT(*) FROM %s WHERE COALESCE(tenant_id,-1)<>?"
                                 % table, (tenant_id,)).fetchone()[0]
            if extra:
                raise TenantBackupError("النسخة فيها %d صف مش بتاع شركة واحدة (في %s) — "
                                        "مرفوضة، والبيانات اللي على الجهاز زي ما هي."
                                        % (extra, table))
        spaces = [int(row[0]) for row in conn.execute("SELECT id FROM workspaces")]
        if spaces != [tenant_id]:
            raise TenantBackupError("النسخة فيها أكتر من شركة أو رقم شركة مش مطابق للبيان — "
                                    "مرفوضة، وده مش نسخة شركة واحدة.")
        expected = (manifest.get("counts") or {}).get("rows") or {}
        for table, count in expected.items():
            if table not in tables:
                continue
            actual = conn.execute("SELECT COUNT(*) FROM %s WHERE tenant_id=?" % table,
                                  (tenant_id,)).fetchone()[0]
            if int(actual) != int(count or 0):
                raise TenantBackupError("النسخة متغيرة: عدد صفوف %s في الملف %s "
                                        "ومكتوب في البيان %s." % (table, actual, count))
        digest = tenant_digest(conn, tenant_id, tables)
    finally:
        conn.close()
    if digest != str(manifest.get("tenant_digest") or ""):
        raise TenantBackupError("النسخة اتعدّلت بعد ما اتعملت (بصمة المحتوى مش مطابقة) — "
                                "مرفوضة، والبيانات اللي على الجهاز زي ما هي.")
    return manifest


# ---------------- الاسترجاع ----------------
def _has_tenant_data(conn, tables, workspace_id):
    if conn.execute("SELECT 1 FROM workspace_members WHERE workspace_id=? LIMIT 1",
                    (int(workspace_id),)).fetchone():
        return True
    for table in tables:
        if conn.execute("SELECT 1 FROM %s WHERE COALESCE(tenant_id,-1)=? LIMIT 1" % table,
                        (int(workspace_id),)).fetchone():
            return True
    return False


def _empty_workspace(conn, tables):
    for (workspace_id,) in conn.execute("SELECT id FROM workspaces ORDER BY id").fetchall():
        if _has_tenant_data(conn, tables, int(workspace_id)):
            continue
        return int(workspace_id)
    return None


def _resolve_target(conn, tables, uid, name, workspace_id, allow_create):
    """مساحة الكتابة: مساحة الجلسة لو الاسترجاع من الشاشة، وإلا مساحة بنفس الـuid أو جديدة."""
    if workspace_id is not None:
        row = conn.execute("SELECT id, COALESCE(tenant_uid,'') FROM workspaces WHERE id=?",
                           (int(workspace_id),)).fetchone()
        if not row:
            raise TenantBackupError("مساحة العمل مش موجودة.")
        return int(row[0]), False, str(row[1])
    if uid:
        row = conn.execute("SELECT id, tenant_uid FROM workspaces "
                           "WHERE COALESCE(tenant_uid,'')=?", (uid,)).fetchone()
        if row:
            return int(row[0]), False, str(row[1])
    if not allow_create:
        raise TenantBackupError("مفيش مساحة عمل مطابقة على التنصيبة دي.")
    new_uid = uid or uuid.uuid4().hex
    empty = _empty_workspace(conn, tables)
    if empty is not None:
        conn.execute("UPDATE workspaces SET tenant_uid=? WHERE id=?", (new_uid, int(empty)))
        return int(empty), True, new_uid
    cur = conn.execute("INSERT INTO workspaces(name,created_at,tenant_uid) VALUES(?,?,?)",
                       (name or "شركة مسترجعة", pro_features.now(), new_uid))
    return int(cur.lastrowid), True, new_uid


def _plan_ids(conn, src, tenant_id, target_id, tables):
    """أرقام الصفوف: اللي محجوز لشركة تانية بياخد رقم جديد، والباقي بيفضل بيه."""
    mapping = {}
    for table in _insert_order(tables):
        columns = [name for name in _columns(src, table) if name in _columns(conn, table)]
        if "id" not in columns:
            mapping[table] = {}
            continue
        taken = {int(row[0]) for row in conn.execute(
            "SELECT id FROM %s WHERE COALESCE(tenant_id,-1)<>?" % table,
            (int(target_id),)).fetchall()}
        nxt = (max(taken) + 1) if taken else 1
        table_map = {}
        for (old,) in src.execute("SELECT id FROM %s WHERE tenant_id=? ORDER BY id" % table,
                                  (int(tenant_id),)).fetchall():
            old = int(old)
            if old in taken:
                while nxt in taken:
                    nxt += 1
                new = nxt
                nxt += 1
            else:
                new = old
            taken.add(new)
            table_map[old] = new
        mapping[table] = table_map
    return mapping


def _member_plan(conn, src, tenant_id, target_id):
    """خطة حسابات الدخول: نفس الرقم بيكمّل بنفس رقم المستخدم (الجلسة تفضل شغالة)،
    والرقم المحجوز لشركة تانية بياخد رقم جديد، ورقم متكرر في شركة تانية مبيترجعش."""
    columns = [name for name in _columns(src, "workspace_members")
               if name in _columns(conn, "workspace_members")]
    if not columns:
        return {}, [], set()
    rows = src.execute("SELECT %s FROM workspace_members WHERE workspace_id=? ORDER BY id"
                       % ",".join(columns), (int(tenant_id),)).fetchall()
    existing = {}
    for member_id, phone, user_id in conn.execute(
            "SELECT id, COALESCE(phone,''), telegram_user_id FROM workspace_members "
            "WHERE workspace_id=?", (int(target_id),)).fetchall():
        if phone:
            existing[str(phone)] = (int(member_id), int(user_id))
    taken = {int(row[0]) for row in conn.execute(
        "SELECT telegram_user_id FROM workspace_members WHERE workspace_id<>?",
        (int(target_id),))}
    taken |= {int(row[0]) for row in conn.execute(
        "SELECT telegram_user_id FROM platform_admins").fetchall()}
    lowest = min([value for value in taken if value < 0], default=0) - 1
    plan = []
    mapping = {}
    keep_phones = set()
    for row in rows:
        values = dict(zip(columns, row))
        phone = str(values.get("phone") or "")
        old_id = int(values["telegram_user_id"])
        if phone:
            keep_phones.add(phone)
        if phone and phone in existing:
            member_id, user_id = existing[phone]
            mapping[old_id] = user_id
            plan.append(("update", member_id, values))
            continue
        if phone and conn.execute("SELECT 1 FROM workspace_members WHERE phone=? "
                                  "AND workspace_id<>? LIMIT 1",
                                  (phone, int(target_id))).fetchone():
            plan.append(("skip", None, values))
            continue
        if old_id in taken:
            while lowest in taken:
                lowest -= 1
            new_id = lowest
            lowest -= 1
        else:
            new_id = old_id
        taken.add(new_id)
        mapping[old_id] = new_id
        plan.append(("insert", new_id, values))
    return mapping, plan, keep_phones

def _others_digest(conn, tables, target_id):
    """بصمة بيانات كل الشركات التانية — بتتقارن قبل وبعد عشان نثبت إنها متلمستش."""
    digest = hashlib.sha256()
    for table in sorted(tables):
        rows = conn.execute("SELECT * FROM %s WHERE COALESCE(tenant_id,-1)<>? ORDER BY rowid"
                            % table, (int(target_id),)).fetchall()
        digest.update(("%s|%d\n" % (table, len(rows))).encode())
        for row in rows:
            digest.update(json.dumps([_canon(cell) for cell in row],
                                     ensure_ascii=False).encode("utf-8"))
            digest.update(b"\n")
    for table, key in (("workspaces", "id"), ("workspace_members", "workspace_id")):
        if not _columns(conn, table):
            continue
        rows = conn.execute("SELECT * FROM %s WHERE %s<>? ORDER BY rowid" % (table, key),
                            (int(target_id),)).fetchall()
        digest.update(("%s|%d\n" % (table, len(rows))).encode())
        for row in rows:
            digest.update(json.dumps([_canon(cell) for cell in row],
                                     ensure_ascii=False).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _prepare_files(src, tenant_id, mapping, work, photo_dir, signature_dir, old_photo_files):
    """بيكتب صور الشركة وتوقيعاتها على القرص بأسماء متعارضة مع حد تاني."""
    photo_names = {}
    written = []
    reports = mapping.get("maintenance_reports", {})
    for old_report, filename in src.execute(
            "SELECT id, filename FROM visit_photos WHERE tenant_id=? ORDER BY id",
            (int(tenant_id),)).fetchall():
        base = Path(str(filename or "")).name
        source_file = Path(work) / TENANT_PHOTOS / base
        if not base or not source_file.is_file():
            continue
        new_report = reports.get(int(old_report), int(old_report))
        target = Path(photo_dir) / base
        if target.exists() and base not in old_photo_files:
            base_new = "r%s-%s%s" % (new_report, uuid.uuid4().hex[:8], target.suffix or ".jpg")
            target = Path(photo_dir) / base_new
        else:
            base_new = base
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source_file.read_bytes())
        written.append(target)
        photo_names[str(filename)] = base_new
    signature_paths = {}
    for old_report, stored in src.execute(
            "SELECT id, COALESCE(signature_path,'') FROM maintenance_reports "
            "WHERE tenant_id=? AND COALESCE(signature_path,'')<>''",
            (int(tenant_id),)).fetchall():
        base = Path(str(stored)).name
        source_file = Path(work) / TENANT_SIGNATURES / base
        if not source_file.is_file():
            continue
        new_report = reports.get(int(old_report), int(old_report))
        target = Path(signature_dir) / ("report_%d.png" % int(new_report))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source_file.read_bytes())
        written.append(target)
        signature_paths[int(old_report)] = str(target)
    return photo_names, written, signature_paths


def _write_workspace(conn, src, tenant_id, target_id, created):
    """بيانات الشركة في صف المساحة. الباقة والاشتراك بيتطبقوا بس لما المساحة تكون جديدة."""
    columns = [name for name in _columns(src, "workspaces") if name in _columns(conn, "workspaces")]
    row = src.execute("SELECT %s FROM workspaces WHERE id=?" % ",".join(columns),
                      (int(tenant_id),)).fetchone()
    if not row:
        raise TenantBackupError("النسخة مفيهاش صف الشركة.")
    values = dict(zip(columns, row))
    fields = [name for name in ("name", "tax_id", "address", "company_phone", "vat_rate",
                                "inv_prefix", "inv_seq", "quote_prefix", "quote_seq")
              if name in values]
    if created:
        fields += [name for name in ("plan", "paid_until", "quote_limit", "created_at")
                   if name in values]
    if not fields:
        return
    conn.execute("UPDATE workspaces SET %s WHERE id=?" % ",".join("%s=?" % name for name in fields),
                 [values[name] for name in fields] + [int(target_id)])


def _insert_rows(conn, src, table, tenant_id, target_id, mapping, member_map,
                 photo_names, signature_paths):
    columns = [name for name in _columns(src, table) if name in _columns(conn, table)]
    if not columns:
        return 0
    rows = src.execute("SELECT %s FROM %s WHERE tenant_id=? ORDER BY rowid"
                       % (",".join(columns), table), (int(tenant_id),)).fetchall()
    written = 0
    for row in rows:
        values = dict(zip(columns, row))
        old_id = int(values["id"]) if values.get("id") is not None else None
        values["tenant_id"] = int(target_id)
        if old_id is not None and table in mapping:
            values["id"] = mapping[table].get(old_id, old_id)
        for column, parent in FK_PARENTS.get(table, {}).items():
            if column in values and values[column] is not None:
                values[column] = mapping.get(parent, {}).get(int(values[column]), values[column])
        if table == "share_links" and values.get("entity_id") is not None:
            parent = ("invoices" if str(values.get("kind")) == "invoice"
                      else "quote_headers" if str(values.get("kind")) == "quote" else "")
            if parent:
                values["entity_id"] = mapping.get(parent, {}).get(int(values["entity_id"]),
                                                                 values["entity_id"])
        if table == "audit_log":
            entity = str(values.get("entity") or "")
            if values.get("entity_id") is not None and entity in mapping:
                values["entity_id"] = mapping[entity].get(int(values["entity_id"]),
                                                          values["entity_id"])
            if values.get("actor_id") is not None:
                values["actor_id"] = member_map.get(int(values["actor_id"]),
                                                    values["actor_id"])
        if table == "notify_queue" and values.get("user_id") is not None:
            values["user_id"] = member_map.get(int(values["user_id"]), values["user_id"])
        if table == "visit_photos" and values.get("filename"):
            values["filename"] = photo_names.get(str(values["filename"]), values["filename"])
        if table == "maintenance_reports" and old_id is not None:
            if old_id in signature_paths:
                values["signature_path"] = signature_paths[old_id]
            elif values.get("signature_path"):
                values["signature_path"] = ""
        names = list(values.keys())
        conn.execute("INSERT INTO %s(%s) VALUES(%s)" % (table, ",".join(names),
                                                       ",".join("?" * len(names))),
                     [values[name] for name in names])
        written += 1
    return written


def _write_members(conn, plan, keep_phones, target_id):
    """بينفّذ خطة الحسابات: اللي مش في النسخة بيتشال (موظف اتضاف بعد النسخة)."""
    for member_id, phone, _user_id in conn.execute(
            "SELECT id, COALESCE(phone,''), telegram_user_id FROM workspace_members "
            "WHERE workspace_id=?", (int(target_id),)).fetchall():
        if str(phone or "") in keep_phones:
            continue
        conn.execute("DELETE FROM workspace_members WHERE id=?", (int(member_id),))
    added = updated = skipped = 0
    for action, target, values in plan:
        if action == "skip":
            skipped += 1
            continue
        fields = [name for name in ("role", "joined_at", "name", "phone", "password_hash",
                                    "status") if name in values]
        if action == "update":
            conn.execute("UPDATE workspace_members SET %s WHERE id=?"
                         % ",".join("%s=?" % name for name in fields),
                         [values[name] for name in fields] + [int(target)])
            updated += 1
            continue
        record = dict(values)
        record["workspace_id"] = int(target_id)
        record["telegram_user_id"] = int(target)
        record.pop("id", None)
        names = list(record.keys())
        conn.execute("INSERT INTO workspace_members(%s) VALUES(%s)"
                     % (",".join(names), ",".join("?" * len(names))),
                     [record[name] for name in names])
        added += 1
    return added, updated, skipped

def _apply_tenant(db_path, src, manifest, workspace_id, photo_dir, signature_dir,
                  allow_create, work):
    tenant = manifest.get("tenant") or {}
    tenant_id = int(tenant.get("id") or 0)
    uid = str(tenant.get("uid") or "")
    name = str(tenant.get("name") or "")
    fresh_file = not Path(db_path).is_file()
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        ensure_tenant_uids(conn)
        tables = tenant_tables(conn)
        if len(tables) < 5:
            conn.close()
            if fresh_file:
                try:
                    Path(db_path).unlink()
                except OSError:
                    pass
            return None, ("قاعدة البيانات دي مش سكيما MaintPro — شغّل البرنامج مرة "
                          "عشان يعمل الجداول، أو استخدم --data-dir على تنصيبة فيها البرنامج."), None
        target_id, created, target_uid = _resolve_target(conn, tables, uid, name,
                                                         workspace_id, allow_create)
        conn.commit()
        safety = None
        if _has_tenant_data(conn, tables, target_id):
            safety, err = make_tenant_backup(
                conn, db_path, target_id, build=str(manifest.get("build") or ""),
                photo_dir=photo_dir, signature_dir=signature_dir,
                keep=TENANT_SAFETY_KEEP, folder=safety_dir(target_uid))
            if err:
                return None, "مش قادر أعمل نسخة أمان قبل الاسترجاع: %s" % err, None
        mapping = _plan_ids(conn, src, tenant_id, target_id, tables)
        member_map, member_plan, keep_phones = _member_plan(conn, src, tenant_id,
                                                            target_id)
        old_photos, _old_signatures = _tenant_files(conn, target_id, photo_dir, signature_dir)
        old_photo_files = {base for base, _path in old_photos}
        photo_names, written, signature_paths = _prepare_files(
            src, tenant_id, mapping, work, photo_dir, signature_dir, old_photo_files)
        others_before = _others_digest(conn, tables, target_id)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in reversed(_insert_order(tables)):
                conn.execute("DELETE FROM %s WHERE tenant_id=?" % table, (int(target_id),))
            _write_workspace(conn, src, tenant_id, target_id, created)
            rows = 0
            for table in _insert_order(tables):
                rows += _insert_rows(conn, src, table, tenant_id, target_id, mapping,
                                     member_map, photo_names, signature_paths)
            members_added, members_updated, members_skipped = _write_members(
                conn, member_plan, keep_phones, target_id)
            if _others_digest(conn, tables, target_id) != others_before:
                raise TenantBackupError("الاسترجاع كان هيلمس بيانات شركة تانية — اتلغى، "
                                        "والبيانات زي ما هي.")
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            for path in written:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
        kept = set(photo_names.values())
        for base, path in old_photos:
            if base in kept:
                continue
            try:
                path.unlink()
            except OSError:
                pass
        counts = manifest.get("counts") or {}
        warning = OTHER_INSTALL_WARNING if (uid and target_uid and uid != target_uid) else ""
        if members_skipped:
            warning = (warning + " " if warning else "") + (
                "%d حساب مبيرجعش لأن رقم موبايله مستخدم في شركة تانية على الجهاز ده."
                % members_skipped)
        return safety, None, {"kind": "tenant", "tenant": name, "tenant_id": target_id,
                              "tenant_uid": target_uid, "created_workspace": bool(created),
                              "rows": rows, "photos": len(photo_names),
                              "signatures": len(signature_paths),
                              "members": members_added + members_updated,
                              "members_skipped": members_skipped,
                              "build": str(manifest.get("build") or ""),
                              "backup_rows": int(counts.get("total_rows") or 0),
                              "warning": warning}
    finally:
        conn.close()


def restore_tenant(db_path, source, workspace_id=None, photo_dir=None, signature_dir=None,
                   allow_create=True):
    """استرجاع نسخة شركة واحدة جوّه مساحة واحدة بس. بيرجّع (safety, err, info).

    workspace_id = مساحة الجلسة (من الشاشة). None = سكربت الاسترجاع: مساحة بنفس
    الـuid أو مساحة جديدة على تنصيبة نضيفة.
    """
    db_path = Path(db_path)
    source = Path(source)
    if not source.is_file():
        return None, "النسخة مش موجودة.", None
    photo_dir = Path(photo_dir or pro_features.PHOTO_DIR)
    signature_dir = Path(signature_dir or pro_features.SIGNATURE_DIR)
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    work = Path(tempfile.mkdtemp(prefix=".maintpro-tenant-restore-", dir=str(db_path.parent)))
    try:
        try:
            manifest = verify_tenant_zip(source, work)
        except TenantBackupError as exc:
            return None, str(exc), None
        src = sqlite3.connect(str(work / TENANT_DB))
        try:
            return _apply_tenant(db_path, src, manifest, workspace_id, photo_dir,
                                 signature_dir, allow_create, work)
        except TenantBackupError as exc:
            return None, str(exc), None
        except Exception as exc:
            return None, "فشل الاسترجاع: %s" % exc, None
        finally:
            src.close()
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def restore_tenant_backup(db_path, workspace_id, name, photo_dir=None, signature_dir=None):
    """استرجاع نسخة من مجلد نسخ الشركة بالاسم اللي المستخدم شايفه في القائمة."""
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        uid = workspace_uid(conn, workspace_id)
    finally:
        conn.close()
    source = tenant_dir(uid) / Path(str(name or "")).name
    if not source.is_file():
        return None, "النسخة مش موجودة.", None
    return restore_tenant(db_path, source, workspace_id=workspace_id,
                          photo_dir=photo_dir, signature_dir=signature_dir)
