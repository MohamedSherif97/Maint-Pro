import sqlite3
import sys
import uuid
import base64
import secrets
import hashlib
import os
import csv
import re
import json
import asyncio
import time
import traceback
import urllib.request
import urllib.error
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from io import BytesIO
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

# مكتبة تلجرام اختيارية: الواجهة (api_server.py) بتشتغل من غيرها خالص.
# لو مش متسطّبة، البوت مش هيشتغل لكن كل الدوال التانية (قاعدة البيانات، العقود، الـPDF...) بتشتغل عادي.
try:
    from telegram import Update, ReplyKeyboardMarkup
    from telegram.ext import (
        ApplicationBuilder, CommandHandler, MessageHandler,
        ConversationHandler, ContextTypes, filters
    )
    from telegram.request import HTTPXRequest
    TELEGRAM_AVAILABLE = True
except Exception:  # ImportError أو أي اختلاف إصدار
    TELEGRAM_AVAILABLE = False

    class _TelegramStub(object):
        def __init__(self, *args, **kwargs):
            pass

        def __getattr__(self, name):
            return _TelegramStub()

        def __call__(self, *args, **kwargs):
            return _TelegramStub()

    Update = _TelegramStub
    ReplyKeyboardMarkup = _TelegramStub
    ApplicationBuilder = _TelegramStub
    CommandHandler = _TelegramStub
    MessageHandler = _TelegramStub
    HTTPXRequest = _TelegramStub
    filters = _TelegramStub()

    class _ConversationHandlerStub(object):
        END = -1

    ConversationHandler = _ConversationHandlerStub

    class _ContextTypesStub(object):
        DEFAULT_TYPE = object

    ContextTypes = _ContextTypesStub
import tempfile
try:
    import pro as pro_features
except Exception:
    pro_features = None
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image as RLImage, KeepTogether

PDF_NAVY = "#1F3A5F"


def _pdf_value(value, fallback=None):
    """Never print an empty cell: show a clear placeholder instead."""
    if fallback is None:
        fallback = "Not recorded" if _PDF_LANG.get() == "en" else "غير مسجل"
    if value is None:
        return fallback
    text = str(value).strip()
    if not text or text.lower() in ("none", "null"):
        return fallback
    return text


def _header_style():
    return ParagraphStyle("MaintProHeaderCell", parent=getSampleStyleSheet()["BodyText"],
                          fontName="Helvetica-Bold", fontSize=9.5, leading=12,
                          alignment=TA_RIGHT, textColor=colors.white)


def _total_style():
    return ParagraphStyle("MaintProTotal", parent=getSampleStyleSheet()["Heading2"],
                          fontName="Helvetica-Bold", fontSize=13, leading=17,
                          alignment=TA_RIGHT, textColor=colors.HexColor(PDF_NAVY))

BUILD = "2026-12-12.131"
# رقم سكيما القاعدة. بيتزود مع أي تغيير في الجداول أو الأعمدة،
# والفرق بينه وبين اللي متسجل في schema_version هو اللي بيشغّل الترقية.
SCHEMA_VERSION = 2
PRE_UPGRADE_KEEP = 5
# متحطش أي توكن جوه الملف. لو محتاجه، حطه في متغير بيئة TELEGRAM_BOT_TOKEN على جهازك بس.
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")


def data_dir():
    """مجلد البيانات: قاعدة البيانات + النسخ الاحتياطية + الصور + التوقيعات.

    MAINTPRO_DATA_DIR لو متحدد، وإلا مجلد data جنب البرنامج.
    على أي استضافة حطه بره مجلد الويب: MAINTPRO_DATA_DIR=~/data
    """
    env = (os.getenv("MAINTPRO_DATA_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return Path(__file__).resolve().parent / "data"


DATA_DIR = data_dir()


def _default_db_path():
    """قاعدة البيانات: MAINTPRO_DB، وإلا data/maintpro.db.

    تنصيبة قديمة عندها maintpro.db جنب البرنامج بتفضل على ملفها زي ما هو
    (مش بننقل بيانات حد من غير طلبه)، والسيرفر بيطبع المسار اللي شغال عليه.
    """
    env = (os.getenv("MAINTPRO_DB") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    legacy = Path(__file__).resolve().with_name("maintpro.db")
    if legacy.is_file() and not (DATA_DIR / "maintpro.db").is_file():
        return legacy
    return DATA_DIR / "maintpro.db"


DB_NAME = _default_db_path()
SIGNATURE_DIR = DATA_DIR / "signatures"
# ضع مفتاح Gemini API هنا على جهازك فقط، أو عرّفه كمتغير بيئة GEMINI_API_KEY.
# لا ترسل المفتاح في تيليجرام أو المحادثات.
def _read_gemini_key():
    """المفتاح: متغير البيئة، وإلا ملف gemini_key.txt جنب البرنامج، وإلا نص فاضي.

    الملف ده أسهل طريقة على الموبايل — بتعمل ملف نصي وتحط المفتاح جواه من غير
    ما تلمس الكود ولا تظبط متغيرات بيئة.
    """
    env = (os.getenv("GEMINI_API_KEY") or "").strip()
    if env:
        return env
    for folder in (DATA_DIR, Path(__file__).resolve().parent):
        try:
            path = folder / "gemini_key.txt"
            if path.is_file():
                return path.read_text(encoding="utf-8").strip()
        except Exception:
            continue
    return "ضع_مفتاح_Gemini_هنا"


GEMINI_API_KEY = _read_gemini_key()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")
CURRENT_TENANT = ContextVar("current_tenant", default=None)
_PDF_LANG = ContextVar("pdf_lang", default="ar")
ONBOARD_COMPANY = 90
LANGUAGE_CHOICE = 89

# حالات المحادثات
ADD_COMPANY, ADD_NAME, ADD_PHONE, ADD_ADDRESS = range(4)
EDIT_ID, EDIT_FIELD, EDIT_VALUE = range(10, 13)
QUOTE_CUSTOMER, QUOTE_DESC, QUOTE_QTY, QUOTE_PRICE, QUOTE_MORE = range(20, 25)
QUOTE_COST = 25
PHOTO_QTY, PHOTO_PRICE, PHOTO_CUSTOMER = range(80, 83)
PAY_INVOICE, PAY_AMOUNT = range(90, 92)
MAINT_SIGNATURE = 36
MAINT_CUSTOMER, MAINT_EQUIPMENT, MAINT_PROBLEM, MAINT_SOLUTION, MAINT_PARTS, MAINT_TECHNICIAN = range(30, 36)
MAINT_STOCK = 37
HISTORY_CUSTOMER = 40
QUOTE_HISTORY_CUSTOMER = 41
PROFILE_CUSTOMER = 42
EXPENSE_DESC, EXPENSE_AMOUNT, EXPENSE_CATEGORY = range(50, 53)
INVOICE_QUOTE = 53
SEARCH_CUSTOMER = 60
CONSULT_CUSTOMER, CONSULT_SERVICE, CONSULT_SITE, CONSULT_PROJECT, CONSULT_PROBLEM, CONSULT_URGENCY, CONSULT_BUDGET = range(70, 77)
CONTRACT_CUSTOMER, CONTRACT_SITE, CONTRACT_EQUIP, CONTRACT_FREQ, CONTRACT_DATE, CONTRACT_VALUE = range(100, 106)

AR_MENU = [
    ["📄 إنشاء عرض سعر"], ["➕ إضافة عميل", "👥 عرض العملاء"],
    ["🔎 البحث عن عميل"], ["✏️ تعديل بيانات عميل", "📁 ملف العميل"],
    ["🔧 تقرير صيانة", "🧰 قطع الغيار"], ["🧠 استشارة هندسية (نص أو صورة)"],
    ["🔁 العقود والصيانة الدورية"],
    ["📑 سجل الاستشارات"], ["📚 سجل الصيانة", "📋 سجل عروض الأسعار"],
    ["🧾 إصدار فاتورة", "💰 تسجيل تحصيل"], ["💸 تسجيل مصروف", "📌 المتأخرات والتحصيل"],
    ["📅 الملخص الأسبوعي", "📊 الأرباح والمبيعات"], ["📈 هوامش الربح", "📥 تصدير البيانات"],
    ["ℹ️ دليل الاستخدام والخصائص", "💳 الاشتراك والدفع"],
]
EN_MENU = [
    ["📄 Create Quotation"], ["➕ Add Customer", "👥 View Customers"],
    ["🔎 Search Customer"], ["✏️ Edit Customer", "📁 Customer Profile"],
    ["🔧 Maintenance Report"], ["🧠 AI Engineering Consultation"],
    ["📑 Consultation History"], ["📚 Maintenance History", "📋 Quotation History"],
    ["🧾 Create Invoice", "💸 Add Expense"], ["📊 Financial Dashboard", "📥 Export Data"],
    ["ℹ️ Help & User Guide"], ["🌐 Change Language"],
]

# Interface phrase dictionary. Dynamic customer/project values are preserved.
EN_PHRASES = {
"مفيش عملاء مسجلين.": "No customers registered yet.",
"أهلاً بيك في MaintPro ⚡": "Welcome to MaintPro ⚡",
"قبل ما تبدأ، تقدر تشوف دليل الاستخدام بكتابة /help.": "Before starting, type /help to view the user guide.",
"اكتب اسم شركتك لإنشاء مساحة العمل الخاصة بيك.": "Enter your company name to create your workspace.",
"لو موظف وعايز تنضم لشركة موجودة، استخدم /join CODE": "If you are an employee joining an existing company, use /join CODE.",
"تم إنشاء مساحة العمل (": "Workspace (", ") بنجاح 🎉": ") created successfully 🎉",
"أنت صاحب الحساب. استخدم /invite لدعوة موظف.": "You are the workspace owner. Use /invite to invite an employee.",
"اكتب /help لقراءة دليل الاستخدام.": "Type /help to read the user guide.",
"تم حفظ اللغة بنجاح.": "Language saved successfully.",
"تم اختيار ": "Selected ",
"تمت إضافة الصنف. إجمالي الصنف: ": "Item added. Line total: ",
" جنيه\n\nهل تريد إضافة صنف آخر؟ اكتب نعم أو لا.": " EGP\n\nWould you like to add another item? Type Yes or No.",
"الأمر ده متاح لصاحب مساحة العمل أو المدير فقط.": "This command is available to the workspace owner or an administrator only.",
"استخدم الأمر بالشكل ده: /join CODE": "Use this command in the following format: /join CODE",
"كود الدعوة غير صحيح أو منتهي أو مستخدم، أو حسابك منضم لمساحة عمل بالفعل.": "Invalid, expired, or already used invitation code, or your account has already joined a workspace.",
"تم إلغاء العملية.": "Operation cancelled.",
"اكتب ID العميل لإنشاء ملفه الشامل:": "Enter the customer ID to create their complete profile:",
"لا توجد تقارير صيانة مسجلة.": "No maintenance reports registered.",
"لا توجد عروض أسعار مسجلة.": "No quotations registered.",
"تم إلغاء عرض السعر.": "Quotation cancelled.",
"تم إلغاء العملية.": "Operation cancelled.",

"لا توجد عروض أسعار قابلة للتحويل لفواتير.": "There are no quotations available to convert into invoices.",
"اكتب رقم عرض السعر لتحويله لفاتورة:": "Enter the quotation ID to convert it into an invoice:",
"اكتب رقم عرض سعر صحيح:": "Please enter a valid quotation ID:",
"القائمة الرئيسية:": "Main menu:", "رجعناك للقائمة الرئيسية.": "Back to the main menu.",
"اكتب وصف المصروف (مثال: شراء كابل 4 مم):": "Enter the expense description (e.g. purchasing a 4 mm cable):",
"الوصف مطلوب:": "Description is required:", "اكتب قيمة المصروف بالجنيه:": "Enter the expense amount:",
"اكتب مبلغ صحيح أكبر من صفر:": "Enter a valid amount greater than zero:",
"اكتب التصنيف (خامات / انتقالات / أجور / أخرى):": "Enter category (Materials / Transport / Wages / Other):",
"تم تسجيل المصروف رقم ": "Expense #", "جنيه": "EGP", "إجمالي الفواتير:": "Total invoices:",
"المبالغ المحصلة:": "Payments received:", "المصروفات المسجلة:": "Recorded expenses:",
"صافي التدفق النقدي:": "Net cash flow:", "فواتير غير مكتملة التحصيل:": "Unpaid invoices:",
"عروض أسعار لم تتحول لفواتير:": "Quotations not converted to invoices:", "عدد العملاء:": "Customers:",
"ملحوظة: صافي التدفق النقدي = التحصيلات المسجلة - المصروفات المسجلة، وليس صافي الربح المحاسبي.": "Note: Net cash flow = recorded receipts minus recorded expenses; it is not the same as accounting net profit.",
"📊 ملخص النشاط المالي": "📊 Financial Summary", "اكتب اسم شركة صحيح (حرفين على الأقل):": "Enter a valid company name (at least 2 characters):",
"تم إنشاء مساحة العمل (": "Workspace (", ") بنجاح 🎉": ") created successfully 🎉",
"أنت صاحب الحساب. استخدم /invite لدعوة موظف.": "You are the workspace owner. Use /invite to invite an employee.",
"اكتب /help لقراءة دليل الاستخدام.": "Type /help to read the user guide.",
"اكتب اسم الشركة:": "Enter the company name:", "اكتب اسم العميل:": "Enter the customer name:",
"اكتب رقم الهاتف:": "Enter the phone number:", "اكتب عنوان العميل:": "Enter the customer address:",
"تم حفظ العميل بنجاح ✅": "Customer saved successfully ✅", "تم الإلغاء.": "Cancelled.",
"اختار ID العميل:": "Select the customer ID:", "اكتب رقم ID صحيح:": "Enter a valid customer ID:",
"العميل غير موجود، حاول تاني:": "Customer not found. Please try again:",
"العميل غير موجود. اكتب ID صحيح:": "Customer not found. Enter a valid ID:",
"اختار البيان:": "Select the field to edit:", "1- الشركة": "1- Company", "2- الاسم": "2- Name", "3- الهاتف": "3- Phone", "4- العنوان": "4- Address",
"اختار رقم من 1 إلى 4:": "Choose a number from 1 to 4:", "اكتب القيمة الجديدة:": "Enter the new value:",
"القيمة لا يمكن أن تكون فارغة. اكتبها تاني:": "The value cannot be empty. Please try again:",
"تم تعديل بيانات العميل ✅": "Customer details updated ✅", "فشل التعديل.": "Update failed.",
"تم إلغاء التعديل.": "Edit cancelled.", "أضف عميل الأول.": "Please add a customer first.",
"اكتب وصف الصنف الأول:": "Enter the first item description:", "اكتب وصف الصنف التالي:": "Enter the next item description:",
"الوصف لا يمكن أن يكون فارغًا:": "Description cannot be empty:", "اكتب الكمية (رقم أكبر من صفر):": "Enter quantity (a number greater than zero):",
"الكمية غير صحيحة. اكتب رقم أكبر من صفر:": "Invalid quantity. Enter a number greater than zero:",
"اكتب سعر الوحدة بالجنيه:": "Enter the unit price:", "السعر غير صحيح. اكتب رقم أكبر من صفر:": "Invalid price. Enter a number greater than zero:",
"هل تريد إضافة صنف آخر؟ اكتب نعم أو لا.": "Would you like to add another item? Type Yes or No.",
"اكتب نعم لإضافة صنف أو لا لإنهاء العرض:": "Type Yes to add an item or No to finish the quotation:",
"لا توجد عروض أسعار لهذا العميل.": "No quotations found for this customer.",
"📋 سجل عروض الأسعار": "📋 Quotation History", "عدد العروض:": "Number of quotations:",
"عرض رقم ": "Quotation #", "التاريخ:": "Date:", "الإجمالي:": "Total:", "انتهى سجل عروض الأسعار.": "End of quotation history.",
"اكتب اسم المعدة:": "Enter the equipment name:", "اكتب وصف العطل:": "Describe the fault:",
"اكتب أعمال الإصلاح:": "Describe the repair work performed:", "اكتب قطع الغيار أو لا يوجد:": "Enter spare parts used, or type None:",
"اكتب اسم الفني أو المهندس:": "Enter the technician or engineer name:", "اكتب اسم الفني:": "Enter the technician name:",
"تم إلغاء تقرير الصيانة.": "Maintenance report cancelled.", "لا توجد تقارير صيانة لهذا العميل.": "No maintenance reports found for this customer.",
"انتهى السجل.": "End of history.", "المعدة:": "Equipment:", "العطل:": "Fault:", "الإصلاح:": "Repair:",
"قطع الغيار:": "Spare parts:", "المسؤول:": "Responsible:", "اكتب حرفين على الأقل للبحث:": "Enter at least 2 characters to search:",
"ملقتش عميل مطابق للبحث.": "No matching customer found.", "اكتب اسم الشركة أو اسم العميل أو رقم الهاتف أو جزء من العنوان:": "Enter a company name, customer name, phone number, or part of the address:",
"لازم تضيف العميل الأول من «إضافة عميل».": "Please add the customer first using “Add Customer”.",
"🧠 استشارة هندسية جديدة": "🧠 New Engineering Consultation", "حدد نوع الخدمة/التخصص (مثال: تصميم كهرباء، مراجعة لوحات، طاقة شمسية، تكييف، صيانة، حصر كميات، إشراف):": "Specify the service/specialty (e.g. electrical design, panel review, solar energy, HVAC, maintenance, quantity surveying, supervision):",
"اكتب نوع الخدمة بشكل أوضح:": "Please describe the service more clearly:", "اكتب موقع المشروع (المدينة/المنطقة، بدون بيانات حساسة غير ضرورية):": "Enter the project location (city/area; avoid unnecessary sensitive details):",
"اكتب موقع المشروع:": "Enter the project location:", "ما نوع المشروع؟ (مصنع، مبنى سكني، محل، محطة، مزرعة، غير ذلك):": "What is the project type? (Factory, residential building, shop, station, farm, other):",
"اكتب نوع المشروع:": "Enter the project type:", "اشرح المشكلة أو المطلوب بالتفصيل، واذكر أي قراءات أو بيانات متاحة. لا ترسل أسرارًا أو بيانات شخصية:": "Describe the problem or requirement in detail and include any available readings or data. Do not send secrets or personal information:",
"محتاج وصف أوضح (10 أحرف على الأقل):": "Please provide more detail (at least 10 characters):", "ما درجة الاستعجال؟ اكتب: عادي / خلال أسبوع / عاجل / حالة طوارئ": "How urgent is it? Type: Normal / Within a week / Urgent / Emergency",
"هل فيه ميزانية تقريبية؟ اكتب المبلغ بالجنيه أو (غير محددة):": "Is there an estimated budget? Enter the amount or type Not specified:",
"تم تسجيل الطلب. جاري إعداد تقرير فني مبدئي بالذكاء الاصطناعي... ⏳": "Request saved. Preparing a preliminary AI technical report... ⏳",
"تعذر تجهيز PDF (راجع ملف الخط العربي)، هبعت التقرير كنص.": "Could not generate the PDF. The report will be sent as text.",
"تم حفظ التقرير في سجل الاستشارات. راجعه هندسيًا قبل إرساله للعميل أو تنفيذ أي توصية.": "The report has been saved. Have a qualified engineer review it before sharing or implementing any recommendation.",
"اكتب رقم استشارة صحيح.": "Enter a valid consultation ID.", "رقم الاستشارة غير موجود في مساحة عملك.": "Consultation not found in your workspace.",
"مفتاح Gemini غير مضبوط. لم يتم إرسال أي طلب.": "Gemini API key is not configured. No request was sent.", "تم حفظ التقرير بنجاح. راجعه هندسيًا قبل اعتماده.": "Report saved successfully. Have it reviewed by an engineer before approval.",
"مفيش استشارات مسجلة حتى الآن.": "No consultations have been registered yet.", "اختار خدمة من القائمة أو اكتب /start لعرضها.": "Choose a service from the menu or type /start to display it.",
"لازم تنشئ مساحة عمل أو تنضم لشركة الأول. استخدم /start أو /join CODE": "You must create a workspace or join a company first. Use /start or /join CODE.",

"الاستخدام: /pay رقم_الفاتورة المبلغ": "Usage: /pay INVOICE_ID AMOUNT",
"رقم الفاتورة أو المبلغ غير صحيح.": "Invalid invoice ID or amount.",
"اكتب اسم الشركة:": "Enter the company name:", "اكتب اسم العميل:": "Enter the customer name:",
"اكتب رقم الهاتف:": "Enter the phone number:", "اكتب عنوان العميل:": "Enter the customer address:",
"اختار البيان:\n1- الشركة\n2- الاسم\n3- الهاتف\n4- العنوان": "Choose a field:\n1- Company\n2- Name\n3- Phone\n4- Address",
"العميل غير موجود، حاول تاني:": "Customer not found. Try again:", "اختار رقم من 1 إلى 4:": "Choose a number from 1 to 4:",
"القيمة لا يمكن أن تكون فارغة. اكتبها تاني:": "The value cannot be empty. Try again:",
"اكتب رقم عرض سعر صحيح:": "Enter a valid quotation ID:", "اكتب ID صحيح:": "Enter a valid ID:",
"اكتب رقم ID صحيح:": "Enter a valid ID number:", "العميل غير موجود:": "Customer not found:",
"اكتب وصف الصنف التالي:": "Enter the next item description:", "اكتب نعم لإضافة صنف أو لا لإنهاء العرض:": "Type Yes to add an item or No to finish the quotation:",
"اكتب اسم الفني:": "Enter the technician name:", "العميل غير موجود. حاول تاني:": "Customer not found. Try again:",
"العميل غير موجود في مساحة عملك. اكتب ID صحيح:": "Customer not found in your workspace. Enter a valid ID:",
"اكتب نوع الخدمة بشكل أوضح:": "Please describe the service more clearly:", "اكتب موقع المشروع:": "Enter the project location:",
"اكتب نوع المشروع:": "Enter the project type:", "محتاج وصف أوضح (10 أحرف على الأقل):": "Please provide more detail (at least 10 characters):",
"تعذر حفظ الاستشارة. راجع العميل وحاول مرة تانية.": "Could not save the consultation. Check the customer and try again.",
"الاستخدام: /consultation رقم_الاستشارة": "Usage: /consultation CONSULTATION_ID",
"الاستخدام: /retry_consultation رقم_الاستشارة\nمثال: /retry_consultation 1": "Usage: /retry_consultation CONSULTATION_ID\nExample: /retry_consultation 1",
"تعذر تجهيز PDF (راجع ملف الخط العربي)، هبعت التقرير كنص.": "Could not prepare the PDF. The report will be sent as text.",
"رقم الاستشارة غير موجود في مساحة عملك.": "Consultation not found in your workspace.",
"مفتاح Gemini غير مضبوط. لم يتم إرسال أي طلب.": "Gemini API key is not configured. No request was sent.",
"تعذر حفظ التقرير. راجع اتصال الإنترنت ومفتاح Gemini وحدود الاستخدام، ثم أعد المحاولة لاحقًا.": "Report generation failed. Check your internet connection, Gemini API key, and usage limits, then try again later.",
"تم تسجيل الطلب. جاري إعداد تقرير فني مبدئي بالذكاء الاصطناعي... ⏳": "Request saved. Preparing a preliminary AI technical report... ⏳",
"اكتب رقم استشارة صحيح.": "Enter a valid consultation ID.", "اكتب حرفين على الأقل للبحث:": "Enter at least 2 characters to search:",
"اكتب اسم الشركة أو اسم العميل أو رقم الهاتف أو جزء من العنوان:": "Enter a company name, customer name, phone number, or part of the address:",
"اختار خدمة من القائمة أو اكتب /start لعرضها.": "Choose a service from the menu or type /start to display it.",
"لازم تنشئ مساحة عمل أو تنضم لشركة الأول. استخدم /start أو /join CODE": "Create a workspace or join a company first. Use /start or /join CODE.",
"تم حفظ التقرير في سجل الاستشارات. راجعه هندسيًا قبل إرساله للعميل أو تنفيذ أي توصية.": "The report has been saved. Have a qualified engineer review it before sharing or implementing recommendations.",
"تم حفظ التقرير بنجاح. راجعه هندسيًا قبل اعتماده.": "Report saved successfully. Have it reviewed by an engineer before approval.",
"تم إلغاء التعديل.": "Edit cancelled.", "تم إلغاء تقرير الصيانة.": "Maintenance report cancelled.",
"تم إلغاء عرض السعر.": "Quotation cancelled.", "تم إلغاء العملية.": "Operation cancelled.",
"انتهى السجل.": "End of history.", "انتهى سجل عروض الأسعار.": "End of quotation history.",
"رجعناك للقائمة الرئيسية.": "Back to the main menu.", "القائمة الرئيسية:": "Main menu:",
"تم تسجيل المصروف رقم ": "Expense #", "تم تعديل بيانات العميل ✅": "Customer details updated ✅",
"تم حفظ العميل بنجاح ✅": "Customer saved successfully ✅", "تم الإلغاء.": "Cancelled.",
"اكتب اسم شركة صحيح (حرفين على الأقل):": "Enter a valid company name (at least 2 characters):",
"تم إنشاء مساحة العمل (": "Workspace (", ") بنجاح 🎉": ") created successfully 🎉",
"أنت صاحب الحساب. استخدم /invite لدعوة موظف.": "You are the workspace owner. Use /invite to invite an employee.",
"اكتب /help لقراءة دليل الاستخدام.": "Type /help to read the user guide.",
"الأمر ده متاح لصاحب مساحة العمل أو المدير فقط.": "This command is available to the workspace owner or an administrator only.",
"استخدم الأمر بالشكل ده: /join CODE": "Use this command as follows: /join CODE",
"كود الدعوة غير صحيح أو منتهي أو مستخدم، أو حسابك منضم لمساحة عمل بالفعل.": "The invitation code is invalid, expired, already used, or your account has already joined a workspace.",
"اكتب وصف المصروف (مثال: شراء كابل 4 مم):": "Enter the expense description (e.g. purchase of a 4 mm cable):",
"اكتب قيمة المصروف بالجنيه:": "Enter the expense amount:", "اكتب التصنيف (خامات / انتقالات / أجور / أخرى):": "Enter category (Materials / Transport / Wages / Other):",
"اكتب مبلغ صحيح أكبر من صفر:": "Enter a valid amount greater than zero:",
"اكتب الكمية (رقم أكبر من صفر):": "Enter quantity (a number greater than zero):",
"اكتب سعر الوحدة بالجنيه:": "Enter the unit price:", "اكتب اسم المعدة:": "Enter the equipment name:",
"اكتب وصف العطل:": "Describe the fault:", "اكتب أعمال الإصلاح:": "Describe the repair work performed:",
"اكتب قطع الغيار أو لا يوجد:": "Enter spare parts used, or type None:", "اكتب اسم الفني أو المهندس:": "Enter the technician or engineer name:",
"حدد نوع الخدمة/التخصص (مثال: تصميم كهرباء، مراجعة لوحات، طاقة شمسية، تكييف، صيانة، حصر كميات، إشراف):": "Specify the service/specialty (e.g. electrical design, panel review, solar energy, HVAC, maintenance, quantity surveying, supervision):",
"اكتب موقع المشروع (المدينة/المنطقة، بدون بيانات حساسة غير ضرورية):": "Enter the project location (city/area; avoid unnecessary sensitive details):",
"ما نوع المشروع؟ (مصنع، مبنى سكني، محل، محطة، مزرعة، غير ذلك):": "What is the project type? (Factory, residential building, shop, station, farm, other):",
"اشرح المشكلة أو المطلوب بالتفصيل، واذكر أي قراءات أو بيانات متاحة. لا ترسل أسرارًا أو بيانات شخصية:": "Describe the problem or requirement in detail and include available readings or data. Do not send secrets or personal information:",
"ما درجة الاستعجال؟ اكتب: عادي / خلال أسبوع / عاجل / حالة طوارئ": "How urgent is it? Type: Normal / Within a week / Urgent / Emergency",
"هل فيه ميزانية تقريبية؟ اكتب المبلغ بالجنيه أو (غير محددة):": "Is there an estimated budget? Enter the amount or type Not specified:",
"ملقتش عميل مطابق للبحث.": "No matching customer found.", "مفيش استشارات مسجلة حتى الآن.": "No consultations have been registered yet.",
"لا توجد تقارير صيانة لهذا العميل.": "No maintenance reports found for this customer.", "لا توجد عروض أسعار لهذا العميل.": "No quotations found for this customer.",
"لا توجد عروض أسعار قابلة للتحويل لفواتير.": "There are no quotations available to convert into invoices.",
"اكتب رقم عرض السعر لتحويله لفاتورة:": "Enter the quotation ID to convert it into an invoice:",
"رقم الفاتورة أو المبلغ غير صحيح.": "Invalid invoice ID or amount.",
"📊 ملخص النشاط المالي": "📊 Financial Summary", "ملحوظة: صافي التدفق النقدي = التحصيلات المسجلة - المصروفات المسجلة، وليس صافي الربح المحاسبي.": "Note: Net cash flow equals recorded receipts minus recorded expenses; it is not accounting net profit.",
"📑 آخر الاستشارات:": "📑 Recent Consultations:", "📚 سجل الصيانة": "📚 Maintenance History",
"عرض رقم ": "Quotation #", "تقرير ": "Report ", "عدد التقارير:": "Number of reports:",

}

def clear_flow_data(context):
    language = context.user_data.get("language")
    context.user_data.clear()
    if language:
        context.user_data["language"] = language


def get_user_language(user_id):
    # نسخة عربية واحدة: اللغة ثابتة ولا تُقرأ من قاعدة البيانات.
    return "ar"

def set_user_language(user_id, language):
    language = "ar"
    with db() as conn:
        conn.execute("INSERT INTO user_preferences(telegram_user_id,language) VALUES(?,?) ON CONFLICT(telegram_user_id) DO UPDATE SET language=excluded.language", (int(user_id), language))
    return language

def get_main_menu(context):
    rows = AR_MENU
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def localize(text, language):
    # نسخة عربية واحدة: الترجمة اتشالت بالكامل.
    return text
    if language != "en" or not isinstance(text, str):
        return text
    for ar, en in sorted(EN_PHRASES.items(), key=lambda item: len(item[0]), reverse=True):
        text = text.replace(ar, en)
    # Common labels in dynamically assembled lists and records.
    for ar, en in (("الشركة:","Company:"),("العميل:","Customer:"),("الاسم:","Name:"),("الهاتف:","Phone:"),("العنوان:","Address:"),
                   ("رقم:","ID:"),("التخصص:","Specialty:"),("الحالة:","Status:"),("التاريخ:","Date:"),
                   ("رقم عرض السعر:","Quotation ID:"),("الإجمالي النهائي:","Grand Total:"),("رقم الطلب:","Request ID:"),
                   ("جاري إعادة إنشاء تقرير الاستشارة رقم ","Regenerating consultation report #"),
                   ("📄 التقرير المحفوظ للاستشارة رقم ","📄 Saved report for consultation #")):
        text = text.replace(ar, en)
    return text

async def send_reply(update, context, text, **kwargs):
    language = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    context.user_data["language"] = language
    return await update.effective_message.reply_text(localize(text, language), **kwargs)

async def show_language_options(update, context):
    kb = ReplyKeyboardMarkup([["🇪🇬 العربية", "🇬🇧 English"]], resize_keyboard=True, one_time_keyboard=True)
    await send_reply(update, context, "Welcome to MaintPro! / أهلاً بيك في MaintPro\nPlease choose your language / اختار اللغة:", reply_markup=kb)



def _pragma_setup(conn):
    """PRAGMA كل اتصال: قيود المفاتيح، مهلة القفل، WAL، ومزامنة NORMAL.

    journal_mode بيتخزن في ملف القاعدة نفسه، فأول ما يتحول WAL بيفضل WAL
    حتى بعد إعادة التشغيل. synchronous لكل اتصال، فبيتظبط في كل فتح.
    """
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            conn.execute("PRAGMA journal_mode=WAL").fetchone()
    except sqlite3.DatabaseError:
        # نظام ملفات مش بيدعم WAL: بنكمل بالوضع القديم بدل ما نمنع التشغيل.
        pass
    conn.execute("PRAGMA synchronous=NORMAL")


def db():
    # المسار ممكن يكون في فولدر لسه مش موجود (زي MAINTPRO_DB=~/data/maintpro.db).
    try:
        Path(DB_NAME).parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    conn = sqlite3.connect(DB_NAME, timeout=30)
    _pragma_setup(conn)
    return conn


def tenant_id():
    value = CURRENT_TENANT.get()
    if value is None:
        raise RuntimeError("Workspace context is missing. Send /start first.")
    return value


def get_membership(user_id):
    with db() as conn:
        return conn.execute("""SELECT w.id, m.role, w.name FROM workspace_members m
            JOIN workspaces w ON w.id=m.workspace_id WHERE m.telegram_user_id=?""",
            (int(user_id),)).fetchone()


def set_user_tenant(user_id):
    membership = get_membership(user_id)
    if membership:
        CURRENT_TENANT.set(membership[0])
        return membership
    return None


# الباقات: التجربة ١٤ يوم، والسنوي = ١٠ شهور (شهرين مجانًا)
TRIAL_DAYS = 14
YEARLY_MONTHS = 10
YEARLY_DAYS = 365
PAID_PLANS = ("workshop", "company", "contractor")


def plan_period_days(period):
    """مدة الفترة بالأيام: شهري ٣٠، سنوي ٣٦٥."""
    return YEARLY_DAYS if str(period or "").strip().lower() in ("year", "yearly", "annual", "سنوي") else 30


def plan_price_for(plan, period="month"):
    """سعر الفترة: الشهري زي ما هو، والسنوي = ١٠ شهور."""
    monthly = float((plan or {}).get("price") or 0)
    if str(period or "").strip().lower() in ("year", "yearly", "annual", "سنوي"):
        return round(monthly * YEARLY_MONTHS, 2)
    return round(monthly, 2)


class _NoCommit(object):
    """غلاف للاتصال بيمنع commit/rollback جوه معاملة الترقية.

    وحدات pro بتنادي conn.commit() في آخر ensure_schema. لو سيبناها، الترقية
    بتتقسم لمعاملات صغيرة، وأي فشل في النص بيسيب القاعدة نص مرقّية.
    """

    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        pass

    def rollback(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def __getattr__(self, name):
        return getattr(self._conn, name)


@contextmanager
def _migration_scope(conn):
    """نفس `with conn` بالظبط، بس من غير commit — الترقية بتتقفل مرة واحدة في الآخر."""
    yield _NoCommit(conn)


def _schema_version(conn):
    """رقم سكيما القاعدة. صفر يعني قاعدة قديمة (أو جديدة) لسه مافيهاش schema_version."""
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.DatabaseError:
        return 0
    try:
        return int(row[0] or 0)
    except (TypeError, ValueError, IndexError):
        return 0


def _record_schema_version(conn):
    """بيسجل رقم السكيما الحالي — آخر خطوة في معاملة الترقية."""
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY,
        build TEXT NOT NULL DEFAULT '',
        applied_at TEXT NOT NULL,
        note TEXT)""")
    conn.execute("""INSERT OR REPLACE INTO schema_version(version,build,applied_at,note)
                    VALUES(?,?,?,?)""",
                 (SCHEMA_VERSION, BUILD, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  "WAL + ترقية في معاملة واحدة + نسخة قبل الترقية"))


def _backup_before_upgrade(conn):
    """نسخة من القاعدة قبل الترقية، جنب ملف القاعدة (مجلد البيانات في التنصيبة العادية).

    الاسم فيه التاريخ، وبنحتفظ بآخر PRE_UPGRADE_KEEP نسخ بس.
    لو النسخة طلعت مش سليمة، الترقية مش بتبدأ أصلاً.
    """
    source = Path(DB_NAME)
    if not source.is_file():
        return None
    folder = source.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    target = folder / ("maintpro-before-upgrade-%s.db" % stamp)
    bump = 2
    while target.exists():
        target = folder / ("maintpro-before-upgrade-%s-%d.db" % (stamp, bump))
        bump += 1
    dest = sqlite3.connect(str(target))
    try:
        with dest:
            conn.backup(dest)
    finally:
        dest.close()
    check = sqlite3.connect(str(target))
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("النسخة اللي قبل الترقية مش سليمة: %s" % target)
        if check.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] < 1:
            raise RuntimeError("النسخة اللي قبل الترقية فاضية: %s" % target)
    finally:
        check.close()
    copies = sorted(folder.glob("maintpro-before-upgrade-*.db"))
    for old in copies[:-PRE_UPGRADE_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


_EXTRA_SCHEMA_MODULES = ("pro2", "pro3", "pro4", "pro5", "pro6", "pro7",
                         "pro9", "pro10", "pro11", "pro12")


def _ensure_extra_schemas(conn):
    """سكيما الوحدات الإضافية اللي متحمّلة — جوه نفس معاملة الترقية."""
    for name in _EXTRA_SCHEMA_MODULES:
        module = sys.modules.get(name)
        ensure = getattr(module, "ensure_schema", None) if module else None
        if callable(ensure):
            ensure(conn)


def _create_schema(conn):
    """كل الجداول والترقيات الأساسية — بتشتغل جوه معاملة الترقية."""
    with _migration_scope(conn) as conn:
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS user_preferences (telegram_user_id INTEGER PRIMARY KEY, language TEXT NOT NULL DEFAULT 'ar', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        cur.execute("CREATE TABLE IF NOT EXISTS workspaces (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT NOT NULL)")
        workspace_columns = [row[1] for row in cur.execute("PRAGMA table_info(workspaces)").fetchall()]
        if "plan" not in workspace_columns:
            cur.execute("ALTER TABLE workspaces ADD COLUMN plan TEXT NOT NULL DEFAULT 'trial'")
        if "paid_until" not in workspace_columns:
            cur.execute("ALTER TABLE workspaces ADD COLUMN paid_until TEXT")
        if "quote_limit" not in workspace_columns:
            cur.execute("ALTER TABLE workspaces ADD COLUMN quote_limit INTEGER NOT NULL DEFAULT 10")
        # هوية الشركة عبر التنصيبات (.131): الرقم بيتغير من تنصيبة لتنصيبة، الـuid لأ.
        if "tenant_uid" not in workspace_columns:
            cur.execute("ALTER TABLE workspaces ADD COLUMN tenant_uid TEXT NOT NULL DEFAULT ''")
        for (workspace_id,) in cur.execute(
                "SELECT id FROM workspaces WHERE COALESCE(tenant_uid,'')=''").fetchall():
            cur.execute("UPDATE workspaces SET tenant_uid=? WHERE id=? AND "
                        "COALESCE(tenant_uid,'')=''", (uuid.uuid4().hex, int(workspace_id)))
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
            telegram_user_id INTEGER NOT NULL UNIQUE, role TEXT NOT NULL DEFAULT 'owner',
            joined_at TEXT NOT NULL, FOREIGN KEY(workspace_id) REFERENCES workspaces(id))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_invites (
            code TEXT PRIMARY KEY, workspace_id INTEGER NOT NULL, created_by INTEGER NOT NULL,
            expires_at TEXT NOT NULL, used_by INTEGER UNIQUE,
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, name TEXT NOT NULL,
            phone TEXT, address TEXT, tenant_id INTEGER NOT NULL DEFAULT 1)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS maintenance_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL,
            equipment TEXT NOT NULL, problem TEXT NOT NULL, solution TEXT NOT NULL,
            spare_parts TEXT, technician TEXT, report_date TEXT NOT NULL,
            tenant_id INTEGER NOT NULL DEFAULT 1, signature_path TEXT)""")
        report_columns = [row[1] for row in cur.execute("PRAGMA table_info(maintenance_reports)").fetchall()]
        if "signature_path" not in report_columns:
            cur.execute("ALTER TABLE maintenance_reports ADD COLUMN signature_path TEXT")
        cur.execute("""CREATE TABLE IF NOT EXISTS quotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL,
            description TEXT NOT NULL, quantity REAL NOT NULL, unit_price REAL NOT NULL,
            total REAL NOT NULL, quote_date TEXT NOT NULL, tenant_id INTEGER NOT NULL DEFAULT 1)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS quote_headers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL,
            quote_date TEXT NOT NULL, total REAL NOT NULL, tenant_id INTEGER NOT NULL DEFAULT 1)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS quote_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, quote_id INTEGER NOT NULL,
            description TEXT NOT NULL, quantity REAL NOT NULL, unit_price REAL NOT NULL,
            total REAL NOT NULL, cost REAL NOT NULL DEFAULT 0)""")
        item_columns = [row[1] for row in cur.execute("PRAGMA table_info(quote_items)").fetchall()]
        if "cost" not in item_columns:
            cur.execute("ALTER TABLE quote_items ADD COLUMN cost REAL NOT NULL DEFAULT 0")
        # Add tenant_id safely to databases created by older MaintPro versions.
        for table in ("customers", "maintenance_reports", "quotes", "quote_headers"):
            columns = [row[1] for row in cur.execute(f"PRAGMA table_info({table})").fetchall()]
            if "tenant_id" not in columns:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN tenant_id INTEGER NOT NULL DEFAULT 1")
        cur.execute("INSERT OR IGNORE INTO workspaces(id,name,created_at) VALUES(1,?,?)",
                    ("مساحة العمل الحالية", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        # Preserve old quotation records and their IDs during the existing migration.
        cur.execute("SELECT COUNT(*) FROM quote_headers")
        if cur.fetchone()[0] == 0:
            cur.execute("""SELECT id, customer_id, quote_date, total, description, quantity, unit_price, tenant_id
                          FROM quotes ORDER BY id""")
            for qid, cid, qdate, total, desc, qty, price, tid in cur.fetchall():
                cur.execute("INSERT OR IGNORE INTO quote_headers(id,customer_id,quote_date,total,tenant_id) VALUES(?,?,?,?,?)",
                            (qid, cid, qdate, total, tid))
                cur.execute("INSERT INTO quote_items(quote_id,description,quantity,unit_price,total) VALUES(?,?,?,?,?)",
                            (qid, desc, qty, price, total))

        cur.execute("""CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT, description TEXT NOT NULL,
            amount REAL NOT NULL CHECK(amount > 0), category TEXT NOT NULL,
            expense_date TEXT NOT NULL, created_by INTEGER NOT NULL,
            tenant_id INTEGER NOT NULL, created_at TEXT NOT NULL)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT, quote_id INTEGER NOT NULL UNIQUE,
            customer_id INTEGER NOT NULL, invoice_date TEXT NOT NULL,
            due_date TEXT, total REAL NOT NULL CHECK(total >= 0),
            status TEXT NOT NULL DEFAULT 'unpaid',
            tenant_id INTEGER NOT NULL, created_by INTEGER NOT NULL,
            FOREIGN KEY(quote_id) REFERENCES quote_headers(id))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS invoice_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL,
            amount REAL NOT NULL CHECK(amount > 0), payment_date TEXT NOT NULL,
            method TEXT, note TEXT, tenant_id INTEGER NOT NULL,
            FOREIGN KEY(invoice_id) REFERENCES invoices(id))""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_pay_invoice ON invoice_payments(invoice_id, tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_pay_tenant ON invoice_payments(tenant_id)")
        cur.execute("""CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
            action TEXT NOT NULL, entity TEXT, entity_id INTEGER,
            created_at TEXT NOT NULL, tenant_id INTEGER NOT NULL)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS consultations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER NOT NULL,
            service_type TEXT NOT NULL,
            site_location TEXT NOT NULL,
            project_type TEXT NOT NULL,
            problem_description TEXT NOT NULL,
            urgency TEXT NOT NULL,
            budget TEXT,
            ai_report TEXT,
            status TEXT NOT NULL DEFAULT 'new',
            created_at TEXT NOT NULL,
            tenant_id INTEGER NOT NULL,
            FOREIGN KEY(customer_id) REFERENCES customers(id))""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_consultations_tenant ON consultations(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_customers_tenant ON customers(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quotes_tenant ON quote_headers(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_reports_tenant ON maintenance_reports(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_expenses_tenant ON expenses(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_invoices_tenant ON invoices(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_invoices_customer ON invoices(customer_id, tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quotes_customer ON quote_headers(customer_id, tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_reports_customer ON maintenance_reports(customer_id, tenant_id)")
        cur.execute("""CREATE TABLE IF NOT EXISTS parts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            quantity REAL NOT NULL DEFAULT 0, unit_cost REAL NOT NULL DEFAULT 0,
            min_quantity REAL NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
            tenant_id INTEGER NOT NULL)""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_parts_tenant ON parts(tenant_id)")
        cur.execute("""CREATE TABLE IF NOT EXISTS settings (
            tenant_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (tenant_id, key))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS error_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id INTEGER,
            user_id INTEGER,
            signature TEXT,
            where_text TEXT,
            message TEXT,
            detail TEXT,
            notified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS app_codes (
            code TEXT PRIMARY KEY, telegram_user_id INTEGER NOT NULL, workspace_id INTEGER NOT NULL,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS app_sessions (
            token TEXT PRIMARY KEY, telegram_user_id INTEGER NOT NULL, workspace_id INTEGER NOT NULL,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS plans (
            code TEXT PRIMARY KEY, name TEXT NOT NULL, price REAL NOT NULL DEFAULT 0,
            duration_days INTEGER NOT NULL DEFAULT 30, max_quotes INTEGER NOT NULL DEFAULT 10,
            max_users INTEGER NOT NULL DEFAULT 1, contracts INTEGER NOT NULL DEFAULT 0,
            ai INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
            plan_code TEXT NOT NULL, starts_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', source TEXT, note TEXT,
            created_at TEXT NOT NULL)""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_subs_ws ON subscriptions(workspace_id)")
        # الأكواد القديمة (basic/pro) بتتحول للباقات الجديدة من غير ما نلمس اشتراك قديم
        for _old, _new in (("basic", "workshop"), ("pro", "company")):
            if cur.execute("SELECT 1 FROM plans WHERE code=?", (_old,)).fetchone():
                cur.execute("UPDATE subscriptions SET plan_code=? WHERE plan_code=?", (_new, _old))
                cur.execute("UPDATE activation_codes SET plan_code=? WHERE plan_code=?", (_new, _old))
                cur.execute("DELETE FROM plans WHERE code=?", (_old,))
        for _code, _name, _price, _days, _quotes, _users, _contracts, _ai in (
                ("trial", "تجريبية", 0, TRIAL_DAYS, 0, 3, 0, 1),
                ("workshop", "ورشة", 449, 30, 0, 3, 1, 1),
                ("company", "شركة", 899, 30, 0, 10, 1, 1),
                ("contractor", "مقاول", 1490, 30, 0, 25, 1, 1)):
            cur.execute("""INSERT INTO plans
                (code,name,price,duration_days,max_quotes,max_users,contracts,ai,active)
                VALUES(?,?,?,?,?,?,?,?,1)
                ON CONFLICT(code) DO UPDATE SET name=excluded.name, price=excluded.price,
                    duration_days=excluded.duration_days, max_quotes=excluded.max_quotes,
                    max_users=excluded.max_users, contracts=excluded.contracts, ai=excluded.ai""",
                (_code, _name, _price, _days, _quotes, _users, _contracts, _ai))
        cur.execute("""CREATE TABLE IF NOT EXISTS notify_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, text TEXT NOT NULL,
            created_at TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '')""")
        cur.execute("""CREATE TABLE IF NOT EXISTS platform_admins (
            telegram_user_id INTEGER PRIMARY KEY, note TEXT,
            created_at TEXT NOT NULL)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS platform_settings (
            key TEXT PRIMARY KEY, value TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        member_columns = [row[1] for row in cur.execute("PRAGMA table_info(workspace_members)").fetchall()]
        if member_columns and "name" not in member_columns:
            cur.execute("ALTER TABLE workspace_members ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        if member_columns and "phone" not in member_columns:
            cur.execute("ALTER TABLE workspace_members ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
        if member_columns and "password_hash" not in member_columns:
            cur.execute("ALTER TABLE workspace_members ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")
        quote_columns = [row[1] for row in cur.execute("PRAGMA table_info(quote_headers)").fetchall()]
        if quote_columns and "source" not in quote_columns:
            cur.execute("ALTER TABLE quote_headers ADD COLUMN source TEXT NOT NULL DEFAULT ''")
        cust_columns = [row[1] for row in cur.execute("PRAGMA table_info(customers)").fetchall()]
        if cust_columns and "archived" not in cust_columns:
            cur.execute("ALTER TABLE customers ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        if member_columns and "status" not in member_columns:
            # موقوف بدل حذف: البيانات التاريخية بتفضل صح والرجوع سهل.
            cur.execute("ALTER TABLE workspace_members ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        contract_columns = [row[1] for row in cur.execute("PRAGMA table_info(contracts)").fetchall()]
        if contract_columns and "technician_id" not in contract_columns:
            cur.execute("ALTER TABLE contracts ADD COLUMN technician_id INTEGER")
        if contract_columns and "technician" not in contract_columns:
            cur.execute("ALTER TABLE contracts ADD COLUMN technician TEXT NOT NULL DEFAULT ''")
        setting_columns = [row[1] for row in cur.execute("PRAGMA table_info(settings)").fetchall()]
        if setting_columns and "tenant_id" not in setting_columns:
            # ترحيل لمرة واحدة: settings كان جدول عام واحد لكل الشركات.
            cur.execute("ALTER TABLE settings RENAME TO settings_old")
            cur.execute("""CREATE TABLE settings (
                tenant_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (tenant_id, key))""")
            first_tenant = cur.execute("SELECT MIN(id) FROM workspaces").fetchone()[0] or 1
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            platform_keys = ("pay_instapay", "pay_orange", "pay_note")
            for old_key, old_value in cur.execute("SELECT key, value FROM settings_old").fetchall():
                if old_key in platform_keys:
                    cur.execute("INSERT OR REPLACE INTO platform_settings(key,value,updated_at) VALUES(?,?,?)",
                                (old_key, old_value, stamp))
                else:
                    cur.execute("INSERT OR REPLACE INTO settings(tenant_id,key,value) VALUES(?,?,?)",
                                (first_tenant, old_key, old_value))
            cur.execute("DROP TABLE settings_old")
        # quote_items: عمود العزل، بيتعاد تعبئته من عرض السعر الأب.
        item_columns = [row[1] for row in cur.execute("PRAGMA table_info(quote_items)").fetchall()]
        if "tenant_id" not in item_columns:
            cur.execute("ALTER TABLE quote_items ADD COLUMN tenant_id INTEGER")
            cur.execute("""UPDATE quote_items SET tenant_id=
                (SELECT q.tenant_id FROM quote_headers q WHERE q.id=quote_items.quote_id)
                WHERE tenant_id IS NULL""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quote_items_tenant ON quote_items(tenant_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quote_items_quote ON quote_items(quote_id)")
        cur.execute("""CREATE TABLE IF NOT EXISTS activation_codes (
            code TEXT PRIMARY KEY, days INTEGER NOT NULL, workspace_id INTEGER,
            created_by INTEGER NOT NULL, created_at TEXT NOT NULL,
            used_by INTEGER, used_at TEXT)""")
        code_columns = [row[1] for row in cur.execute("PRAGMA table_info(activation_codes)").fetchall()]
        if "plan_code" not in code_columns:
            cur.execute("ALTER TABLE activation_codes ADD COLUMN plan_code TEXT DEFAULT 'basic'")
        cur.execute("""CREATE TABLE IF NOT EXISTS contracts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
            customer_id INTEGER NOT NULL, site TEXT, equipment TEXT,
            frequency_days INTEGER NOT NULL DEFAULT 30, next_due TEXT NOT NULL,
            visit_value REAL NOT NULL DEFAULT 0, notes TEXT,
            active INTEGER NOT NULL DEFAULT 1, last_done TEXT,
            technician_id INTEGER, technician TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL)""")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_contracts_tenant ON contracts(tenant_id)")
        pro_features.ensure_schema(conn)  # Company fields are also used by the core invoice and signup paths.


def init_db():
    """بينشئ السكيما ويرقّيها لو محتاجة — كله في معاملة واحدة.

    قبل أي ترقية: نسخة تلقائية جنب القاعدة (آخر ٥ نسخ).
    لو أي خطوة فشلت: rollback كامل، القاعدة بترجع زي ما كانت بالظبط، والاستثناء بيطلع
    عشان السيرفر يقف بدل ما يشتغل على سكيما نص مرقّية.
    """
    existed = Path(DB_NAME).is_file()
    try:
        Path(DB_NAME).parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    conn = sqlite3.connect(str(DB_NAME), timeout=30, isolation_level=None)
    try:
        _pragma_setup(conn)
        if existed and _schema_version(conn) < SCHEMA_VERSION:
            _backup_before_upgrade(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            wrapped = _NoCommit(conn)
            _create_schema(wrapped)
            _ensure_extra_schemas(wrapped)
            _record_schema_version(wrapped)
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            raise
    finally:
        conn.close()


def claim_or_create_workspace(user_id, company_name):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        # The first account claims the pre-existing workspace so all old records remain available.
        owner = conn.execute("SELECT telegram_user_id FROM workspace_members WHERE workspace_id=1 AND role='owner'").fetchone()
        if owner is None:
            conn.execute("INSERT OR IGNORE INTO workspace_members(workspace_id,telegram_user_id,role,joined_at) VALUES(1,?,'owner',?)",
                         (int(user_id), now))
            conn.execute("UPDATE workspaces SET name=? WHERE id=1", (company_name,))
            conn.execute("UPDATE workspaces SET tenant_uid=? WHERE id=1 AND COALESCE(tenant_uid,'')=''",
                         (uuid.uuid4().hex,))
            return 1
        cur = conn.execute("INSERT INTO workspaces(name,created_at,tenant_uid) VALUES(?,?,?)",
                           (company_name, now, uuid.uuid4().hex))
        wid = cur.lastrowid
        conn.execute("INSERT INTO workspace_members(workspace_id,telegram_user_id,role,joined_at) VALUES(?,?,'owner',?)",
                     (wid, int(user_id), now))
        return wid


def add_customer(company, name, phone, address):
    """بيضيف عميل وبيرجع رقمه — عشان محدش يعتمد على «آخر صف» اللي ممكن يبوظ مع مستخدمين متزامنين."""
    with db() as conn:
        cur = conn.execute("INSERT INTO customers(company,name,phone,address,tenant_id) VALUES(?,?,?,?,?)",
                           (company, name, phone, address, tenant_id()))
        return cur.lastrowid


def get_customers(include_archived=False):
    """عملاء الشركة. المؤرشفين بيتخفوا من القوائم والبحث إلا لو طلبناهم صريح."""
    with db() as conn:
        sql = "SELECT id,company,name,phone,address FROM customers WHERE tenant_id=?"
        if not include_archived:
            sql += " AND COALESCE(archived,0)=0"
        return conn.execute(sql + " ORDER BY id", (tenant_id(),)).fetchall()


def customer_activity_counts(customer_id):
    """حركة العميل: بتحدد لو ينفع يتحذف نهائي ولا يتأرشف بس."""
    with db() as conn:
        one = lambda sql: int(conn.execute(sql, (int(customer_id), tenant_id())).fetchone()[0] or 0)
        return {
            "invoices": one("SELECT COUNT(*) FROM invoices WHERE customer_id=? AND tenant_id=?"),
            "quotes": one("SELECT COUNT(*) FROM quote_headers WHERE customer_id=? AND tenant_id=?"),
            "reports": one("SELECT COUNT(*) FROM maintenance_reports WHERE customer_id=? AND tenant_id=?"),
            "contracts": one("SELECT COUNT(*) FROM contracts WHERE customer_id=? AND tenant_id=?"),
        }


def archive_customer(customer_id, archived=True):
    with db() as conn:
        cur = conn.execute("UPDATE customers SET archived=? WHERE id=? AND tenant_id=?",
                           (1 if archived else 0, int(customer_id), tenant_id()))
        conn.commit()
        return cur.rowcount > 0


def delete_customer_if_clean(customer_id):
    """حذف نهائي لعميل من غير أي حركة. غير كده بيرجع سبب الرفض."""
    counts = customer_activity_counts(customer_id)
    if any(counts.values()):
        return False, "العميل عنده حركة (فواتير/عروض/زيارات/عقود) — ينفع يتأرشف مش يتحذف."
    with db() as conn:
        cur = conn.execute("DELETE FROM customers WHERE id=? AND tenant_id=?",
                           (int(customer_id), tenant_id()))
        conn.commit()
        return (cur.rowcount > 0), (None if cur.rowcount else "العميل مش موجود.")


def search_customers(term):
    term = f"%{term.strip()}%"
    with db() as conn:
        return conn.execute("""SELECT id,company,name,phone,address FROM customers
            WHERE tenant_id=? AND (company LIKE ? OR name LIKE ? OR phone LIKE ? OR address LIKE ?)
            ORDER BY id LIMIT 50""", (tenant_id(), term, term, term, term)).fetchall()


def get_customer(customer_id):
    with db() as conn:
        return conn.execute("SELECT id,company,name,phone,address FROM customers WHERE id=? AND tenant_id=?",
                            (customer_id, tenant_id())).fetchone()


def update_customer(customer_id, field, value):
    if field not in {"company", "name", "phone", "address"}:
        return False
    with db() as conn:
        cur = conn.execute(f"UPDATE customers SET {field}=? WHERE id=? AND tenant_id=?",
                           (value, customer_id, tenant_id()))
        return cur.rowcount > 0


def save_quote(customer_id, items, quote_date):
    total = sum((item["quantity"] * item["unit_price"] for item in items), Decimal("0"))
    with db() as conn:
        cur = conn.execute("INSERT INTO quote_headers(customer_id,quote_date,total,tenant_id) VALUES(?,?,?,?)",
                           (customer_id, quote_date, float(total), tenant_id()))
        quote_id = cur.lastrowid
        conn.executemany("""INSERT INTO quote_items(quote_id,description,quantity,unit_price,total,cost,tenant_id)
                            VALUES(?,?,?,?,?,?,?)""",
                         [(quote_id, x["description"], float(x["quantity"]), float(x["unit_price"]),
                           float(x["quantity"] * x["unit_price"]), float(x.get("cost", 0)), tenant_id())
                          for x in items])
    return quote_id, total


def get_quotes(customer_id):
    """عروض المستخدم. عروض الفواتير المتكررة وسيط داخلي فمش بتتعرض."""
    with db() as conn:
        return conn.execute("""SELECT id,quote_date,total FROM quote_headers
                               WHERE customer_id=? AND tenant_id=?
                                 AND COALESCE(source,'')<>'recurring'
                               ORDER BY id DESC LIMIT 100""",
                            (customer_id, tenant_id())).fetchall()


def backfill_quote_item_tenants():
    """أي بند عرض اتسجل من غير tenant_id بياخده من رأس العرض بتاعه."""
    with db() as conn:
        cur = conn.execute("""UPDATE quote_items
            SET tenant_id=(SELECT q.tenant_id FROM quote_headers q WHERE q.id=quote_items.quote_id)
            WHERE tenant_id IS NULL""")
        conn.commit()
        return cur.rowcount


def get_quote_items(quote_id):
    with db() as conn:
        # التبعية على رأس العرض كفاية لتحديد الشركة؛ بعض الصفوف القديمة
        # اتعملت من غير tenant_id فكانت بتختفي من الفواتير والـPDF.
        return conn.execute("""SELECT qi.description,qi.quantity,qi.unit_price,qi.total
            FROM quote_items qi JOIN quote_headers q ON q.id=qi.quote_id
            WHERE qi.quote_id=? AND q.tenant_id=? ORDER BY qi.id""",
            (quote_id, tenant_id())).fetchall()


def set_report_signature(report_id, path):
    with db() as conn:
        conn.execute("UPDATE maintenance_reports SET signature_path=? WHERE id=? AND tenant_id=?",
                     (path, int(report_id), tenant_id()))


def get_report_signature(report_id):
    with db() as conn:
        row = conn.execute("SELECT signature_path FROM maintenance_reports WHERE id=? AND tenant_id=?",
                           (int(report_id), tenant_id())).fetchone()
    return row[0] if row else None


def add_maintenance_report(customer_id, equipment, problem, solution, spare_parts, technician, report_date):
    with db() as conn:
        cur = conn.execute("""INSERT INTO maintenance_reports
            (customer_id,equipment,problem,solution,spare_parts,technician,report_date,tenant_id)
            SELECT ?,?,?,?,?,?,?,? WHERE EXISTS
            (SELECT 1 FROM customers WHERE id=? AND tenant_id=?)""",
            (customer_id,equipment,problem,solution,spare_parts,technician,report_date,tenant_id(),customer_id,tenant_id()))
        return cur.lastrowid if cur.rowcount else None


def get_maintenance_reports(customer_id):
    with db() as conn:
        return conn.execute("""SELECT id,equipment,problem,solution,spare_parts,technician,report_date
                               FROM maintenance_reports WHERE customer_id=? AND tenant_id=? ORDER BY id DESC""",
                            (customer_id, tenant_id())).fetchall()


def log_action(actor_id, action, entity=None, entity_id=None):
    with db() as conn:
        conn.execute("""INSERT INTO audit_log(actor_id,action,entity,entity_id,created_at,tenant_id)
                        VALUES(?,?,?,?,?,?)""",
                     (int(actor_id), action, entity, entity_id,
                      datetime.now().strftime("%Y-%m-%d %H:%M:%S"), tenant_id()))


INVOICE_PROFILE_REQUIRED = "كمّل الرقم الضريبي وعنوان الشركة قبل إصدار فاتورة ضريبية."


def missing_invoice_profile(conn, workspace_id):
    return missing_invoice_fields(pro_features.get_profile(conn, workspace_id))


def missing_invoice_fields(profile):
    return [field for field in ("tax_id", "address") if not profile[field].strip()]


def create_invoice_from_quote(quote_id, user_id):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        quote = conn.execute("""SELECT id,customer_id,quote_date,total FROM quote_headers
                                WHERE id=? AND tenant_id=?""",
                             (int(quote_id), tenant_id())).fetchone()
        if not quote:
            return None, "عرض السعر غير موجود في شركتك."
        existing = conn.execute("SELECT id FROM invoices WHERE quote_id=? AND tenant_id=?",
                                (int(quote_id), tenant_id())).fetchone()
        if existing:
            return existing[0], "الفاتورة موجودة بالفعل."
        if missing_invoice_profile(conn, tenant_id()):
            return None, INVOICE_PROFILE_REQUIRED
        cur = conn.execute("""INSERT INTO invoices
            (quote_id,customer_id,invoice_date,total,tenant_id,created_by)
            VALUES(?,?,?,?,?,?)""",
            (quote[0], quote[1], datetime.now().strftime("%Y-%m-%d"),
             quote[3], tenant_id(), int(user_id)))
        invoice_id = cur.lastrowid
    log_action(user_id, "create_invoice", "invoice", invoice_id)
    return invoice_id, None


def add_expense(description, amount, category, user_id):
    with db() as conn:
        cur = conn.execute("""INSERT INTO expenses
            (description,amount,category,expense_date,created_by,tenant_id,created_at)
            VALUES(?,?,?,?,?,?,?)""",
            (description, float(amount), category, datetime.now().strftime("%Y-%m-%d"),
             int(user_id), tenant_id(), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        expense_id = cur.lastrowid
    log_action(user_id, "add_expense", "expense", expense_id)
    return expense_id


def list_expenses(limit=100):
    with db() as conn:
        return conn.execute(
            """SELECT id, description, amount, category, expense_date
               FROM expenses WHERE tenant_id=? ORDER BY id DESC LIMIT ?""",
            (tenant_id(), int(limit))).fetchall()


def expenses_month_total():
    month = datetime.now().strftime("%Y-%m")
    with db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount),0) FROM expenses WHERE tenant_id=? AND substr(expense_date,1,7)=?",
            (tenant_id(), month)).fetchone()
    return Decimal(str(row[0] if row and row[0] is not None else 0))


def record_payment(invoice_id, amount, user_id, method="نقدي"):
    with db() as conn:
        # القراءة والكتابة في نفس المعاملة: دفعتين متزامنتين على نفس الفاتورة مايقدروش
        # يقروا نفس المتبقي، وحالة الفاتورة ماتتحسبش من رقم قديم (فاتورة مدفوعة تفضل «جزئي»).
        conn.execute("BEGIN IMMEDIATE")
        invoice = conn.execute("SELECT total FROM invoices WHERE id=? AND tenant_id=?",
                               (int(invoice_id), tenant_id())).fetchone()
        if not invoice:
            return False, "الفاتورة غير موجودة في شركتك."
        paid = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM invoice_payments
                               WHERE invoice_id=? AND tenant_id=?""",
                            (int(invoice_id), tenant_id())).fetchone()[0]
        try:
            credited = conn.execute("""SELECT COALESCE(SUM(amount),0) FROM credit_notes
                                       WHERE invoice_id=? AND tenant_id=?""",
                                    (int(invoice_id), tenant_id())).fetchone()[0]
        except sqlite3.OperationalError:
            credited = 0  # قاعدة قديمة لسه مافيهاش جدول الإشعارات
        net_total = Decimal(str(invoice[0])) - Decimal(str(credited))
        remaining = net_total - Decimal(str(paid))
        amount = Decimal(str(amount))
        if amount <= 0 or amount > remaining:
            return False, f"المبلغ غير صحيح. المتبقي: {remaining:,.2f} جنيه."
        conn.execute("""INSERT INTO invoice_payments
            (invoice_id,amount,payment_date,method,tenant_id)
            VALUES(?,?,?,?,?)""",
            (int(invoice_id), float(amount), datetime.now().strftime("%Y-%m-%d"),
             method, tenant_id()))
        new_paid = Decimal(str(paid)) + amount
        status = "paid" if new_paid >= net_total else "partial"
        conn.execute("UPDATE invoices SET status=? WHERE id=? AND tenant_id=?",
                     (status, int(invoice_id), tenant_id()))
    log_action(user_id, "record_payment", "invoice", int(invoice_id))
    return True, f"تم تسجيل التحصيل. إجمالي المحصل: {new_paid:,.2f} جنيه، المتبقي: {(net_total-new_paid):,.2f} جنيه."


def business_summary():
    with db() as conn:
        invoiced = conn.execute("SELECT COALESCE(SUM(total),0) FROM invoices WHERE tenant_id=?",
                                (tenant_id(),)).fetchone()[0]
        paid = conn.execute("""SELECT COALESCE(SUM(p.amount),0) FROM invoice_payments p
            JOIN invoices i ON i.id=p.invoice_id WHERE p.tenant_id=? AND i.tenant_id=?""",
            (tenant_id(), tenant_id())).fetchone()[0]
        expenses = conn.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE tenant_id=?",
                                (tenant_id(),)).fetchone()[0]
        unpaid_count = conn.execute("""SELECT COUNT(*) FROM invoices
            WHERE tenant_id=? AND status!='paid'""", (tenant_id(),)).fetchone()[0]
        quote_pipeline = conn.execute("""SELECT COALESCE(SUM(total),0) FROM quote_headers q
            WHERE tenant_id=? AND NOT EXISTS
            (SELECT 1 FROM invoices i WHERE i.quote_id=q.id AND i.tenant_id=?)""",
            (tenant_id(), tenant_id())).fetchone()[0]
        customers = conn.execute("SELECT COUNT(*) FROM customers WHERE tenant_id=?",
                                 (tenant_id(),)).fetchone()[0]
    return {"invoiced":invoiced, "paid":paid, "expenses":expenses,
            "net_cash":paid-expenses, "unpaid_count":unpaid_count,
            "quote_pipeline":quote_pipeline, "customers":customers}


def overdue_invoices():
    """Open invoices with money still owed, oldest first."""
    with db() as conn:
        rows = conn.execute("""
            SELECT i.id, c.company, c.name, c.phone, i.total, i.invoice_date, i.status,
                   COALESCE((SELECT SUM(p.amount) FROM invoice_payments p
                             WHERE p.invoice_id=i.id AND p.tenant_id=i.tenant_id),0)
            FROM invoices i JOIN customers c ON c.id=i.customer_id
            WHERE i.tenant_id=? AND i.status!='paid'
            ORDER BY i.invoice_date ASC, i.id ASC
        """, (tenant_id(),)).fetchall()
    today = datetime.now().date()
    result = []
    for inv_id, company, name, phone, total, invoice_date, status, paid in rows:
        remaining = Decimal(str(total)) - Decimal(str(paid))
        if remaining <= 0:
            continue
        try:
            days = (today - datetime.strptime(str(invoice_date)[:10], "%Y-%m-%d").date()).days
        except ValueError:
            days = 0
        result.append({"id": inv_id, "company": company or "", "name": name or "",
                       "phone": phone or "", "total": Decimal(str(total)),
                       "paid": Decimal(str(paid)), "remaining": remaining,
                       "days": days, "status": status})
    result.sort(key=lambda r: (-r["days"], -r["remaining"]))
    return result


def _rtl(table_rows):
    """Flip a table so its first logical column sits on the right, as Arabic reads."""
    return [list(reversed(row)) for row in table_rows]


def _cols(widths, language):
    """Arabic tables are mirrored, so their column widths must be mirrored too."""
    return list(widths) if language == "en" else list(reversed(widths))


def _tbl_dir(rows, language):
    """English tables keep their logical column order; Arabic ones read right to left."""
    return rows if language == "en" else _rtl(rows)


def _money(value):
    """Same number style as the app: 4,500.00 (thousands separator, two decimals)."""
    try:
        return format(float(value or 0), ",.2f")
    except (TypeError, ValueError):
        return str(value)


def _qty(value):
    """Show 2 instead of 2.0, keep 1.5 as it is."""
    try:
        d = Decimal(str(value))
        if d == d.to_integral_value():
            return str(int(d))
        return format(d.normalize(), "f")
    except (InvalidOperation, ValueError):
        return str(value)


def upsert_part(name, qty_delta, unit_cost=None, min_qty=None):
    """Add a part or move its quantity. Positive tops up, negative issues from stock."""
    name = (name or "").strip()
    if not name:
        return None
    try:
        qty_delta = Decimal(str(qty_delta))
    except (InvalidOperation, TypeError, ValueError):
        return None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        row = conn.execute("SELECT id, quantity FROM parts WHERE tenant_id=? AND lower(trim(name))=lower(?)",
                           (tenant_id(), name)).fetchone()
        if row:
            new_qty = float(Decimal(str(row[1])) + qty_delta)
            conn.execute("""UPDATE parts SET quantity=?, unit_cost=COALESCE(?, unit_cost),
                            min_quantity=COALESCE(?, min_quantity), updated_at=? WHERE id=? AND tenant_id=?""",
                         (new_qty, float(unit_cost) if unit_cost is not None else None,
                          float(min_qty) if min_qty is not None else None, now, row[0], tenant_id()))
            return row[0], Decimal(str(new_qty)), False
        cur = conn.execute("""INSERT INTO parts(name,quantity,unit_cost,min_quantity,updated_at,tenant_id)
                              VALUES(?,?,?,?,?,?)""",
                           (name, float(qty_delta), float(unit_cost or 0),
                            float(min_qty or 0), now, tenant_id()))
        return cur.lastrowid, Decimal(str(qty_delta)), True


def list_parts():
    with db() as conn:
        return conn.execute("""SELECT id,name,quantity,unit_cost,min_quantity,updated_at
                               FROM parts WHERE tenant_id=? ORDER BY name""", (tenant_id(),)).fetchall()


def parts_text(rows):
    if not rows:
        return ("المخزون فاضي لسه.\n\n"
                "أضف قطعة: /part كونتاكتور 40A | 5 | 850\n"
                "(الاسم | الكمية | تكلفة الوحدة، وتقدر تضيف | الحد الأدنى في الآخر)")
    total_value = Decimal("0")
    low = []
    lines = [f"🧰 قطع الغيار ({_ar_count(len(rows), 'صنف واحد', 'صنفين', 'أصناف')})\n"]
    for r in rows:
        qty = Decimal(str(r[2]))
        cost = Decimal(str(r[3]))
        min_qty = Decimal(str(r[4]))
        value = qty * cost
        total_value += value
        flag = " ⚠️" if qty <= min_qty else ""
        if flag:
            low.append(f"{r[1]} ({_qty(qty)})")
        lines.append(f"{r[1]} | الكمية: {_qty(qty)} | التكلفة: {cost:,.2f} | القيمة: {value:,.2f}{flag}")
    lines.append(f"\nقيمة المخزون: {total_value:,.2f} جنيه")
    if low:
        lines.append(f"⚠️ تحت الحد الأدنى: {', '.join(low)}")
    lines.append("\n/part الاسم | الكمية | التكلفة ← إضافة أو تزويد")
    lines.append("/use الاسم | الكمية ← صرف من المخزون")
    return "\n".join(lines)


async def parts_command(update, context):
    text = parts_text(list_parts())
    chunks = [text[i:i+3800] for i in range(0, len(text), 3800)]
    for index, chunk in enumerate(chunks):
        await send_reply(update, context, chunk,
                         reply_markup=get_main_menu(context) if index == len(chunks)-1 else None)


async def part_add_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /part الاسم | الكمية | التكلفة | الحد الأدنى\nمثال: /part كونتاكتور 40A | 5 | 850 | 2")
        return
    fields = [f.strip() for f in " ".join(context.args).split("|")]
    if len(fields) < 2:
        await send_reply(update, context, "لازم الاسم والكمية، والصيغة: /part الاسم | الكمية | التكلفة")
        return
    try:
        qty = Decimal(fields[1].replace(",", ""))
        cost = Decimal(fields[2].replace(",", "")) if len(fields) > 2 and fields[2] else None
        min_qty = Decimal(fields[3].replace(",", "")) if len(fields) > 3 and fields[3] else None
        if qty <= 0 or (cost is not None and cost < 0) or (min_qty is not None and min_qty < 0):
            raise ValueError
    except (InvalidOperation, ValueError):
        await send_reply(update, context, "الكمية والتكلفة لازم أرقام صحيحة. مثال: /part كونتاكتور 40A | 5 | 850")
        return
    part_id, new_qty, created = upsert_part(fields[0], qty, cost, min_qty)
    if not part_id:
        await send_reply(update, context, "اكتب اسم القطعة.")
        return
    action = "اتضافت" if created else "اتزودت"
    await send_reply(update, context, f"تم: {fields[0]} {action}. الكمية الحالية: {_qty(new_qty)}",
                     reply_markup=get_main_menu(context))


async def part_use_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /use الاسم | الكمية\nمثال: /use كونتاكتور 40A | 2")
        return
    fields = [f.strip() for f in " ".join(context.args).split("|")]
    if len(fields) < 2:
        await send_reply(update, context, "لازم الاسم والكمية، الصيغة: /use الاسم | الكمية")
        return
    try:
        qty = Decimal(fields[1].replace(",", ""))
        if qty <= 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        await send_reply(update, context, "الكمية لازم رقم أكبر من صفر.")
        return
    match = [r for r in list_parts() if r[1].strip().lower() == fields[0].strip().lower()]
    if not match:
        await send_reply(update, context, f"مفيش قطعة بالاسم ده في المخزون: {fields[0]}")
        return
    current = Decimal(str(match[0][2]))
    if qty > current:
        await send_reply(update, context, f"المتاح من {match[0][1]} هو {_qty(current)} بس.")
        return
    part_id, new_qty, _ = upsert_part(fields[0], -qty)
    warn = " ⚠️ وصلت للحد الأدنى" if new_qty <= Decimal(str(match[0][4])) else ""
    await send_reply(update, context, f"تم صرف {_qty(qty)} من {match[0][1]}. المتبقي: {_qty(new_qty)}{warn}",
                     reply_markup=get_main_menu(context))


PHOTO_PROMPT = """أنت مساعد فني لمكتب صيانة كهربائية في مصر. بص على الصورة وطلّع منها بند عرض سعر.
رد بـ JSON فقط، من غير أي كلام قبله أو بعده، بالشكل ده:
{"name": "اسم القطعة أو البند بالعربي", "description": "وصف فني مختصر يصلح لعرض سعر", "unit": "قطعة", "suggested_price": 0, "notes": "ملاحظة فنية أو حاجة محتاجة تأكيد"}
قواعد: لو الطراز مش واضح اكتب اللي شايفه واذكر في notes إنه محتاج تأكيد. متخترعش أسعار؛ لو مش قادر تقدّر سيب suggested_price صفر.
"""


def _gemini_extract_text(data):
    chunks = []
    for step in data.get("steps", []):
        if step.get("type") == "model_output":
            for part in step.get("content", []):
                if part.get("type") == "text" and part.get("text"):
                    chunks.append(part["text"])
    return "\n".join(chunks).strip() or (data.get("output_text") or "").strip()


def _gemini_post_blocks(blocks, model):
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    payload = json.dumps({"model": model, "input": blocks}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY.strip()
    }, method="POST")
    with urllib.request.urlopen(req, timeout=90) as response:
        data = json.loads(response.read().decode("utf-8"))
    result = _gemini_extract_text(data)
    if not result:
        raise RuntimeError("وصل رد من Gemini لكن لم أستطع استخراج النص.")
    return result


def _gemini_friendly_error(errors):
    """رسالة عربي مفهومة بدل ما نرمي للمستخدم JSON الخدمة.

    المستخدم مش محتاج يشوف API_KEY_INVALID ولا اسم الموديل — محتاج يعرف يعمل إيه.
    """
    blob = " ".join(errors or [])
    low = blob.lower()
    if ("api_key_invalid" in low or "api key not valid" in low
            or "http 401" in low or "http 403" in low or "permission" in low):
        return ("خدمة الذكاء الاصطناعي مش متظبطة: مفتاح Gemini غلط أو مش متفعّل. "
                "حط مفتاح صحيح في ملف gemini_key.txt جنب البرنامج وشغّله تاني.")
    if "resource_exhausted" in low or "http 429" in low or "quota" in low:
        return "خدمة الذكاء الاصطناعي مشغولة دلوقتي (تجاوزنا الحد). جرّب تاني بعد شوية."
    if "http 404" in low or "not found" in low:
        return "موديل الذكاء الاصطناعي مش متاح لحسابك. جرّب تاني بعد شوية."
    if "http 5" in low:
        return "خدمة الذكاء الاصطناعي واقعة دلوقتي. جرّب تاني بعد شوية."
    return "خدمة الذكاء الاصطناعي مش رادة دلوقتي. جرّب تاني بعد شوية."


def _gemini_call_blocks(blocks):
    if not gemini_enabled():
        raise RuntimeError("مفتاح Gemini API غير مضبوط")
    models = [GEMINI_MODEL]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_MODEL:
        models.append(GEMINI_FALLBACK_MODEL)
    errors = []
    for model in models:
        for attempt, delay in enumerate((0, 1, 2)):
            if delay:
                time.sleep(delay)
            try:
                return _gemini_post_blocks(blocks, model)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:400]
                errors.append(f"{model}: HTTP {exc.code} {detail}")
                if exc.code not in (429, 500, 502, 503, 504):
                    break
                if attempt == 2:
                    break
            except (urllib.error.URLError, TimeoutError) as exc:
                errors.append(f"{model}: {exc}")
                if attempt == 2:
                    break
            except Exception as exc:
                raise RuntimeError(_gemini_friendly_error([str(exc)])) from exc
    raise RuntimeError(_gemini_friendly_error(errors))


def _parse_json_block(text):
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("مفيش JSON في الرد")
    return json.loads(cleaned[start:end+1])


async def photo_start(update, context):
    if not can_create_quote(tenant_id()):
        await send_reply(update, context, plan_blocked_message(tenant_id()), reply_markup=get_main_menu(context))
        return ConversationHandler.END
    if not gemini_enabled():
        await send_reply(update, context,
            "تحليل الصور محتاج مفتاح Gemini. ضيف GEMINI_API_KEY وشغّل البوت تاني.",
            reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, "ببص على الصورة وأجهزلك البند... ⏳")
    try:
        photo = update.message.photo[-1]
        telegram_file = await photo.get_file()
        raw = await telegram_file.download_as_bytearray()
        image_b64 = base64.b64encode(bytes(raw)).decode("ascii")
        answer = await asyncio.to_thread(_gemini_call_blocks, [
            {"type": "text", "text": PHOTO_PROMPT},
            {"type": "image", "data": image_b64, "mime_type": "image/jpeg"},
        ])
        item = _parse_json_block(answer)
    except Exception as exc:
        await send_reply(update, context, f"مقدرتش أقرا الصورة: {str(exc)[:400]}",
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    context.user_data["photo_item"] = {
        "name": str(item.get("name") or "قطعة").strip(),
        "description": str(item.get("description") or "").strip(),
        "unit": str(item.get("unit") or "قطعة").strip(),
        "suggested_price": item.get("suggested_price") or 0,
        "notes": str(item.get("notes") or "").strip(),
    }
    entry = context.user_data["photo_item"]
    lines = [f"🔎 {entry['name']}"]
    if entry["description"]:
        lines.append(f"الوصف: {entry['description']}")
    if entry["notes"]:
        lines.append(f"ملاحظة: {entry['notes']}")
    if entry["suggested_price"]:
        try:
            lines.append(f"سعر مقترح: {Decimal(str(entry['suggested_price'])):,.2f} جنيه")
        except (InvalidOperation, ValueError):
            pass
    lines.append("\nالكمية كام؟ اكتب رقم، أو 1 لو واحدة.")
    await send_reply(update, context, "\n".join(lines))
    return PHOTO_QTY


async def photo_qty(update, context):
    try:
        qty = Decimal(update.message.text.strip().replace(",", ""))
        if not qty.is_finite() or qty <= 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        await send_reply(update, context, "اكتب كمية صحيحة أكبر من صفر:")
        return PHOTO_QTY
    context.user_data["photo_qty"] = qty
    entry = context.user_data.get("photo_item", {})
    hint = ""
    if entry.get("suggested_price"):
        try:
            hint = f"\n(المقترح: {Decimal(str(entry['suggested_price'])):,.2f} جنيه)"
        except (InvalidOperation, ValueError):
            hint = ""
    await send_reply(update, context, f"سعر البيع للوحدة بالجنيه؟{hint}")
    return PHOTO_PRICE


async def photo_price(update, context):
    try:
        price = Decimal(update.message.text.strip().replace(",", ""))
        if not price.is_finite() or price <= 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        await send_reply(update, context, "اكتب سعر صحيح أكبر من صفر:")
        return PHOTO_PRICE
    context.user_data["photo_price"] = price
    customers = get_customers()
    if not customers:
        clear_flow_data(context)
        await send_reply(update, context, "مفيش عملاء مسجلين. أضف عميل الأول.", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل:\n" +
                     "\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers[-40:]))
    return PHOTO_CUSTOMER


async def photo_customer(update, context):
    try:
        customer_id = int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID صحيح:")
        return PHOTO_CUSTOMER
    customer = get_customer(customer_id)
    if not customer:
        await send_reply(update, context, "العميل غير موجود. اكتب ID صحيح:")
        return PHOTO_CUSTOMER
    entry = context.user_data.get("photo_item", {})
    qty = context.user_data.get("photo_qty", Decimal("1"))
    price = context.user_data.get("photo_price", Decimal("0"))
    description = entry.get("name") or "قطعة"
    if entry.get("description"):
        description = f"{description} - {entry['description']}"
    items = [{"description": description, "quantity": qty, "unit_price": price, "cost": Decimal("0")}]
    qdate = datetime.now().strftime("%Y-%m-%d %H:%M")
    quote_id, total = save_quote(customer[0], items, qdate)
    margin_line = ""
    caption = (f"تم حفظ عرض السعر رقم {quote_id} ✅\nالعميل: {customer[2]}\n"
               f"البند: {description}\nالكمية: {_qty(qty)} × {price:,.2f}\nالإجمالي: {total:,.2f} جنيه")
    try:
        pdf = create_quote_pdf(customer, quote_id, items, qdate, total, language="ar")
        await update.message.reply_document(document=pdf, filename=f"Quotation_{quote_id}.pdf", caption=caption)
    except Exception as pdf_error:
        await send_reply(update, context, f"{caption}\n(بدون PDF: {str(pdf_error)[:160]})")
    clear_flow_data(context)
    await send_reply(update, context, "رجعناك للقائمة الرئيسية.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def maintenance_signature(update, context):
    report = context.user_data.get("maint_saved_report")
    customer = context.user_data.get("maint_customer")
    if not report or not customer:
        clear_flow_data(context)
        await send_reply(update, context, "انتهت صلاحية العملية. ابدأ تقرير صيانة جديد.", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    answer = (update.message.text or "").strip()
    if answer in ("تخطي", "تخطى", "skip", "لا"):
        await finish_maintenance_report(update, context, customer, report, None)
        return ConversationHandler.END
    if not update.message.photo:
        await send_reply(update, context, "ابعت صورة توقيع العميل، أو اكتب «تخطي» عشان تكمّل من غير توقيع.")
        return MAINT_SIGNATURE
    try:
        photo = update.message.photo[-1]
        telegram_file = await photo.get_file()
        raw = await telegram_file.download_as_bytearray()
        signatures = SIGNATURE_DIR
        signatures.mkdir(parents=True, exist_ok=True)
        path = signatures / f"report_{report[0]}.jpg"
        path.write_bytes(bytes(raw))
        set_report_signature(report[0], str(path))
    except Exception as exc:
        await send_reply(update, context, f"تعذر حفظ التوقيع: {str(exc)[:200]}. هبعت التقرير من غير توقيع.")
        await finish_maintenance_report(update, context, customer, report, None)
        return ConversationHandler.END
    await finish_maintenance_report(update, context, customer, report, str(path))
    return ConversationHandler.END


async def finish_maintenance_report(update, context, customer, report, signature_path):
    try:
        pdf = create_maintenance_pdf(customer, report, signature_path=signature_path)
        caption = "تم حفظ تقرير الصيانة وإرساله ✅"
        if signature_path:
            caption += "\nمع توقيع العميل."
        await update.message.reply_document(document=pdf, filename=f"Maintenance_{report[0]}.pdf", caption=caption)
    except Exception as pdf_error:
        r = report
        await send_reply(update, context,
            f"تم حفظ تقرير الصيانة رقم {r[0]} ✅ (بدون PDF: {str(pdf_error)[:160]})\n"
            f"المعدة: {r[1]}\nالعطل: {r[2]}\nالإصلاح: {r[3]}\nقطع الغيار: {r[4] or '-'}\nالمسؤول: {r[5] or '-'}")
    clear_flow_data(context)
    await send_reply(update, context, "رجعناك للقائمة الرئيسية.", reply_markup=get_main_menu(context))


def weekly_summary(tenant, days=7):
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    with db() as conn:
        def one(sql, params):
            row = conn.execute(sql, params).fetchone()
            return row[0] if row and row[0] is not None else 0
        data = {
            "quotes_count": one("SELECT COUNT(*) FROM quote_headers WHERE tenant_id=? AND quote_date>=?", (tenant, since)),
            "quotes_total": Decimal(str(one("SELECT COALESCE(SUM(total),0) FROM quote_headers WHERE tenant_id=? AND quote_date>=?", (tenant, since)))),
            "invoices_count": one("SELECT COUNT(*) FROM invoices WHERE tenant_id=? AND invoice_date>=?", (tenant, since)),
            "invoices_total": Decimal(str(one("SELECT COALESCE(SUM(total),0) FROM invoices WHERE tenant_id=? AND invoice_date>=?", (tenant, since)))),
            "collected": Decimal(str(one("SELECT COALESCE(SUM(amount),0) FROM invoice_payments WHERE tenant_id=? AND payment_date>=?", (tenant, since)))),
            "expenses": Decimal(str(one("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE tenant_id=? AND expense_date>=?", (tenant, since)))),
            "reports": one("SELECT COUNT(*) FROM maintenance_reports WHERE tenant_id=? AND report_date>=?", (tenant, since)),
            "arrears": Decimal(str(one("""SELECT COALESCE(SUM(i.total - COALESCE(
                        (SELECT SUM(p.amount) FROM invoice_payments p WHERE p.invoice_id=i.id),0)),0)
                        FROM invoices i WHERE i.tenant_id=? AND i.status!='paid'""", (tenant,)))),
            "open_invoices": one("SELECT COUNT(*) FROM invoices WHERE tenant_id=? AND status!='paid'", (tenant,)),
        }
    data["net"] = data["collected"] - data["expenses"]
    return data


def _month_keys(months=6):
    """مفاتيح الشهور من الشهر الحالي ورجع لورا (الأحدث الأول)."""
    today = datetime.now()
    keys = []
    for i in range(0, months):
        year, month = today.year, today.month - i
        while month <= 0:
            month += 12
            year -= 1
        keys.append("%04d-%02d" % (year, month))
    return keys


def financial_overview(tenant=None, months=6):
    """صورة مالية للشركة: الإجماليات، آخر ٦ شهور، وأكبر العملاء."""
    tenant = int(tenant if tenant is not None else tenant_id())
    with db() as conn:
        def one(sql, params=()):
            row = conn.execute(sql, params).fetchone()
            return Decimal(str(row[0])) if row and row[0] is not None else Decimal("0")
        totals = {
            "quotes_total": one("SELECT COALESCE(SUM(total),0) FROM quote_headers WHERE tenant_id=?", (tenant,)),
            "invoices_total": one("SELECT COALESCE(SUM(total),0) FROM invoices WHERE tenant_id=?", (tenant,)),
            "collected": one("SELECT COALESCE(SUM(amount),0) FROM invoice_payments WHERE tenant_id=?", (tenant,)),
            "expenses": one("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE tenant_id=?", (tenant,)),
        }
        totals["outstanding"] = totals["invoices_total"] - totals["collected"]
        totals["net"] = totals["collected"] - totals["expenses"]
        monthly = []
        for key in _month_keys(months):
            monthly.append({
                "month": key,
                "invoices": float(one("SELECT COALESCE(SUM(total),0) FROM invoices "
                                      "WHERE tenant_id=? AND substr(invoice_date,1,7)=?", (tenant, key))),
                "collected": float(one("SELECT COALESCE(SUM(amount),0) FROM invoice_payments "
                                       "WHERE tenant_id=? AND substr(payment_date,1,7)=?", (tenant, key))),
                "expenses": float(one("SELECT COALESCE(SUM(amount),0) FROM expenses "
                                      "WHERE tenant_id=? AND substr(expense_date,1,7)=?", (tenant, key))),
            })
        rows = conn.execute(
            """SELECT c.company, c.name, COALESCE(SUM(i.total),0) AS total, COUNT(*) AS invoices
               FROM invoices i JOIN customers c ON c.id=i.customer_id
               WHERE i.tenant_id=? GROUP BY i.customer_id ORDER BY total DESC LIMIT 5""",
            (tenant,)).fetchall()
    return {
        "all_time": {key: float(value) for key, value in totals.items()},
        "monthly": monthly,
        "top_customers": [{"customer": " - ".join(x for x in (r[0], r[1]) if x) or "غير مسجل",
                           "total": float(r[2] or 0), "invoices": r[3]} for r in rows],
    }


def weekly_text(data, days=7):
    if not any((data["quotes_count"], data["invoices_count"], data["reports"],
                data["collected"], data["expenses"])):
        return ""
    lines = [f"📅 ملخص آخر {('٧' if days == 7 else days)} أيام\n"]
    lines.append(f"عروض أسعار: {_ar_count(data['quotes_count'], 'عرض واحد', 'عرضين', 'عروض')}"
                 + (f" بقيمة {data['quotes_total']:,.2f} جنيه" if data["quotes_count"] else ""))
    lines.append(f"فواتير صادرة: {_ar_count(data['invoices_count'], 'فاتورة واحدة', 'فاتورتين', 'فواتير')}"
                 + (f" بقيمة {data['invoices_total']:,.2f} جنيه" if data["invoices_count"] else ""))
    lines.append(f"تحصيلات: {data['collected']:,.2f} جنيه")
    lines.append(f"مصروفات: {data['expenses']:,.2f} جنيه")
    lines.append(f"الصافي: {data['net']:,.2f} جنيه")
    lines.append(f"تقارير صيانة: {_ar_count(data['reports'], 'تقرير واحد', 'تقريرين', 'تقارير')}")
    if data["open_invoices"]:
        lines.append(f"\nعلى الحساب: {data['arrears']:,.2f} جنيه على "
                     f"{_ar_count(data['open_invoices'], 'فاتورة مفتوحة', 'فاتورتين مفتوحتين', 'فواتير مفتوحة')}.")
        lines.append("اكتب /due تشوف التفاصيل و/remind تجهز رسالة تذكير.")
    else:
        lines.append("\nمفيش فواتير مفتوحة، كل حاجة محصّلة ✅")
    return "\n".join(lines)


async def weekly_command(update, context):
    text = weekly_text(weekly_summary(tenant_id())) or "مفيش نشاط في آخر ٧ أيام."
    await send_reply(update, context, text, reply_markup=get_main_menu(context))


def workspace_owners():
    with db() as conn:
        return conn.execute("""SELECT m.telegram_user_id, m.workspace_id FROM workspace_members m
                               WHERE m.role='owner'""").fetchall()


async def weekly_loop(application):
    """Send the owner a weekly summary without any extra dependency."""
    day = int(os.getenv("MAINTPRO_WEEKLY_DAY", "4"))      # 4 = Friday
    hour = int(os.getenv("MAINTPRO_WEEKLY_HOUR", "18"))
    while True:
        try:
            now = datetime.now()
            ahead = (day - now.weekday()) % 7
            target = (now + timedelta(days=ahead)).replace(hour=hour, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=7)
            await asyncio.sleep(max(60, (target - now).total_seconds()))
            for user_id, workspace_id in workspace_owners():
                try:
                    text = weekly_text(weekly_summary(workspace_id))
                    if text:
                        await application.bot.send_message(chat_id=int(user_id), text=text)
                except Exception:
                    continue
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(3600)



# ===================== 🔁 العقود والصيانة الدورية =====================
def _today_day():
    return datetime.now().date()


def _parse_day(value):
    text = str(value or "").strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except Exception:
        return None


def _days_left(value):
    day = _parse_day(value)
    return None if day is None else (day - _today_day()).days


def _due_status(value):
    days = _days_left(value)
    if days is None:
        return "تاريخ غير معروف"
    if days < 0:
        return f"متأخر {abs(days)} يوم"
    if days == 0:
        return "مستحق النهاردة"
    return f"باقي {days} يوم"


def _contract_who(row):
    return " - ".join(x for x in (row[10], row[11]) if x) or "غير مسجل"


def _contract_head(row):
    return f"#{row[0]} | {_contract_who(row)} | {_pdf_value(row[3])} | {row[5]} ({_due_status(row[5])})"


CONTRACT_FIELDS = ("c.id,c.customer_id,c.site,c.equipment,c.frequency_days,c.next_due,"
                   "c.visit_value,c.notes,c.active,c.last_done,cu.company,cu.name,cu.phone,"
                   "c.technician_id,c.technician")


def contracts_by_workspace(workspace_id, active_only=True):
    sql = (f"SELECT {CONTRACT_FIELDS} FROM contracts c JOIN customers cu ON cu.id=c.customer_id "
           "WHERE c.tenant_id=?")
    if active_only:
        sql += " AND c.active=1"
    sql += " ORDER BY c.next_due, c.id"
    with db() as conn:
        return conn.execute(sql, (int(workspace_id),)).fetchall()


def list_contracts(active_only=True):
    return contracts_by_workspace(tenant_id(), active_only)


def contracts_for_customer(customer_id, active_only=True):
    sql = (f"SELECT {CONTRACT_FIELDS} FROM contracts c JOIN customers cu ON cu.id=c.customer_id "
           "WHERE c.tenant_id=? AND c.customer_id=?")
    if active_only:
        sql += " AND c.active=1"
    sql += " ORDER BY c.next_due, c.id"
    with db() as conn:
        return conn.execute(sql, (tenant_id(), int(customer_id))).fetchall()


def get_contract(contract_id):
    try:
        cid = int(str(contract_id).strip())
    except (TypeError, ValueError):
        return None
    with db() as conn:
        return conn.execute(f"SELECT {CONTRACT_FIELDS} FROM contracts c JOIN customers cu ON cu.id=c.customer_id "
                            "WHERE c.id=? AND c.tenant_id=?", (cid, tenant_id())).fetchone()


def add_contract(customer_id, site, equipment, frequency_days, next_due, visit_value=0, notes=""):
    with db() as conn:
        cur = conn.execute("""INSERT INTO contracts
            (tenant_id,customer_id,site,equipment,frequency_days,next_due,visit_value,notes,active,created_at)
            VALUES(?,?,?,?,?,?,?,?,1,?)""",
            (tenant_id(), int(customer_id), site, equipment, max(1, int(frequency_days)), next_due,
             float(visit_value or 0), notes, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        return cur.lastrowid


def set_contract_active(contract_id, active):
    try:
        cid = int(str(contract_id).strip())
    except (TypeError, ValueError):
        return False
    with db() as conn:
        cur = conn.execute("UPDATE contracts SET active=? WHERE id=? AND tenant_id=?",
                           (1 if active else 0, cid, tenant_id()))
        return cur.rowcount > 0


def advance_contract(contract_id, done_day=None):
    """ترحيل العقد للزيارة الجاية بعد تسجيل الزيارة."""
    row = get_contract(contract_id)
    if not row:
        return None
    freq = max(1, int(row[4] or 30))
    done = _parse_day(done_day) or _today_day()
    base = _parse_day(row[5]) or done
    next_due = base + timedelta(days=freq)
    while next_due <= done:
        next_due += timedelta(days=freq)
    with db() as conn:
        conn.execute("UPDATE contracts SET next_due=?, last_done=? WHERE id=? AND tenant_id=?",
                     (next_due.strftime("%Y-%m-%d"), done.strftime("%Y-%m-%d"), int(row[0]), tenant_id()))
    return next_due.strftime("%Y-%m-%d")


def contracts_split(rows, notice_days=7):
    overdue, soon = [], []
    for row in rows:
        days = _days_left(row[5])
        if days is None:
            continue
        if days < 0:
            overdue.append(row)
        elif days <= notice_days:
            soon.append(row)
    return overdue, soon


def contracts_text(notice_days=7):
    rows = list_contracts()
    if not rows:
        return ("مفيش عقود صيانة دورية مسجلة لحد دلوقتي.\n\n"
                "من «🔁 العقود والصيانة الدورية» اختار «➕ عقد جديد»، وحدد العميل والمعدات وكل قد إيه الزيارة.\n"
                "من ساعتها البوت ينبهك لوحده قبل كل زيارة، ويرحّل العقد بعد ما تسجلها.")
    overdue, soon = contracts_split(rows, notice_days)
    lines = [f"🔁 العقود والصيانة الدورية — {len(rows)} عقد شغّال"]
    if overdue:
        lines.append(f"\n⚠️ متأخرة ({len(overdue)}):")
        lines += ["• " + _contract_head(r) for r in overdue[:15]]
    if soon:
        lines.append(f"\n⏰ مستحقة خلال {notice_days} يوم ({len(soon)}):")
        lines += ["• " + _contract_head(r) for r in soon[:15]]
    coming = [r for r in rows if (_days_left(r[5]) is not None and _days_left(r[5]) > notice_days)]
    if coming:
        lines.append(f"\n📅 قادمة ({len(coming)}):")
        lines += ["• " + _contract_head(r) for r in coming[:10]]
    if not overdue and not soon:
        lines.append("\nتمام، مفيش زيارة متأخرة ولا مستحقة قريب.")
    lines.append("\n/contract رقم ← تفاصيل عقد\n/done رقم ← سجلت الزيارة، يترحّل للجاية تلقائيًا\n/stopcontract رقم ← إيقاف العقد")
    return "\n".join(lines)


def contract_detail_text(row):
    freq = int(row[4] or 30)
    lines = [
        f"🔁 عقد رقم {row[0]}",
        f"العميل: {_contract_who(row)}",
        f"الهاتف: {_pdf_value(row[12])}",
        f"الموقع: {_pdf_value(row[2])}",
        f"المعدات: {_pdf_value(row[3])}",
        f"الدورية: كل {freq} يوم",
        f"الزيارة الجاية: {row[5]} ({_due_status(row[5])})",
        f"آخر زيارة: {row[9] or 'لسه مسجلتش'}",
    ]
    if row[6]:
        lines.append(f"قيمة الزيارة: {float(row[6]):,.2f} جنيه")
    if row[7]:
        lines.append(f"ملاحظات: {row[7]}")
    if not row[8]:
        lines.append("الحالة: موقوف")
    return "\n".join(lines)


def contract_alert_text(rows, notice_days=7):
    overdue, soon = contracts_split(rows, notice_days)
    if not overdue and not soon:
        return ""
    lines = ["🔁 تنبيه الصيانة الدورية"]
    if overdue:
        lines.append(f"\n⚠️ متأخرة ({len(overdue)}):")
        lines += ["• " + _contract_head(r) for r in overdue[:20]]
    if soon:
        lines.append(f"\n⏰ جاية خلال {notice_days} يوم ({len(soon)}):")
        lines += ["• " + _contract_head(r) for r in soon[:20]]
    lines.append("\n/done رقم بعد الزيارة يترحّل لوحده، و/contract رقم للتفاصيل.")
    return "\n".join(lines)


def _parse_when(raw):
    text = str(raw or "").strip()
    today = _today_day()
    if text in {"النهاردة", "اليوم", "today"}:
        return today
    if text in {"بكرة", "بكره", "غدا", "غداً", "tomorrow"}:
        return today + timedelta(days=1)
    if text in {"الأسبوع الجاي", "الاسبوع الجاي", "الأسبوع القادم", "الاسبوع القادم"}:
        return today + timedelta(days=7)
    if text in {"الشهر الجاي", "الشهر القادم"}:
        return today + timedelta(days=30)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except Exception:
            continue
    return None


def contracts_keyboard():
    return ReplyKeyboardMarkup([["➕ عقد جديد"], ["↩️ رجوع للقائمة الرئيسية"]],
                               resize_keyboard=True)


async def contracts_command(update, context):
    if not plan_allows(tenant_id(), "contracts"):
        await send_reply(update, context, plan_feature_blocked_message(tenant_id(), "contracts"),
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, contracts_text(), reply_markup=contracts_keyboard())
    return ConversationHandler.END


async def back_to_main(update, context):
    await send_reply(update, context, "القائمة الرئيسية:", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def contract_detail_command(update, context):
    args = context.args or []
    if not args:
        await send_reply(update, context, "اكتب: /contract رقم العقد", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    row = get_contract(args[0])
    if not row:
        await send_reply(update, context, "مفيش عقد بالرقم ده في مساحة العمل دي.", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, contract_detail_text(row), reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def contract_done_command(update, context):
    args = context.args or []
    if not args:
        await send_reply(update, context, "اكتب: /done رقم العقد", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    row = get_contract(args[0])
    if not row:
        await send_reply(update, context, "مفيش عقد بالرقم ده في مساحة العمل دي.", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    new_due = advance_contract(row[0])
    await send_reply(update, context,
        f"تم تسجيل زيارة العقد #{row[0]} ✅\n"
        f"الزيارة الجاية: {new_due} (كل {int(row[4] or 30)} يوم).",
        reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def contract_stop_command(update, context):
    args = context.args or []
    if not args:
        await send_reply(update, context, "اكتب: /stopcontract رقم العقد", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    if set_contract_active(args[0], False):
        await send_reply(update, context, f"تم إيقاف العقد #{args[0]}. بياناته لسه موجودة وترجع بأمر واحد.",
                         reply_markup=get_main_menu(context))
    else:
        await send_reply(update, context, "مفيش عقد بالرقم ده في مساحة العمل دي.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def contract_new_start(update, context):
    if not plan_allows(tenant_id(), "contracts"):
        await send_reply(update, context, plan_feature_blocked_message(tenant_id(), "contracts"),
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    customers = get_customers()
    if not customers:
        await send_reply(update, context, "أضف عميل الأول من «➕ إضافة عميل».",
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    context.user_data["contract"] = {}
    body = "\n".join(f"{c[0]} - {_pdf_value(c[1])} - {_pdf_value(c[2])}" for c in customers[:60])
    await send_reply(update, context, "اختار العميل: اكتب ID من اللستة:\n\n" + body)
    return CONTRACT_CUSTOMER


async def contract_customer(update, context):
    try:
        cid = int((update.message.text or "").strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID العميل بالأرقام:")
        return CONTRACT_CUSTOMER
    customer = get_customer(cid)
    if not customer:
        await send_reply(update, context, "العميل مش موجود. اكتب ID صحيح:")
        return CONTRACT_CUSTOMER
    context.user_data["contract"] = {"customer": customer}
    await send_reply(update, context,
        "اكتب الموقع أو الفرع اللي فيه المعدات (مثال: مصنع برج العرب - خط 2).\n"
        "أو اكتب «نفس العنوان» لو هو نفس عنوان العميل.")
    return CONTRACT_SITE


async def contract_site(update, context):
    text = (update.message.text or "").strip()
    data = context.user_data.get("contract") or {}
    customer = data.get("customer")
    if not customer:
        await send_reply(update, context, "البيانات ضاعت، ابدأ من «➕ عقد جديد».", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    if text in {"نفس العنوان", "نفس عنوان العميل"}:
        text = customer[4] or ""
    data["site"] = text
    context.user_data["contract"] = data
    await send_reply(update, context, "اكتب المعدات المشمولة في العقد (مثال: لوحة توزيع + 2 موتور مياه):")
    return CONTRACT_EQUIP


async def contract_equip(update, context):
    data = context.user_data.get("contract") or {}
    data["equipment"] = (update.message.text or "").strip()
    context.user_data["contract"] = data
    await send_reply(update, context,
        "كل قد إيه الزيارة الدورية؟\n\n"
        "1 - شهري (30 يوم)\n2 - كل 3 شهور (90 يوم)\n3 - كل 6 شهور (180 يوم)\n4 - سنوي (365 يوم)\n\n"
        "اكتب الرقم، أو اكتب عدد الأيام بنفسك (مثال: 45).")
    return CONTRACT_FREQ


async def contract_freq(update, context):
    raw = (update.message.text or "").strip()
    mapping = {"1": 30, "2": 90, "3": 180, "4": 365}
    first = raw.split()[0] if raw.split() else ""
    days = mapping.get(first)
    if days is None:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if digits and len(digits) <= 4:
            days = int(digits)
    if not days or days < 1:
        await send_reply(update, context, "اكتب 1 أو 2 أو 3 أو 4، أو عدد أيام صحيح (مثال: 45):")
        return CONTRACT_FREQ
    data = context.user_data.get("contract") or {}
    data["frequency"] = max(1, days)
    context.user_data["contract"] = data
    await send_reply(update, context,
        "أول زيارة إمتى؟ اكتب التاريخ زي 2026-12-20، أو اكتب «بكرة» أو «الأسبوع الجاي» أو «الشهر الجاي».")
    return CONTRACT_DATE


async def contract_date(update, context):
    day = _parse_when(update.message.text)
    if day is None:
        await send_reply(update, context, "التاريخ مش واضح. اكتبه زي 2026-12-20، أو «بكرة» أو «الشهر الجاي»:")
        return CONTRACT_DATE
    data = context.user_data.get("contract") or {}
    data["next_due"] = day.strftime("%Y-%m-%d")
    context.user_data["contract"] = data
    await send_reply(update, context, "قيمة الزيارة بالجنيه؟ (اختياري، اكتب «تخطي» لو مش عايز تسجلها)")
    return CONTRACT_VALUE


async def contract_value(update, context):
    raw = (update.message.text or "").strip()
    value = 0.0
    if raw not in {"تخطي", "تخطى", "skip", "-"}:
        try:
            value = float(raw.replace(",", "").strip())
        except ValueError:
            await send_reply(update, context, "اكتب رقم صحيح، أو «تخطي»:")
            return CONTRACT_VALUE
    data = context.user_data.get("contract") or {}
    customer = data.get("customer")
    if not customer:
        await send_reply(update, context, "البيانات ضاعت، ابدأ من «➕ عقد جديد».", reply_markup=get_main_menu(context))
        return ConversationHandler.END
    next_due = data.get("next_due") or _today_day().strftime("%Y-%m-%d")
    contract_id = add_contract(customer[0], data.get("site", ""), data.get("equipment", ""),
                               data.get("frequency", 30), next_due, value)
    row = get_contract(contract_id)
    context.user_data.pop("contract", None)
    await send_reply(update, context,
        "تم حفظ العقد ✅\n\n" + (contract_detail_text(row) if row else ""),
        reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def contract_cancel(update, context):
    context.user_data.pop("contract", None)
    await send_reply(update, context, "تم إلغاء إنشاء العقد.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def notify_loop(application):
    """بيفرّغ طابور الإشعارات اللي الواجهة بتكتب فيه (تعيين زيارة، تنبيه…)."""
    while True:
        try:
            await asyncio.sleep(15)
            with db() as conn:
                rows = conn.execute("SELECT id, user_id, text FROM notify_queue WHERE sent_at='' "
                                    "ORDER BY id LIMIT 20").fetchall()
            for row_id, user_id, text in rows:
                try:
                    await application.bot.send_message(chat_id=int(user_id), text=text)
                    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                except Exception as exc:
                    stamp = "failed: " + str(exc)[:80]
                with db() as conn:
                    conn.execute("UPDATE notify_queue SET sent_at=? WHERE id=?", (stamp, row_id))
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(60)


async def contract_loop(application):
    """تنبيه تلقائي يومي بالزيارات المستحقة، من غير أي تدخل."""
    hour = int(os.getenv("MAINTPRO_CONTRACT_HOUR", "9"))
    notice = int(os.getenv("MAINTPRO_CONTRACT_NOTICE_DAYS", "7"))
    while True:
        try:
            now = datetime.now()
            target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep(max(60, (target - now).total_seconds()))
            with db() as conn:
                owners = conn.execute("""SELECT m.telegram_user_id, m.workspace_id
                    FROM workspace_members m WHERE m.role='owner'""").fetchall()
            for user_id, workspace_id in owners:
                try:
                    text = contract_alert_text(contracts_by_workspace(workspace_id), notice)
                    if text:
                        await application.bot.send_message(chat_id=int(user_id), text=text)
                except Exception:
                    continue
            with db() as conn:
                staff = conn.execute("""SELECT telegram_user_id, workspace_id FROM workspace_members
                                        WHERE role='staff'""").fetchall()
            for user_id, workspace_id in staff:
                try:
                    text = staff_visits_text(workspace_id, user_id)
                    if text:
                        await application.bot.send_message(chat_id=int(user_id), text=text)
                except Exception:
                    continue
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(3600)


def save_local_backup(keep=4):
    """نسخة متسقة من القاعدة (sqlite backup API) — آمنة حتى لو البوت بيقرا ويكتب."""
    if not Path(DB_NAME).is_file():
        return None
    folder = Path(__file__).resolve().parent / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"maintpro_{datetime.now().strftime('%Y-%m-%d_%H-%M')}.db"
    try:
        source = sqlite3.connect(str(DB_NAME), timeout=30)
        dest = sqlite3.connect(str(target))
        try:
            with dest:
                source.backup(dest)
        finally:
            dest.close()
            source.close()
    except Exception:
        return None
    try:
        if not target.is_file() or target.stat().st_size == 0:
            return None
        check = sqlite3.connect(str(target))
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return None
        finally:
            check.close()
    except Exception:
        return None
    copies = sorted(folder.glob("maintpro_*.db"))
    for old in copies[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def backup_recipients():
    """مين يستلم نسخة القاعدة كاملة على تليجرام.

    MAINTPRO_BACKUP_CHAT_ID لو متظبط هو اللي يستلم.
    لو مش متظبط: بنبعت لصاحب مساحة العمل رقم 1 بس لما يكون فيه مساحة واحدة،
    عشان بيانات شركة متبعتش لصاحب شركة تانية لما تبقى فيه أكتر من مساحة.
    """
    explicit = os.getenv("MAINTPRO_BACKUP_CHAT_ID", "").strip()
    if explicit:
        ids = []
        for piece in explicit.replace(";", ",").split(","):
            piece = piece.strip()
            if piece.lstrip("-").isdigit():
                ids.append(int(piece))
        return ids
    try:
        with db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] or 0
            if count > 1:
                return []
            row = conn.execute("""SELECT telegram_user_id FROM workspace_members
                                  WHERE workspace_id=1 AND role='owner'""").fetchone()
        return [int(row[0])] if row else []
    except Exception:
        return []


async def backup_loop(application):
    day = int(os.getenv("MAINTPRO_BACKUP_DAY", "5"))      # 5 = Saturday
    hour = int(os.getenv("MAINTPRO_BACKUP_HOUR", "20"))
    while True:
        try:
            now = datetime.now()
            ahead = (day - now.weekday()) % 7
            target = (now + timedelta(days=ahead)).replace(hour=hour, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=7)
            await asyncio.sleep(max(60, (target - now).total_seconds()))
            local_copy = save_local_backup()
            if local_copy and Path(local_copy).is_file():
                for chat_id in backup_recipients():
                    try:
                        with open(local_copy, "rb") as handle:
                            await application.bot.send_document(
                                chat_id=int(chat_id), document=handle,
                                filename=f"maintpro_backup_{datetime.now().strftime('%Y-%m-%d')}.db",
                                caption="نسخة احتياطية أسبوعية تلقائية. احفظها بره السيرفر.")
                    except Exception:
                        continue
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(3600)


async def _post_init(application):
    # asyncio.ensure_future بدل application.create_task: نفس التشغيل من غير تحذير PTB
    for starter in (weekly_loop, backup_loop, contract_loop, notify_loop):
        try:
            asyncio.ensure_future(starter(application))
        except Exception:
            pass


async def payment_start(update, context):
    rows = overdue_invoices()
    if not rows:
        await send_reply(update, context, "مفيش فواتير عليها فلوس. كل حاجة محصّلة ✅",
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    lines = []
    for r in rows[:40]:
        who = " - ".join(x for x in (r["company"], r["name"]) if x) or "غير مسجل"
        lines.append(f"{r['id']} | {who} | متبقي {r['remaining']:,.2f} جنيه")
    await send_reply(update, context, "اكتب رقم الفاتورة اللي عايز تسجل عليها تحصيل:\n\n" + "\n".join(lines))
    return PAY_INVOICE


async def payment_invoice(update, context):
    try:
        invoice_id = int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب رقم فاتورة صحيح:")
        return PAY_INVOICE
    match = [r for r in overdue_invoices() if r["id"] == invoice_id]
    if not match:
        await send_reply(update, context, "مفيش فاتورة مفتوحة بالرقم ده. اكتب رقم صحيح:")
        return PAY_INVOICE
    r = match[0]
    context.user_data["pay_invoice"] = r
    await send_reply(update, context,
        f"الفاتورة {r['id']} عليها متبقي {r['remaining']:,.2f} جنيه.\n"
        "اكتب المبلغ اللي اتحصّل دلوقتي:")
    return PAY_AMOUNT


async def payment_amount(update, context):
    r = context.user_data.get("pay_invoice")
    if not r:
        clear_flow_data(context)
        await send_reply(update, context, "انتهت صلاحية العملية. ابدأ من «تسجيل تحصيل».",
                         reply_markup=get_main_menu(context))
        return ConversationHandler.END
    try:
        amount = Decimal(update.message.text.strip().replace(",", ""))
        if not amount.is_finite() or amount <= 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        await send_reply(update, context, "اكتب مبلغ صحيح أكبر من صفر:")
        return PAY_AMOUNT
    ok, message = record_payment(r["id"], amount, update.effective_user.id)
    clear_flow_data(context)
    await send_reply(update, context, message, reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def consultation_problem_photo(update, context):
    if not gemini_enabled():
        await send_reply(update, context, "تحليل الصور محتاج مفتاح Gemini. اكتب وصف المشكلة نصًا:")
        return CONSULT_PROBLEM
    await send_reply(update, context, "ببص على الصورة وأوصف المشكلة... ⏳")
    try:
        photo = update.message.photo[-1]
        telegram_file = await photo.get_file()
        raw = await telegram_file.download_as_bytearray()
        image_b64 = base64.b64encode(bytes(raw)).decode("ascii")
        prompt = ("أنت مهندس كهرباء خبير. اوصف المشكلة الفنية الظاهرة في الصورة وصفًا دقيقًا في 3 إلى 5 أسطر: "
                  "اللي شايفه بالظبط، السبب المحتمل، واللي محتاج يتقاس أو يتأكد عليه. "
                  "متخترعش أرقام أو مقاسات مش باينة. اكتب بالعربي.")
        answer = await asyncio.to_thread(_gemini_call_blocks, [
            {"type": "text", "text": prompt},
            {"type": "image", "data": image_b64, "mime_type": "image/jpeg"},
        ])
    except Exception as exc:
        await send_reply(update, context, f"مقدرتش أقرا الصورة: {str(exc)[:250]}\nاكتب وصف المشكلة نصًا:")
        return CONSULT_PROBLEM
    context.user_data["consultation"]["problem"] = answer[:2000]
    await send_reply(update, context, "الوصف اللي طلع من الصورة:\n\n" + answer[:1500])
    await send_reply(update, context, "ما درجة الاستعجال؟ اكتب: عادي / خلال أسبوع / عاجل / حالة طوارئ")
    return CONSULT_URGENCY


def ai_product_info(query, extra="", image_b64="", image_mime="image/jpeg"):
    """معلومات عن منتج/معدة/قطعة غيار بالذكاء الاصطناعي (Gemini)."""
    query = (query or "").strip()
    if not query and not image_b64:
        raise ValueError("اكتب اسم المنتج أو حط صورته.")
    if not gemini_enabled():
        raise RuntimeError("البحث بالذكاء الاصطناعي محتاج مفتاح Gemini. ضيف GEMINI_API_KEY وشغّل البرنامج تاني.")
    prompt = (
        "أنت مهندس صيانة خبير بتساعد فنيين في شركة صيانة. المستخدم بيسأل عن منتج أو معدة أو قطعة غيار.\n"
        "سؤال المستخدم: " + query[:600] + "\n"
        + (("سياق إضافي: " + extra[:400] + "\n") if extra else "")
        + "\nاكتب الرد بالعربي المصري المبسط في ست نقاط قصيرة، كل نقطة سطر واحد:\n"
        "١) المنتج ده إيه وبينفع في إيه.\n"
        "٢) أهم المواصفات أو المقاسات اللي محتاجها قبل الشراء.\n"
        "٣) أعطاله الشائعة وإزاي تتشخص بسرعة.\n"
        "٤) قطع الغيار أو البدائل اللي بتتطلب معاه.\n"
        "٥) نصيحة تركيب أو صيانة دورية.\n"
        "٦) تقدير سعري عام لو تعرفه، وقول إنه بيتغير حسب السوق والمورد.\n"
        "قواعد: لو مش متأكد من رقم أو معلومة اكتب «مش متأكد» بدل ما تخترع. متكتبش مقدمات ولا خاتمة. "
        "أقصى طول 220 كلمة."
    )
    blocks = [{"type": "text", "text": prompt}]
    if image_b64:
        blocks.append({"type": "image", "data": image_b64, "mime_type": image_mime or "image/jpeg"})
    return _gemini_call_blocks(blocks).strip()


def get_plan(code):
    with db() as conn:
        row = conn.execute("""SELECT code,name,price,duration_days,max_quotes,max_users,contracts,ai,active
                              FROM plans WHERE code=?""", (str(code or "").strip(),)).fetchone()
    if not row:
        return None
    return {"code": row[0], "name": row[1], "price": row[2], "duration_days": row[3],
            "max_quotes": row[4], "max_users": row[5], "contracts": row[6], "ai": row[7],
            "active": row[8]}


def list_plans(only_active=True):
    sql = "SELECT code,name,price,duration_days,max_quotes,max_users,contracts,ai,active FROM plans"
    if only_active:
        sql += " WHERE active=1"
    sql += " ORDER BY price, code"
    with db() as conn:
        rows = conn.execute(sql).fetchall()
    return [{"code": r[0], "name": r[1], "price": r[2], "duration_days": r[3],
             "max_quotes": r[4], "max_users": r[5], "contracts": r[6], "ai": r[7],
             "active": r[8]} for r in rows]


def current_subscription(tenant):
    today = datetime.now().strftime("%Y-%m-%d")
    with db() as conn:
        return conn.execute("""SELECT s.id,s.workspace_id,s.plan_code,s.starts_at,s.expires_at,
                                      s.status,s.source,s.note
                               FROM subscriptions s LEFT JOIN plans p ON p.code=s.plan_code
                               WHERE s.workspace_id=? AND s.status='active' AND s.expires_at>=?
                                 AND (COALESCE(s.source,'') <> 'signup_trial' OR s.expires_at>?)
                               ORDER BY CASE WHEN s.source='signup_trial' THEN 1 ELSE 0 END,
                                        COALESCE(p.price,0) DESC, s.expires_at DESC LIMIT 1""",
                            (int(tenant), today, today)).fetchone()


def grant_subscription(tenant, plan_code, days=None, source="manual", note=""):
    """تفعيل أو تمديد اشتراك. التمديد بيبدأ من آخر يوم في الاشتراك الحالي لو لسه ساري."""
    plan = get_plan(plan_code)
    if not plan:
        return None
    days = int(days or plan["duration_days"])
    base = datetime.now().date()
    current = current_subscription(tenant)
    if current and current[6] != "signup_trial":
        try:
            existing = datetime.strptime(current[4], "%Y-%m-%d").date()
            if existing > base:
                base = existing
        except ValueError:
            pass
    until = (base + timedelta(days=max(1, days))).strftime("%Y-%m-%d")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        conn.execute("""INSERT INTO subscriptions
            (workspace_id,plan_code,starts_at,expires_at,status,source,note,created_at)
            VALUES(?,?,?,?,'active',?,?,?)""",
            (int(tenant), plan["code"], base.strftime("%Y-%m-%d"), until, source, note, now))
        conn.execute("UPDATE workspaces SET plan='paid', paid_until=? WHERE id=?", (until, int(tenant)))
        if conn.execute("SELECT 1 FROM workspaces WHERE id=?", (int(tenant),)).fetchone() is None:
            conn.execute("INSERT OR IGNORE INTO workspaces(id,name,created_at,plan,paid_until) VALUES(?,?,?,'paid',?)",
                         (int(tenant), f"مساحة {tenant}", now, until))
    return until


def workspace_plan(tenant):
    with db() as conn:
        row = conn.execute("SELECT id, name, plan, paid_until, quote_limit FROM workspaces WHERE id=?",
                           (tenant,)).fetchone()
        used = conn.execute("SELECT COUNT(*) FROM quote_headers WHERE tenant_id=?", (tenant,)).fetchone()[0]
    if not row:
        return None
    sub = current_subscription(tenant)
    today = datetime.now().strftime("%Y-%m-%d")
    if sub:
        plan = get_plan(sub[2]) or get_plan("workshop")
        paid_until = sub[4]
        active = paid_until >= today
        source = "signup_trial" if sub[6] == "signup_trial" else "subscription"
    elif row[2] == "signup_trial":
        with db() as conn:
            trial = conn.execute("""SELECT plan_code, expires_at FROM subscriptions
                                    WHERE workspace_id=? AND source='signup_trial' ORDER BY id DESC LIMIT 1""",
                                 (tenant,)).fetchone()
        plan = get_plan(trial[0]) if trial else get_plan("trial")
        paid_until = trial[1] if trial else ""
        active = False
        source = "signup_trial"
    else:
        legacy_plan = (row[2] or "trial")
        legacy_until = row[3] or ""
        if legacy_plan == "paid" and legacy_until >= today:
            plan = get_plan("workshop")
            paid_until = legacy_until
            active = True
            source = "legacy"
        else:
            plan = get_plan("trial")
            paid_until = legacy_until
            # التجربة بقيت غير محدودة في عدد العروض — الحد الوحيد هو المدة
            active = True
            source = "trial"
    plan = plan or {"code": "trial", "name": "تجريبية", "price": 0, "duration_days": TRIAL_DAYS,
                    "max_quotes": 0, "max_users": 3, "contracts": 0, "ai": 1, "active": 1}
    limit = plan["max_quotes"] or 0   # 0 = غير محدود
    return {"id": row[0], "name": row[1], "plan": plan["code"], "plan_name": plan["name"],
            "paid_until": paid_until, "limit": limit, "used": used, "active": active,
            "source": source, "limits": plan}


def plan_allows(tenant, feature):
    if is_platform_owner_workspace(tenant):
        return True
    info = workspace_plan(tenant)
    if info is None:
        return True
    limits = info["limits"]
    if feature in ("contracts", "ai"):
        return bool(limits.get(feature)) and info["active"]
    return info["active"]


def plan_feature_blocked_message(tenant, feature):
    info = workspace_plan(tenant) or {}
    name = {"contracts": "العقود والصيانة الدورية", "ai": "الاستشارات الهندسية"}.get(feature, feature)
    return (f"{name} متاحة في الباقة المدفوعة بس.\n"
            f"مساحة العمل رقم {tenant} على باقة {info.get('plan_name') or 'تجريبية'}.\n"
            f"للتطوير كلّم مسؤول النظام وقولله رقم مساحة العمل: {tenant}")


def can_create_quote(tenant):
    if is_platform_owner_workspace(tenant):
        return True
    info = workspace_plan(tenant)
    if info is None:
        return True
    if not info["active"]:
        return False
    limit = info["limit"]
    if limit and info["used"] >= limit:
        return False
    return True


def plan_blocked_message(tenant):
    info = workspace_plan(tenant) or {}
    if info.get("source") in ("subscription", "legacy", "signup_trial"):
        return (f"اشتراك مساحة العمل انتهى في {info.get('paid_until') or 'تاريخ سابق'}.\n"
                f"للتجديد كلّم مسؤول النظام وقولله رقم مساحة العمل: {tenant}\n\n"
                "عروضك القديمة وفواتيرك كلها زي ما هي، اللي بيتوقف هو إنشاء عروض جديدة بس.")
    limit = info.get("limit", 10)
    return (f"خلصت الـ{limit} عروض المجانية في مساحة العمل دي.\n"
            f"لتفعيل الاشتراك كلّم مسؤول النظام وقولله رقم مساحة العمل: {tenant}\n\n"
            "عروضك القديمة وفواتيرك كلها زي ما هي، اللي بيتوقف هو إنشاء عروض جديدة بس.")


def plan_text(tenant):
    info = workspace_plan(tenant)
    if not info:
        return "مفيش مساحة عمل."
    lines = [f"💳 مساحة العمل: {info['name']}", f"رقم المساحة: {info['id']}"]
    limits = info.get("limits") or {}
    lines.append(f"الباقة: {info.get('plan_name') or info['plan']}")
    if info.get("source") in ("subscription", "legacy", "signup_trial"):
        lines.append(f"سارية لحد: {info['paid_until']}")
    else:
        lines.append(f"استخدمت {info['used']} عرض في التجربة (من غير حد)")
        lines.append(f"التجربة {TRIAL_DAYS} يوم · تقدر تضيف {plan['max_users']} مستخدمين")
    lines.append(f"العقود والصيانة الدورية: {'متاحة' if limits.get('contracts') else 'في الباقة المدفوعة'}")
    lines.append(f"الاستشارات بالذكاء الاصطناعي: {'متاحة' if limits.get('ai') else 'مش متاحة'}")
    if not info["active"]:
        lines.append("\n⚠️ الاشتراك مش مفعّل، مش هتقدر تعمل عروض سعر جديدة.")
    return "\n".join(lines)


def legacy_admin_id():
    """صاحب مساحة العمل رقم 1 — للتوافق القديم بس، مش تعريف لمسؤول المنصة."""
    try:
        with db() as conn:
            row = conn.execute("""SELECT telegram_user_id FROM workspace_members
                                  WHERE workspace_id=1 AND role='owner'""").fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


def workspace_owner_id(tenant):
    """صاحب الشركة اللي مساحة العمل متسجلة باسمه."""
    try:
        ws = int(tenant)
    except (TypeError, ValueError):
        return None
    try:
        with db() as conn:
            row = conn.execute("""SELECT telegram_user_id FROM workspace_members
                                  WHERE workspace_id=? AND role='owner'
                                  ORDER BY joined_at, telegram_user_id LIMIT 1""", (ws,)).fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


def is_platform_owner_workspace(tenant):
    """شركة صاحب البرنامج نفسه: الباقات مفتوحة لها بالكامل."""
    owner = workspace_owner_id(tenant)
    return owner is not None and is_bot_admin(owner)


def platform_admin_ids():
    ids = set()
    for piece in os.getenv("MAINTPRO_PLATFORM_ADMIN_IDS", "").replace(";", ",").split(","):
        piece = piece.strip()
        if piece.isascii() and piece.isdigit() and int(piece) > 0:
            ids.add(int(piece))
    try:
        with db() as conn:
            for (uid,) in conn.execute("SELECT telegram_user_id FROM platform_admins"):
                ids.add(int(uid))
    except Exception:
        pass
    return ids


def is_bot_admin(user_id):
    """مسؤول المنصة: حساب مستقل مش مربوط بأي شركة عميلة.

    التعيين من جدول platform_admins (ومن ضمنه حساب الويب اللي بيعمله التثبيت محليًا)
    أو MAINTPRO_PLATFORM_ADMIN_IDS للتوافق مع أرقام حسابات تليجرام. رقم الموبايل
    وسيلة دخول، مش مصدر صلاحية.
    لو مفيش مسؤول معرّف، مفيش مسؤول منصة خالص — مفيش رجوع لصاحب مساحة العمل 1،
    لأن على سيرفر فيه كذا شركة ده بيخلي أول عميل مسؤول على كل الشركات.
    """
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid in platform_admin_ids()


def activate_workspace(workspace_id, days):
    until = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    workspace_id = int(workspace_id)
    with db() as conn:
        cur = conn.execute("UPDATE workspaces SET plan='paid', paid_until=? WHERE id=?",
                           (until, workspace_id))
        changed = cur.rowcount > 0
        if not changed:
            # لو صف المساحة نفسه مش موجود بس فيه أعضاء مرتبطين بيها، نصلحه بدل ما نرفض.
            member = conn.execute("SELECT 1 FROM workspace_members WHERE workspace_id=? LIMIT 1",
                                  (workspace_id,)).fetchone()
            if member:
                conn.execute("INSERT OR IGNORE INTO workspaces(id,name,created_at,plan,paid_until) VALUES(?,?,?,'paid',?)",
                             (workspace_id, f"مساحة {workspace_id}",
                              datetime.now().strftime("%Y-%m-%d %H:%M:%S"), until))
                changed = True
        return changed, until





def create_app_code(user_id, workspace_id, minutes=15):
    code = "".join(secrets.choice("0123456789") for _ in range(6))
    now = datetime.now()
    with db() as conn:
        conn.execute("DELETE FROM app_codes WHERE telegram_user_id=? OR expires_at<?",
                     (int(user_id), now.strftime("%Y-%m-%d %H:%M:%S")))
        conn.execute("""INSERT INTO app_codes(code,telegram_user_id,workspace_id,created_at,expires_at)
                        VALUES(?,?,?,?,?)""",
                     (code, int(user_id), int(workspace_id),
                      now.strftime("%Y-%m-%d %H:%M:%S"),
                      (now + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")))
    return code



_WEB_STATE = {"thread": None, "port": None}


def _find_api_module():
    """بيدور على api_server.py في مجلد البوت، أو مجلد app، أو مجلدات شقيقة زي MaintPro_app."""
    here = Path(__file__).resolve().parent
    candidates = [here / "api_server.py", here / "app" / "api_server.py",
                  Path.cwd() / "api_server.py", Path.cwd() / "app" / "api_server.py"]
    for base in (here, here.parent):
        candidates.append(base / "MaintPro_app" / "api_server.py")
        candidates.append(base / "app" / "api_server.py")
        try:
            candidates += sorted(base.glob("*/api_server.py"))
        except Exception:
            pass
    seen = set()
    for candidate in candidates:
        try:
            key = candidate.resolve()
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            return candidate
    return None


def start_web_server(port=None):
    """يشغّل واجهة الموبايل جوه نفس عملية البوت (مفيد على الموبايل)."""
    import threading
    from http.server import ThreadingHTTPServer
    thread = _WEB_STATE.get("thread")
    if thread is not None and thread.is_alive():
        return _WEB_STATE.get("port"), None
    module_path = _find_api_module()
    if module_path is None:
        return None, ("مفيش ملف api_server.py. حطه في نفس مجلد البوت، "
                      "أو في مجلد MaintPro_app جنبه.")
    import importlib.util
    spec = importlib.util.spec_from_file_location("maintpro_api", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    port = int(port or os.getenv("MAINTPRO_APP_PORT", "8080"))
    server = module.MaintProHTTPServer(("0.0.0.0", port), module.Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    _WEB_STATE["thread"] = worker
    _WEB_STATE["port"] = port
    return port, None


async def web_command(update, context):
    """/web — تشغيل واجهة الموبايل من جوه البوت نفسه."""
    if not get_membership(update.effective_user.id):
        await send_reply(update, context, "ابعت /start الأول.")
        return ConversationHandler.END
    port, error = start_web_server()
    if error:
        await send_reply(update, context, error, reply_markup=get_main_menu(context))
        return ConversationHandler.END
    url = os.getenv("MAINTPRO_APP_URL", "").strip() or f"http://127.0.0.1:{port}"
    await send_reply(update, context,
        "🌐 واجهة الموبايل شغالة.\n\n"
        f"افتح الرابط ده من متصفح الموبايل: {url}\n\n"
        "بعد ما تفتحها، اكتب /app هنا وهتاخد كود الدخول.\n"
        "من جهاز تاني على نفس الشبكة: استخدم IP الجهاز بدل 127.0.0.1.",
        reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def app_command(update, context):
    """/app — كود دخول لواجهة الموبايل (نفس حساب تليجرام، نفس مساحة العمل)."""
    membership = get_membership(update.effective_user.id)
    if not membership:
        await send_reply(update, context, "ابعت /start الأول عشان تفتح مساحة عمل.")
        return
    code = create_app_code(update.effective_user.id, membership[0])
    url = os.getenv("MAINTPRO_APP_URL", "").strip()
    lines = ["🔐 كود دخول التطبيق", "", f"الكود: {code}", "صالح 15 دقيقة ولمرة واحدة."]
    if url:
        lines += ["", f"افتح الواجهة: {url}", "وبعد كده تقدر تثبتها على الشاشة الرئيسية من المتصفح."]
    else:
        lines += ["", "افتح رابط الواجهة اللي مسؤول النظام بعتهولك، واكتب الكود هناك."]
    await send_reply(update, context, "\n".join(lines), reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def version_command(update, context):
    """/version — أي نسخة من الملف شغالة فعلًا على الجهاز."""
    font = _find_arabic_font()
    lines = [f"إصدار MaintPro: {BUILD}", f"بايثون: {sys.version.split()[0]}",
             f"قاعدة البيانات: {DB_NAME}"]
    lines.append(f"الخط العربي: {font if font else 'مش موجود — الـPDF هيفشل'}")
    try:
        admin_uid = update.effective_user.id
    except Exception:
        admin_uid = None
    if admin_uid is not None and is_bot_admin(admin_uid):
        try:
            with db() as conn:
                counts = {
                    "عملاء": conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0],
                    "عروض أسعار": conn.execute("SELECT COUNT(*) FROM quote_headers").fetchone()[0],
                    "فواتير": conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0],
                    "عقود": conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0],
                }
            lines.append("البيانات: " + " | ".join(f"{k} {v}" for k, v in counts.items()))
        except Exception as exc:
            lines.append(f"تعذر قراءة البيانات: {exc}")
    lines.append("مسؤول منصة: " + ("أيوه" if is_bot_admin(update.effective_user.id) else "لأ"))
    await send_reply(update, context, "\n".join(lines), reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def platform_command(update, context):
    """/platform — إدارة حساب مسؤول المنصة المستقل عن أي شركة عميلة."""
    uid = int(update.effective_user.id)
    args = context.args or []
    sub = (args[0].strip().lower() if args else "")

    if not sub or sub in {"list", "who"}:
        admins = sorted(platform_admin_ids())
        legacy = legacy_admin_id()
        lines = ["👤 مسؤول المنصة (MaintPro)"]
        if admins:
            lines.append("المسؤولين الحاليين: " + ", ".join(str(a) for a in admins))
        else:
            lines.append("مفيش مسؤول منصة معرّف لحد دلوقتي.")
            lines.append("التعيين من متغيّر البيئة MAINTPRO_PLATFORM_ADMIN_IDS (أرقام تليجرام مفصولة بفاصلة).")
            if legacy == uid:
                lines.append("\nأو اكتب /platform claim عشان تعمل حساب مسؤول مستقل بيك، مش مربوط بأي شركة.")
        lines.append("\n/platform add رقم — إضافة مسؤول\n/platform remove رقم — إزالة مسؤول")
        await send_reply(update, context, "\n".join(lines), reply_markup=get_main_menu(context))
        return ConversationHandler.END

    if sub == "claim":
        if platform_admin_ids():
            await send_reply(update, context,
                "فيه مسؤول منصة معرّف بالفعل. أي مسؤول يقدر يضيفك بـ /platform add رقمك.",
                reply_markup=get_main_menu(context))
            return ConversationHandler.END
        if legacy_admin_id() != uid:
            await send_reply(update, context, "الأمر ده متاح لصاحب مساحة العمل رقم 1 بس.",
                             reply_markup=get_main_menu(context))
            return ConversationHandler.END
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO platform_admins(telegram_user_id,note,created_at) VALUES(?,?,?)",
                         (uid, "first platform owner", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        await send_reply(update, context,
            f"تم ✅ بقيت مسؤول المنصة برقمك ({uid})، ومش مربوط بأي شركة عميلة.\n"
            "من هنا ورايح أوامر الإدارة بتتحدد من الجدول ده، مش من مساحة العمل رقم 1.",
            reply_markup=get_main_menu(context))
        return ConversationHandler.END

    if not is_bot_admin(uid):
        await send_reply(update, context, "الأمر ده لمسؤول المنصة بس.")
        return ConversationHandler.END

    if sub in {"add", "remove"}:
        if len(args) < 2 or not args[1].lstrip("-").isdigit():
            await send_reply(update, context, f"اكتب: /platform {sub} رقم_تليجرام",
                             reply_markup=get_main_menu(context))
            return ConversationHandler.END
        target = int(args[1])
        if sub == "add":
            with db() as conn:
                conn.execute("INSERT OR IGNORE INTO platform_admins(telegram_user_id,note,created_at) VALUES(?,?,?)",
                             (target, "added by admin", datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            await send_reply(update, context, f"تمت إضافة {target} كمسؤول منصة.",
                             reply_markup=get_main_menu(context))
        else:
            with db() as conn:
                conn.execute("DELETE FROM platform_admins WHERE telegram_user_id=?", (target,))
            remaining = platform_admin_ids()
            if remaining:
                await send_reply(update, context, f"تمت إزالة {target}.",
                                 reply_markup=get_main_menu(context))
            else:
                await send_reply(update, context,
                    "تمت الإزالة، ومبقى فيه مسؤول منصة.\n"
                    "انتبه: رجعنا للوضع المؤقت — صاحب مساحة العمل رقم 1 هو اللي هيشوف أوامر الإدارة.",
                    reply_markup=get_main_menu(context))
        return ConversationHandler.END

    await send_reply(update, context, "الأمر مش معروف. اكتب /platform لوحدها.",
                     reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def backup_command(update, context):
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "الأمر ده لمسؤول النظام بس.")
        return
    if not Path(DB_NAME).is_file():
        await send_reply(update, context, f"مفيش ملف قاعدة بيانات على المسار {DB_NAME}")
        return
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
    try:
        save_local_backup()
        with open(DB_NAME, "rb") as handle:
            await update.message.reply_document(document=handle,
                filename=f"maintpro_backup_{stamp}.db",
                caption="نسخة احتياطية كاملة من قاعدة البيانات. احتفظ بها في مكان آمن.")
    except Exception as exc:
        await send_reply(update, context, f"تعذر إنشاء النسخة الاحتياطية: {str(exc)[:200]}")


async def plan_command(update, context):
    args = context.args or []
    if not args:
        await send_reply(update, context, plan_text(tenant_id()), reply_markup=get_main_menu(context))
        return
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "أوامر الباقات لمسؤول المنصة بس.")
        return
    sub = args[0].strip().lower()
    if sub in {"plans", "list"}:
        lines = ["الباقات المتاحة:"]
        for plan in list_plans():
            quotes = "غير محدود" if not plan["max_quotes"] else f"{plan['max_quotes']} عرض"
            lines.append(f"• {plan['code']} — {plan['name']} | {plan['price']:,.0f} جنيه / "
                         f"{plan['duration_days']} يوم | {quotes} | {plan['max_users']} مستخدم | "
                         f"عقود: {'متاحة' if plan['contracts'] else 'لأ'}")
        lines.append("\n/plan set رقم_المساحة الباقة عدد_الأيام")
        await send_reply(update, context, "\n".join(lines), reply_markup=get_main_menu(context))
        return
    if sub == "set":
        if len(args) < 3:
            await send_reply(update, context, "اكتب: /plan set رقم_المساحة الباقة [عدد_الأيام]")
            return
        try:
            ws = int(args[1])
        except ValueError:
            await send_reply(update, context, "رقم المساحة لازم يكون رقم.")
            return
        plan_code = args[2].strip().lower()
        if not get_plan(plan_code):
            await send_reply(update, context, f"الباقة {plan_code} مش موجودة. اكتب /plan plans تشوف المتاح.")
            return
        days = None
        if len(args) > 3:
            try:
                days = int(args[3])
            except ValueError:
                await send_reply(update, context, "عدد الأيام لازم يكون رقم.")
                return
        until = grant_subscription(ws, plan_code, days, source="admin", note=f"by {update.effective_user.id}")
        if not until:
            await send_reply(update, context, "تعذر التفعيل.")
            return
        await send_reply(update, context,
            f"تم تفعيل باقة {plan_code} لمساحة العمل {ws} لحد {until}.", reply_markup=get_main_menu(context))
        return
    await send_reply(update, context, "اكتب /plan أو /plan plans أو /plan set رقم_المساحة الباقة [أيام]")


async def activate_command(update, context):
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "الأمر ده لمسؤول النظام بس.")
        return
    if len(context.args) < 1:
        await send_reply(update, context,
            "الاستخدام:\n"
            "/activate عدد_الأيام ← تفعيل مساحتك انت\n"
            "/activate رقم_المساحة عدد_الأيام ← تفعيل مساحة تانية\n"
            "مثال: /activate 3650")
        return
    try:
        if len(context.args) == 1:
            workspace_id = tenant_id()
            days = int(context.args[0])
        else:
            workspace_id = int(context.args[0])
            days = int(context.args[1])
        if days <= 0:
            raise ValueError
    except ValueError:
        await send_reply(update, context, "عدد الأيام لازم رقم صحيح أكبر من صفر. مثال: /activate 3650")
        return
    ok, until = activate_workspace(workspace_id, days)
    if not ok:
        await send_reply(update, context,
            f"مفيش مساحة عمل بالرقم {workspace_id}.\n"
            "اكتب /workspaces تشوف أرقام المساحات الموجودة، أو /activate عدد_الأيام لتفعيل مساحتك انت.")
        return
    await send_reply(update, context, f"تم تفعيل مساحة العمل {workspace_id} لحد {until} ✅")


async def workspaces_command(update, context):
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "الأمر ده لمسؤول النظام بس.")
        return
    with db() as conn:
        rows = conn.execute("""SELECT w.id, w.name, w.plan, w.paid_until, w.quote_limit,
                               (SELECT COUNT(*) FROM quote_headers q WHERE q.tenant_id=w.id)
                               FROM workspaces w ORDER BY w.id""").fetchall()
    if not rows:
        await send_reply(update, context, "مفيش مساحات عمل.")
        return
    lines = ["🏢 مساحات العمل\n"]
    for wid, name, plan, paid_until, limit, used in rows:
        state = f"مدفوع لحد {paid_until}" if plan == "paid" else f"تجريبي ({used}/{limit or 10})"
        lines.append(f"{wid} | {name} | {state}")
    lines.append("\n/activate رقم_المساحة عدد_الأيام")
    text = "\n".join(lines)
    await send_reply(update, context, text[:3900])


def parse_stock_entries(raw):
    """Parse "name | qty, name2 | qty2" into [(name, Decimal), ...]."""
    entries = []
    for chunk in raw.replace("،", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "|" in chunk:
            name, _, qty = chunk.partition("|")
        else:
            bits = chunk.rsplit(" ", 1)
            if len(bits) != 2:
                return None, f"مش فاهم السطر ده: {chunk}"
            name, qty = bits
        name = name.strip()
        if not name:
            return None, f"اسم القطعة ناقص في: {chunk}"
        try:
            quantity = Decimal(qty.strip().replace(",", ""))
            if not quantity.is_finite() or quantity <= 0:
                raise ValueError
        except (InvalidOperation, ValueError):
            return None, f"الكمية غير صحيحة في: {chunk}"
        entries.append((name, quantity))
    return entries, None


async def maintenance_stock(update, context):
    raw = (update.message.text or "").strip()
    if raw in ("لا", "تخطي", "تخطى", "no", "skip", ""):
        context.user_data["maint_stock"] = []
        await send_reply(update, context, "اكتب اسم الفني أو المهندس:")
        return MAINT_TECHNICIAN
    entries, error = parse_stock_entries(raw)
    if error:
        await send_reply(update, context, error + "\nجرّب تاني بالصيغة: كونتاكتور 40A | 2")
        return MAINT_STOCK
    stock = {r[1].strip().lower(): r for r in list_parts()}
    problems = []
    for name, quantity in entries:
        row = stock.get(name.lower())
        if not row:
            problems.append(f"{name}: مش موجود في المخزون")
        elif Decimal(str(row[2])) < quantity:
            problems.append(f"{name}: المتاح {_qty(row[2])} بس")
    if problems:
        await send_reply(update, context,
            "مش هينفع أخصم الأصناف دي:\n- " + "\n- ".join(problems) +
            "\n\nعدّل الكميات، أو اكتب «لا» تكمّل من غير خصم من المخزون.")
        return MAINT_STOCK
    context.user_data["maint_stock"] = entries
    await send_reply(update, context, "تمام، هتتخصم من المخزون بعد حفظ التقرير.\nاكتب اسم الفني أو المهندس:")
    return MAINT_TECHNICIAN


CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _new_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def create_activation_codes(days, count=1, workspace_id=None, created_by=0, plan_code="workshop"):
    codes = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        for _ in range(max(1, int(count))):
            for _attempt in range(5):
                code = _new_code()
                exists = conn.execute("SELECT 1 FROM activation_codes WHERE code=?", (code,)).fetchone()
                if not exists:
                    conn.execute("""INSERT INTO activation_codes(code,days,workspace_id,created_by,created_at,plan_code)
                                    VALUES(?,?,?,?,?,?)""",
                                 (code, int(days), workspace_id, int(created_by), now, plan_code))
                    codes.append(code)
                    break
    return codes


def redeem_code(code, tenant, user_id):
    code = (code or "").strip().upper().replace("-", "").replace(" ", "")
    if not code:
        return False, "اكتب الكود بعد الأمر، مثال: /redeem ABCD2345"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        row = conn.execute("SELECT days, workspace_id, used_by, plan_code FROM activation_codes WHERE code=?",
                           (code,)).fetchone()
        if not row:
            return False, "الكود غير صحيح. راجع الكود اللي وصلك."
        days, bound_workspace, used_by = row[0], row[1], row[2]
        plan_code = row[3] or "workshop"
        if used_by:
            return False, "الكود ده مستخدم قبل كده."
        if bound_workspace and int(bound_workspace) != int(tenant):
            return False, "الكود ده متسجل لمكتب تاني، مش لمساحة العمل بتاعتك."
        updated = conn.execute("UPDATE activation_codes SET used_by=?, used_at=? WHERE code=? AND used_by IS NULL",
                               (int(user_id), now, code))
        if updated.rowcount == 0:
            return False, "الكود ده مستخدم قبل كده."
    until = grant_subscription(tenant, plan_code, days, source="code", note=code)
    if not until:
        return False, "الباقة المرتبطة بالكود مش موجودة. كلّم مسؤول النظام."
    return True, until


async def redeem_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /redeem الكود\nمثال: /redeem ABCD2345")
        return
    ok, result = redeem_code(context.args[0], tenant_id(), update.effective_user.id)
    if not ok:
        await send_reply(update, context, result)
        return
    await send_reply(update, context,
        f"تم تفعيل الاشتراك ✅\nمساحة العمل شغالة لحد {result}.\nشكرًا ليك.",
        reply_markup=get_main_menu(context))


async def newcode_command(update, context):
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "الأمر ده لمسؤول النظام بس.")
        return
    if not context.args:
        await send_reply(update, context,
            "الاستخدام: /newcode عدد_الأيام [عدد_الأكواد] [الباقة]\n"
            "مثال: /newcode 30 5 company ← خمس أكواد، كل واحد شهر بباقة شركة.\n"
            "الباقات: workshop (3 مستخدمين) · company (10) · contractor (25).")
        return
    plan_code = "workshop"
    if len(context.args) > 2:
        plan_code = context.args[2].strip().lower()
        if not get_plan(plan_code):
            await send_reply(update, context, f"الباقة {plan_code} مش موجودة. اكتب /plan plans تشوف المتاح.")
            return
    try:
        days = int(context.args[0])
        count = int(context.args[1]) if len(context.args) > 1 else 1
        if days <= 0 or count <= 0 or count > 50:
            raise ValueError
    except ValueError:
        await send_reply(update, context, "عدد الأيام والعدد لازم أرقام صحيحة (الحد الأقصى 50 كود في المرة).")
        return
    codes = create_activation_codes(days, count, None, update.effective_user.id, plan_code)
    if not codes:
        await send_reply(update, context, "تعذر إنشاء الأكواد، حاول تاني.")
        return
    body = "\n".join(f"`{c}`" for c in codes)
    await send_reply(update, context,
        f"أكواد تفعيل باقة {plan_code} لمدة {days} يوم، كل كود لمرة واحدة:\n\n{body}\n\n"
        "ابعت الكود للعميل بعد ما يدفع، وهو يكتب /redeem الكود.")


def get_platform_setting(key, default=""):
    """إعداد على مستوى المنصة، مش تابع لأي شركة."""
    with db() as conn:
        row = conn.execute("SELECT value FROM platform_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row and row[0] else default


def set_platform_setting(key, value):
    with db() as conn:
        conn.execute("""INSERT INTO platform_settings(key,value,updated_at) VALUES(?,?,?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                     (key, value, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))


def get_setting(key, default=""):
    """إعداد خاص بالشركة الحالية بس. مفيش قراءة من غير سياق شركة."""
    try:
        tid = tenant_id()
    except Exception:
        return default
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE tenant_id=? AND key=?", (tid, key)).fetchone()
    return row[0] if row and row[0] else default


def set_setting(key, value):
    tid = tenant_id()
    with db() as conn:
        conn.execute("""INSERT INTO settings(tenant_id,key,value) VALUES(?,?,?)
                        ON CONFLICT(tenant_id,key) DO UPDATE SET value=excluded.value""",
                     (tid, key, value))


def payment_text(tenant):
    instapay = get_platform_setting("pay_instapay")
    orange = get_platform_setting("pay_orange")
    note = get_platform_setting("pay_note")
    lines = [plan_text(tenant), ""]
    if instapay or orange or note:
        lines.append("طرق الدفع:")
        if instapay and orange and instapay == orange:
            lines.append(f"• إنستاباي / أورنج كاش: {instapay}")
        else:
            if instapay:
                lines.append(f"• إنستاباي: {instapay}")
            if orange:
                lines.append(f"• أورنج كاش: {orange}")
        if note:
            lines.append(note)
        lines.append("")
        lines.append("بعد ما تحوّل، ابعت صورة التحويل هنا. أول ما يتأكد هيوصلك كود تفعيل، "
                     "وبعدها اكتب: /redeem الكود")
    else:
        lines.append("بيانات الدفع لسه مش متسجلة. كلّم مسؤول النظام.")
    return "\n".join(lines)


async def subscription_command(update, context):
    await send_reply(update, context, payment_text(tenant_id()), reply_markup=get_main_menu(context))


async def payinfo_command(update, context):
    if not context.args:
        await send_reply(update, context,
            "بيانات الدفع الحالية:\n\n" + payment_text(tenant_id()) +
            "\n\nلتغييرها (لمسؤول النظام بس):\n"
            "/payinfo phone 01000000000 ← نفس الرقم للاتنين\n"
            "/payinfo instapay عنوان مختلف لو احتجت\n"
            "/payinfo orange رقم مختلف لو احتجت\n"
            "/payinfo note أي ملاحظة للعميل")
        return
    if not is_bot_admin(update.effective_user.id):
        await send_reply(update, context, "الأمر ده لمسؤول النظام بس.")
        return
    key = context.args[0].strip().lower()
    value = " ".join(context.args[1:]).strip()
    if key in ("phone", "رقم"):
        set_platform_setting("pay_instapay", value)
        set_platform_setting("pay_orange", value)
        await send_reply(update, context, "تم حفظ الرقم لإنستاباي وأورنج كاش ✅\n\n" + payment_text(tenant_id()))
        return
    mapping = {"instapay": "pay_instapay", "orange": "pay_orange", "note": "pay_note"}
    if key not in mapping:
        await send_reply(update, context, "اكتب: phone أو instapay أو orange أو note")
        return
    set_platform_setting(mapping[key], value)
    await send_reply(update, context, "تم الحفظ ✅\n\n" + payment_text(tenant_id()))


def quote_margins(limit=40):
    with db() as conn:
        rows = conn.execute("""
            SELECT q.id, c.company, c.name, q.quote_date, q.total,
                   COALESCE((SELECT SUM(qi.cost * qi.quantity) FROM quote_items qi
                             WHERE qi.quote_id = q.id), 0)
            FROM quote_headers q JOIN customers c ON c.id = q.customer_id
            WHERE q.tenant_id = ? ORDER BY q.id DESC LIMIT ?
        """, (tenant_id(), int(limit))).fetchall()
    out = []
    for qid, company, name, qdate, total, cost in rows:
        total = Decimal(str(total))
        cost = Decimal(str(cost))
        profit = total - cost
        margin = (profit / total * 100) if total else Decimal("0")
        out.append({"id": qid, "company": company or "", "name": name or "",
                    "date": qdate, "total": total, "cost": cost,
                    "profit": profit, "margin": margin})
    return out


def margins_text(rows, warn_below=15):
    if not rows:
        return "مفيش عروض أسعار مسجلة لسه."
    lines = [f"📈 هوامش الربح (آخر {_ar_count(len(rows), 'عرض واحد', 'عرضين', 'عروض')})\n"]
    low = 0
    for r in rows:
        who = " - ".join(x for x in (r["company"], r["name"]) if x) or "غير مسجل"
        flag = " ⚠️" if r["margin"] < warn_below else ""
        if flag:
            low += 1
        lines.append(f"عرض {r['id']} | {who} | بيع {r['total']:,.2f} | تكلفة {r['cost']:,.2f} | "
                     f"ربح {r['profit']:,.2f} | {r['margin']:.0f}%{flag}")
    total_sale = sum((r["total"] for r in rows), Decimal("0"))
    total_cost = sum((r["cost"] for r in rows), Decimal("0"))
    overall = ((total_sale - total_cost) / total_sale * 100) if total_sale else Decimal("0")
    lines.append(f"\nإجمالي البيع: {total_sale:,.2f} | إجمالي التكلفة: {total_cost:,.2f}")
    lines.append(f"الربح: {total_sale - total_cost:,.2f} جنيه | الهامش العام: {overall:.0f}%")
    if low:
        lines.append(f"\n⚠️ فيه عروض هامشها أقل من {warn_below}%، عددها {low}.")
    lines.append("\nالتكلفة بتتحسب من خانة تكلفة الوحدة اللي بتدخلها وانت بتعمل العرض.")
    return "\n".join(lines)


def is_workspace_owner(user_id):
    membership = get_membership(user_id)
    return bool(membership) and str(membership[1]) == "owner"


async def owner_only(update, context):
    if is_workspace_owner(update.effective_user.id) or is_bot_admin(update.effective_user.id):
        return True
    await send_reply(update, context,
        "الشاشة دي لصاحب مساحة العمل بس، فيها أرقام ربح وتكلفة.",
        reply_markup=get_main_menu(context))
    return False


async def margins_command(update, context):
    if not await owner_only(update, context):
        return
    text = margins_text(quote_margins())
    chunks = [text[i:i+3800] for i in range(0, len(text), 3800)]
    for index, chunk in enumerate(chunks):
        await send_reply(update, context, chunk,
                         reply_markup=get_main_menu(context) if index == len(chunks)-1 else None)


def _ar_count(n, one, two, many):
    if n == 1:
        return one
    if n == 2:
        return two
    return f"{n} {many}"


def arrears_text(rows):
    total = sum((r["remaining"] for r in rows), Decimal("0"))
    lines = [f"📌 المتأخرات ({_ar_count(len(rows), 'فاتورة واحدة', 'فاتورتين', 'فواتير')})\n"]
    for r in rows:
        who = " - ".join(x for x in (r["company"], r["name"]) if x) or "غير مسجل"
        lines.append(f"فاتورة {r['id']} | {who} | متبقي {r['remaining']:,.2f} جنيه | متأخرة من {r['days']} يوم")
    lines.append(f"\nالإجمالي المتبقي: {total:,.2f} جنيه")
    lines.append(f"أقدم فاتورة: رقم {rows[0]['id']} ومتأخرة من {rows[0]['days']} يوم.")
    lines.append("\nاكتب /remind رقم_الفاتورة تجهزلك رسالة تبعتها للعميل.")
    return "\n".join(lines)


async def arrears_command(update, context):
    rows = overdue_invoices()
    if not rows:
        await send_reply(update, context, "مفيش متأخرات، كل الفواتير محصّلة ✅", reply_markup=get_main_menu(context))
        return
    text = arrears_text(rows)
    chunks = [text[i:i+3800] for i in range(0, len(text), 3800)]
    for index, chunk in enumerate(chunks):
        await send_reply(update, context, chunk,
                         reply_markup=get_main_menu(context) if index == len(chunks)-1 else None)


async def remind_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /remind رقم_الفاتورة\nمثال: /remind 3")
        return
    try:
        invoice_id = int(context.args[0])
    except ValueError:
        await send_reply(update, context, "اكتب رقم فاتورة صحيح.")
        return
    match = [r for r in overdue_invoices() if r["id"] == invoice_id]
    if not match:
        await send_reply(update, context, "مفيش فاتورة مفتوحة بالرقم ده. اكتب /due تشوف القائمة.")
        return
    r = match[0]
    who = r["name"] or r["company"] or "حضرتك"
    message = (f"أهلاً {who}،\n"
               f"تذكير ودّي بفاتورة رقم {r['id']} بإجمالي {r['total']:,.2f} جنيه، "
               f"والمتبقي منها {r['remaining']:,.2f} جنيه.\n"
               "هكون شاكر لو تم السداد في أقرب وقت، ولو فيه أي استفسار أنا موجود.\n"
               "شكراً لتعاملكم معنا.")
    await send_reply(update, context, "رسالة جاهزة تبعتها للعميل:")
    await send_reply(update, context, message)


async def profit_dashboard(update, context):
    if not await owner_only(update, context):
        return
    s=business_summary()
    await send_reply(update, context, 
        "📊 ملخص النشاط المالي\n\n"
        f"إجمالي الفواتير: {s['invoiced']:,.2f} جنيه\n"
        f"المبالغ المحصلة: {s['paid']:,.2f} جنيه\n"
        f"المصروفات المسجلة: {s['expenses']:,.2f} جنيه\n"
        f"صافي التدفق النقدي: {s['net_cash']:,.2f} جنيه\n"
        f"فواتير غير مكتملة التحصيل: {s['unpaid_count']}\n"
        f"عروض أسعار لم تتحول لفواتير: {s['quote_pipeline']:,.2f} جنيه\n"
        f"عدد العملاء: {s['customers']}\n\n"
        "ملحوظة: صافي التدفق النقدي = التحصيلات المسجلة - المصروفات المسجلة، "
        "وليس صافي الربح المحاسبي.",
        reply_markup=get_main_menu(context))


async def export_data(update, context):
    if not await owner_only(update, context):
        return
    tenant=tenant_id()
    buff=BytesIO()
    import zipfile
    with db() as conn:
        tables=("customers","quote_headers","quote_items","maintenance_reports",
                "invoices","invoice_payments","expenses","consultations")
        with zipfile.ZipFile(buff,"w",zipfile.ZIP_DEFLATED) as zf:
            for table in tables:
                rows=conn.execute(f"SELECT * FROM {table} WHERE tenant_id=?",
                                  (tenant,)).fetchall() if table != "quote_items" else conn.execute(
                    """SELECT qi.* FROM quote_items qi JOIN quote_headers q ON q.id=qi.quote_id
                       WHERE q.tenant_id=?""",(tenant,)).fetchall()
                cols=[d[0] for d in conn.execute(f"SELECT * FROM {table} LIMIT 0").description]
                out=BytesIO()
                import io
                import csv as csv_module
                text_stream=io.StringIO()
                writer=csv_module.writer(text_stream)
                writer.writerow(cols); writer.writerows(rows)
                zf.writestr(f"{table}.csv", text_stream.getvalue())
    buff.seek(0)
    await update.message.reply_document(document=buff,filename="MaintPro_Company_Export.zip",
        caption="نسخة تصدير بيانات مساحة شركتك فقط. احتفظ بها في مكان آمن.")


def create_invoice_pdf(customer, invoice_id, quote_id, items, invoice_date, total, language="ar", profile=None):
    """الفاتورة الضريبية الكاملة: ترويسة الشركة + الرقم الضريبي + QR مصلحة الضرائب + تفصيل الضريبة."""
    styles = getSampleStyleSheet()
    english = (language == "en")
    prof = profile if profile is not None else _company_profile_safe()
    try:
        rate = 14.0 if prof.get("vat_rate") in (None, "") else float(prof.get("vat_rate"))
    except (TypeError, ValueError):
        rate = 14.0
    gross = float(total or 0)
    net = round(gross / (1 + rate / 100.0), 2) if rate else gross
    vat = round(gross - net, 2)
    totals = {"net": net, "vat": vat, "gross": gross, "rate": rate}
    currency = "EGP" if english else "جنيه"
    doc_no = "INV-%s-%04d" % (str(invoice_date)[:4], int(invoice_id))
    story = _doc_header(styles, doc_no,
                        "Tax invoice" if english else "فاتورة ضريبية",
                        str(invoice_date)[:10], customer, totals, language=language, profile=prof)
    heads = ("Description", "Qty", "Unit price", "Total") if english else \
            ("الوصف", "الكمية", "سعر الوحدة", "الإجمالي")
    rows = [[Paragraph(h, _header_style()) for h in heads]]
    for item in items:
        line = float(item["quantity"]) * float(item["unit_price"])
        rows.append([Paragraph(escape(_pdf_value(item["description"])), styles["BodyText"]),
                     "%g" % float(item["quantity"]),
                     _money(float(item["unit_price"])),
                     _money(line)])
    if len(rows) == 1:
        rows.append([Paragraph("No items recorded on this invoice." if english
                               else "مفيش بنود مسجلة على الفاتورة.", styles["BodyText"]),
                     "", "", ""])
    body = rows if english else _rtl(rows)
    table = Table(body, colWidths=_cols([240, 70, 80, 90], "en" if english else "ar"), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 6)]))
    note = ("Reference quote: %s" % quote_id) if english else ("عرض السعر المرتبط: %s" % quote_id)
    story += [table, Spacer(1, 12),
              _totals_block(styles, totals, currency=currency, language=language),
              Spacer(1, 12),
              Paragraph(escape(note), styles["Normal"])]
    return make_pdf("MAINTPRO | Tax invoice" if english else "فاتورة ضريبية",
                    story, language=language, brand="MAINTPRO" if not english else None)


async def invoice_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    lines=[]
    for c in customers:
        qs=get_quotes(c[0])
        if qs:
            lines.extend([f"عرض {q[0]} | {c[1]} - {c[2]} | {q[2]:,.2f} جنيه"
                          for q in qs])
    if not lines:
        await send_reply(update, context, "لا توجد عروض أسعار قابلة للتحويل لفواتير.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, "اكتب رقم عرض السعر لتحويله لفاتورة:\n"+"\n".join(lines[-40:]))
    return INVOICE_QUOTE


async def invoice_create(update, context):
    try:
        qid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب رقم عرض سعر صحيح:")
        return INVOICE_QUOTE
    invoice_id,error=create_invoice_from_quote(qid,update.effective_user.id)
    if error:
        await send_reply(update, context, error,reply_markup=get_main_menu(context))
        return ConversationHandler.END
    with db() as conn:
        row=conn.execute("""SELECT customer_id,quote_id,total,invoice_date FROM invoices
                            WHERE id=? AND tenant_id=?""",(invoice_id,tenant_id())).fetchone()
    customer=get_customer(row[0])
    raw_items=get_quote_items(row[1])
    items=[{"description":x[0],"quantity":Decimal(str(x[1])),
            "unit_price":Decimal(str(x[2]))} for x in raw_items]
    try:
        pdf=create_invoice_pdf(customer,invoice_id,row[1],items,row[3],Decimal(str(row[2])))
        await update.message.reply_document(document=pdf,filename=f"Invoice_{invoice_id}.pdf",
            caption=f"تم إنشاء الفاتورة رقم {invoice_id} بنجاح.\nلتسجيل تحصيل استخدم: /pay {invoice_id} المبلغ")
    except Exception as pdf_error:
        body="\n".join(f"• {x['description']} | {_qty(x['quantity'])} × {x['unit_price']:,.2f} = {x['quantity']*x['unit_price']:,.2f}" for x in items)
        await send_reply(update, context,
            f"تم إنشاء الفاتورة رقم {invoice_id} ✅ (بدون PDF: {str(pdf_error)[:160]})\n"
            f"العميل: {customer[2]}\n{body}\nالإجمالي: {Decimal(str(row[2])):,.2f} جنيه\n"
            f"لتسجيل تحصيل استخدم: /pay {invoice_id} المبلغ")
    await send_reply(update, context, "القائمة الرئيسية:",reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def pay_command(update, context):
    if len(context.args)<2:
        await send_reply(update, context, "الاستخدام: /pay رقم_الفاتورة المبلغ")
        return
    try:
        invoice_id=int(context.args[0]); amount=Decimal(context.args[1])
        if not amount.is_finite(): raise ValueError
    except (ValueError,InvalidOperation):
        await send_reply(update, context, "رقم الفاتورة أو المبلغ غير صحيح.")
        return
    ok,msg=record_payment(invoice_id,amount,update.effective_user.id)
    await send_reply(update, context, msg)


async def expense_start(update, context):
    context.user_data["expense"]={}
    await send_reply(update, context, "اكتب وصف المصروف (مثال: شراء كابل 4 مم):")
    return EXPENSE_DESC


async def expense_desc(update, context):
    value=update.message.text.strip()
    if not value:
        await send_reply(update, context, "الوصف مطلوب:")
        return EXPENSE_DESC
    context.user_data["expense"]["description"]=value
    await send_reply(update, context, "اكتب قيمة المصروف بالجنيه:")
    return EXPENSE_AMOUNT


async def expense_amount(update, context):
    try:
        value=Decimal(update.message.text.strip())
        if not value.is_finite() or value<=0: raise ValueError
    except (InvalidOperation,ValueError):
        await send_reply(update, context, "اكتب مبلغ صحيح أكبر من صفر:")
        return EXPENSE_AMOUNT
    context.user_data["expense"]["amount"]=value
    await send_reply(update, context, "اكتب التصنيف (خامات / انتقالات / أجور / أخرى):")
    return EXPENSE_CATEGORY


async def expense_category(update, context):
    category=update.message.text.strip() or "أخرى"
    data=context.user_data.pop("expense",{})
    if not data.get("description") or "amount" not in data:
        await send_reply(update, context, "انتهت صلاحية العملية. ابدأ «تسجيل مصروف» من الأول.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    expense_id=add_expense(data["description"],data["amount"],category,update.effective_user.id)
    await send_reply(update, context, f"تم تسجيل المصروف رقم {expense_id} ✅",reply_markup=get_main_menu(context))
    return ConversationHandler.END


def queue_notification(tenant, user_id, text):
    """رسالة تتبعت للمستخدم من أي عملية (الواجهة مثلًا) عبر طابور البوت."""
    text = (text or "").strip()
    if not text:
        return False
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        conn.execute("""INSERT INTO notify_queue(tenant_id,user_id,text,created_at,sent_at)
                        VALUES(?,?,?,?,'')""", (int(tenant), int(user_id), text[:1500], stamp))
    return True


def member_visits(tenant, user_id):
    """زيارات النهاردة والمتأخرة المخصّصة لفني معيّن."""
    items = []
    for row in contracts_by_workspace(tenant):
        days = _days_left(row[5])
        if days is None or days > 0:
            continue
        assigned = row[13] if len(row) > 13 else None
        if assigned != int(user_id):
            continue
        items.append((row[0], _contract_who(row), row[3] or "", row[5], abs(days)))
    items.sort(key=lambda item: -item[4])
    return items


def staff_visits_text(tenant, user_id):
    items = member_visits(tenant, user_id)
    if not items:
        return ""
    lines = ["زياراتك النهاردة (%d):" % len(items)]
    for _cid, who, equipment, due, late in items:
        late_txt = (" — متأخرة %d يوم" % late) if late else ""
        lines.append("• %s — %s (%s)%s" % (who, equipment, due, late_txt))
    lines.append("")
    lines.append("افتح التطبيق ← زيارات النهاردة وسجّل التقرير بعد كل زيارة.")
    return "\n".join(lines)


def hash_password(password):
    """تشفير كلمة السر بـPBKDF2 (من مكتبة بايثون القياسية)."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt.encode("utf-8"), 120000)
    return "pbkdf2$120000$%s$%s" % (salt, digest.hex())


def verify_password(password, stored):
    try:
        algo, rounds, salt, digest = (stored or "").split("$")
        if algo != "pbkdf2":
            return False
        check = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt.encode("utf-8"), int(rounds))
        return secrets.compare_digest(check.hex(), digest)
    except Exception:
        return False


def _next_app_user_id(conn=None):
    if conn is None:
        with db() as conn:
            return _next_app_user_id(conn)
    # الأرقام المحجوزة لمسؤولي المنصة ما تتوزعش على أعضاء تانيين.
    return conn.execute("""SELECT COALESCE(MIN(uid),0)-1 FROM (
                          SELECT telegram_user_id AS uid FROM workspace_members WHERE telegram_user_id<0
                          UNION ALL
                          SELECT telegram_user_id AS uid FROM platform_admins WHERE telegram_user_id<0
                          )""").fetchone()[0]

def normalize_phone(phone):
    return "".join(ch for ch in (phone or "") if ch.isdigit())


def ensure_claim_code():
    """كود ربط مساحة العمل الموجودة (بيظهر في الكونسول مرة واحدة)."""
    with db() as conn:
        pending = conn.execute("""SELECT w.id FROM workspaces w
                                  JOIN workspace_members m ON m.workspace_id=w.id AND m.role='owner'
                                  WHERE COALESCE(m.phone,'')='' LIMIT 1""").fetchone()
    if pending is None:
        return ""
    code = get_platform_setting("claim_code", "")
    if not code:
        code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(6))
        set_platform_setting("claim_code", code)
    return code


def claim_workspace(code, phone, password, name=""):
    """ربط مساحة عمل موجودة (اللي فيها بيانات المستخدم) بحساب دخول من التطبيق."""
    expected = get_platform_setting("claim_code", "")
    if not expected or not code or not secrets.compare_digest(code.strip().upper(), expected.upper()):
        return None, "كود الربط غلط. هتلاقيه في كونسول السيرفر."
    phone = normalize_phone(phone)
    password = password or ""
    if len(phone) < 8:
        return None, "رقم الموبايل لازم يكون 8 أرقام على الأقل."
    if len(password) < 6:
        return None, "كلمة السر لازم 6 حروف أو أرقام على الأقل."
    name = (name or "").strip()
    with db() as conn:
        taken = conn.execute("SELECT 1 FROM workspace_members WHERE phone=? AND phone<>''", (phone,)).fetchone()
        if taken:
            return None, "الرقم ده متسجل قبل كده. سجّل دخول بكلمة السر."
        row = conn.execute("""SELECT m.telegram_user_id, m.workspace_id FROM workspace_members m
                              JOIN workspaces w ON w.id=m.workspace_id
                              WHERE m.role='owner' AND COALESCE(m.phone,'')=''
                              ORDER BY w.id LIMIT 1""").fetchone()
        if row is None:
            return None, "مفيش مساحة عمل قديمة محتاجة ربط. اعمل حساب جديد."
        conn.execute("""UPDATE workspace_members
                        SET phone=?, password_hash=?,
                            name=CASE WHEN COALESCE(name,'')='' THEN ? ELSE name END
                        WHERE telegram_user_id=?""",
                     (phone, hash_password(password), name, row[0]))
    set_platform_setting("claim_code", "")
    return {"user_id": row[0], "workspace_id": row[1]}, ""


SIGNUP_PLANS = ("workshop", "company", "contractor")


def register_app_account(company, name, phone, password, fresh_workspace=False, *,
                         plan_code=None, tax_id="", address="", company_phone="",
                         _provision_platform_admin=False):
    """إنشاء حساب من التطبيق نفسه، من غير أي حاجة لتلجرام.

    كل نداء بيعمل مساحة عمل جديدة وصاحبها. مفيش أي ربط بمساحة موجودة من هنا:
    الربط بمساحة قديمة بيبقى من /api/claim بكود سري بس.
    (fresh_workspace سايبينها للتوصيف القديم — النتيجة واحدة دلوقتي.)
    _provision_platform_admin بيعديه أمر التثبيت المحلي بس، مش الـAPI.
    """
    if any(value is not None and not isinstance(value, str) for value in
           (company, name, phone, password, plan_code, tax_id, address, company_phone)):
        return None, "راجع بيانات التسجيل."
    company = (company or "").strip()
    name = (name or "").strip()
    phone = normalize_phone(phone)
    password = password or ""
    if plan_code is not None and plan_code not in SIGNUP_PLANS:
        return None, "اختار باقة متاحة."
    if len(company) < 2 or len(name) < 2:
        return None, "اكتب اسم الشركة واسمك."
    if len(phone) < 8:
        return None, "رقم الموبايل لازم يكون 8 أرقام على الأقل."
    if len(password) < 6:
        return None, "كلمة السر لازم 6 حروف أو أرقام على الأقل."
    if _provision_platform_admin and len(password) < 12:
        return None, "كلمة سر مسؤول المنصة لازم تكون 12 حرف على الأقل."
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    password_hash = hash_password(password)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute("""SELECT m.telegram_user_id, m.workspace_id, m.role, m.status,
                                        a.telegram_user_id
                                   FROM workspace_members m LEFT JOIN platform_admins a
                                     ON a.telegram_user_id=m.telegram_user_id
                                  WHERE m.phone=? AND m.phone<>''""", (phone,)).fetchone()
        if exists:
            if _provision_platform_admin:
                if exists[4] is not None and exists[2:4] == ("owner", "active"):
                    return {"user_id": exists[0], "workspace_id": exists[1], "created": False}, ""
                return None, "الرقم ده لحساب موجود مش مسؤول منصة شغال. مفيش ترقية تلقائية."
            return None, "الرقم ده متسجل قبل كده. سجّل دخول بكلمة السر."
        # كل تسجيل بيعمل مساحة عمل جديدة، ومش بيلمس أي مساحة أو أي حساب موجود.
        # الربط بمساحة قديمة بيبقى من /api/claim بكود سري بس (claim_workspace).
        if plan_code and not conn.execute("SELECT 1 FROM plans WHERE code=? AND active=1",
                                          (plan_code,)).fetchone():
            return None, "اختار باقة متاحة."
        cur = conn.execute("""INSERT INTO workspaces(name,created_at,plan,tax_id,address,company_phone,tenant_uid)
                              VALUES(?,?,?,?,?,?,?)""",
                           (company, now, "signup_trial" if plan_code else "trial",
                            (tax_id or "").strip()[:40], (address or "").strip()[:240],
                            (company_phone or "").strip()[:40], uuid.uuid4().hex))
        workspace_id = cur.lastrowid
        if plan_code:
            start = datetime.strptime(now[:10], "%Y-%m-%d").date()
            until = (start + timedelta(days=TRIAL_DAYS)).isoformat()
            conn.execute("""INSERT INTO subscriptions(workspace_id,plan_code,starts_at,expires_at,
                             status,source,created_at) VALUES(?,?,?,?,'active','signup_trial',?)""",
                         (workspace_id, plan_code, start.isoformat(), until, now))
        user_id = _next_app_user_id(conn)
        conn.execute("""INSERT INTO workspace_members(workspace_id,telegram_user_id,role,joined_at,name,phone,password_hash)
                        VALUES(?,?,'owner',?,?,?,?)""",
                     (workspace_id, user_id, now, name, phone, password_hash))
        if _provision_platform_admin:
            conn.execute("INSERT INTO platform_admins(telegram_user_id,note,created_at) VALUES(?,?,?)",
                         (user_id, "provisioned by web installer", now))
    result = {"user_id": user_id, "workspace_id": workspace_id}
    if _provision_platform_admin:
        result["created"] = True
    return result, ""


def login_app_account(phone, password):
    phone = normalize_phone(phone)
    with db() as conn:
        row = conn.execute("""SELECT telegram_user_id, workspace_id, password_hash,
                                     COALESCE(status,'active') FROM workspace_members
                              WHERE phone=? AND phone<>''""", (phone,)).fetchone()
    if not row or not verify_password(password, row[2]):
        return None
    if row[3] == "suspended":
        return None
    return row[0], row[1]


def phone_is_suspended(phone):
    """هل الرقم ده لحساب موقوف؟ (عشان رسالة الدخول تبقى واضحة بدل «الرقم غلط»)."""
    phone = normalize_phone(phone)
    if not phone:
        return False
    with db() as conn:
        row = conn.execute("""SELECT COALESCE(status,'active') FROM workspace_members
                              WHERE phone=? AND phone<>''""", (phone,)).fetchone()
    return bool(row and row[0] == "suspended")


def member_name(tenant, user_id):
    with db() as conn:
        row = conn.execute("SELECT name FROM workspace_members WHERE workspace_id=? AND telegram_user_id=?",
                           (tenant, int(user_id))).fetchone()
    return (row[0] if row and row[0] else "")


def set_member_name(tenant, user_id, name):
    name = (name or "").strip()[:60]
    if not name:
        return False
    with db() as conn:
        cur = conn.execute("UPDATE workspace_members SET name=? WHERE workspace_id=? AND telegram_user_id=?",
                           (name, tenant, int(user_id)))
        return cur.rowcount > 0


def assign_contract(tenant, contract_id, technician_id=None):
    """يعيّن زيارة العقد لفني معيّن. None معناها إلغاء التعيين."""
    with db() as conn:
        if technician_id in (None, "", 0):
            cur = conn.execute("UPDATE contracts SET technician_id=NULL, technician='' WHERE id=? AND tenant_id=?",
                               (int(contract_id), tenant))
            return cur.rowcount > 0
        row = conn.execute("SELECT name FROM workspace_members WHERE workspace_id=? AND telegram_user_id=?",
                           (tenant, int(technician_id))).fetchone()
        if row is None:
            return False
        name = row[0] or ""
        cur = conn.execute("UPDATE contracts SET technician_id=?, technician=? WHERE id=? AND tenant_id=?",
                           (int(technician_id), name, int(contract_id), tenant))
        return cur.rowcount > 0


def list_members_named(tenant):
    with db() as conn:
        return conn.execute("""SELECT telegram_user_id, role, joined_at, name FROM workspace_members
                               WHERE workspace_id=? ORDER BY role='owner' DESC, joined_at""",
                            (tenant,)).fetchall()


def list_workspace_members(tenant):
    """أعضاء مساحة العمل: صاحب الشغل الأول وبعده الموظفين."""
    with db() as conn:
        return conn.execute("""SELECT telegram_user_id, role, joined_at FROM workspace_members
                               WHERE workspace_id=?
                               ORDER BY CASE role WHEN 'owner' THEN 0 ELSE 1 END, joined_at""",
                            (int(tenant),)).fetchall()


def member_status(tenant, user_id):
    """حالة العضو: active / suspended. None لو مش عضو أصلًا."""
    with db() as conn:
        row = conn.execute("SELECT COALESCE(status,'active') FROM workspace_members "
                           "WHERE workspace_id=? AND telegram_user_id=?",
                           (int(tenant), int(user_id))).fetchone()
    return row[0] if row else None


def list_workspace_members_full(tenant):
    """أعضاء مساحة العمل مع الحالة والاسم والدور."""
    with db() as conn:
        rows = conn.execute("""SELECT telegram_user_id, role, joined_at, COALESCE(name,''),
                                      COALESCE(phone,''), COALESCE(status,'active')
                               FROM workspace_members WHERE workspace_id=?
                               ORDER BY CASE role WHEN 'owner' THEN 0 ELSE 1 END, joined_at""",
                            (int(tenant),)).fetchall()
    return [{"user_id": r[0], "role": r[1], "joined_at": r[2], "name": r[3],
             "phone": r[4], "status": r[5]} for r in rows]


def set_member_status(tenant, user_id, status, actor_id=None):
    """إيقاف/إرجاع عضو. بيرفض إيقاف نفسك أو آخر صاحب مساحة شغال."""
    status = (status or "").strip().lower()
    if status not in ("active", "suspended"):
        return False, "الحالة غلط."
    tenant, user_id = int(tenant), int(user_id)
    with db() as conn:
        row = conn.execute("""SELECT role, COALESCE(status,'active') FROM workspace_members
                              WHERE workspace_id=? AND telegram_user_id=?""",
                           (tenant, user_id)).fetchone()
        if not row:
            return False, "العضو مش موجود في مساحة العمل"
        role, current = row[0], row[1]
        if status == "suspended":
            if actor_id is not None and int(actor_id) == user_id:
                return False, "مينفعش توقف حسابك أنت."
            if str(role) == "owner":
                active_owners = conn.execute(
                    """SELECT COUNT(*) FROM workspace_members
                       WHERE workspace_id=? AND role='owner' AND COALESCE(status,'active')='active'""",
                    (tenant,)).fetchone()[0]
                if int(active_owners or 0) <= 1:
                    return False, "مينفعش توقف آخر صاحب مساحة شغال."
        if current == status:
            return True, "الحالة زي ما هي."
        conn.execute("UPDATE workspace_members SET status=? WHERE workspace_id=? AND telegram_user_id=?",
                     (status, tenant, user_id))
        if status == "suspended":
            # الجلسات القديمة تتقفل فورًا.
            conn.execute("DELETE FROM app_sessions WHERE telegram_user_id=?", (user_id,))
    return True, ("تم إيقاف العضو" if status == "suspended" else "تم إرجاع العضو")


def workspace_role(tenant, user_id):
    try:
        with db() as conn:
            row = conn.execute("SELECT role FROM workspace_members WHERE workspace_id=? AND telegram_user_id=?",
                               (int(tenant), int(user_id))).fetchone()
        return str(row[0]) if row else None
    except Exception:
        return None


def set_member_role(tenant, user_id, role):
    if role not in ("owner", "staff"):
        return False, "الصلاحية لازم تكون owner أو staff"
    current = workspace_role(tenant, user_id)
    if not current:
        return False, "العضو مش موجود في مساحة العمل"
    if current == "owner" and role == "staff":
        owners = [r[0] for r in list_workspace_members(tenant) if str(r[1]) == "owner"]
        if len(owners) <= 1:
            return False, "لازم يفضل صاحب واحد على الأقل لمساحة العمل"
    with db() as conn:
        conn.execute("UPDATE workspace_members SET role=? WHERE workspace_id=? AND telegram_user_id=?",
                     (role, int(tenant), int(user_id)))
    return True, "تم تحديث الصلاحية"


def remove_workspace_member(tenant, user_id):
    current = workspace_role(tenant, user_id)
    if not current:
        return False, "العضو مش موجود في مساحة العمل"
    if current == "owner":
        owners = [r[0] for r in list_workspace_members(tenant) if str(r[1]) == "owner"]
        if len(owners) <= 1:
            return False, "مينفعش تشيل صاحب مساحة العمل الوحيد"
    with db() as conn:
        conn.execute("DELETE FROM workspace_members WHERE workspace_id=? AND telegram_user_id=?",
                     (int(tenant), int(user_id)))
    return True, "تم شيل العضو"


INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def create_invite(user_id):
    """كود دعوة 8 حروف، من غير حروف متلخبطة (0/O و1/I)، وصالح 24 ساعة."""
    membership = get_membership(user_id)
    if not membership or membership[1] not in ("owner", "admin"):
        return None
    expires = (datetime.now() + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        for _ in range(12):
            code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
            if conn.execute("SELECT 1 FROM workspace_invites WHERE code=?", (code,)).fetchone():
                continue
            conn.execute("INSERT INTO workspace_invites(code,workspace_id,created_by,expires_at) VALUES(?,?,?,?)",
                         (code, membership[0], int(user_id), expires))
            return code
    return None


def join_workspace_with_account(code, name, phone, password):
    """انضمام موظف من الواجهة بكود دعوة: بيعمل حساب جديد على نفس المساحة بدور staff.

    الكود لازم يكون موجود، مستخدمش قبل كده، ولسه في صلاحيته. الرقم مايتكررش.
    """
    code = (code or "").strip().upper()
    name = (name or "").strip()
    phone = normalize_phone(phone)
    password = password or ""
    if not code:
        return None, "اكتب كود الدعوة."
    if len(name) < 2:
        return None, "اكتب اسمك."
    if len(phone) < 8:
        return None, "رقم الموبايل لازم يكون 8 أرقام على الأقل."
    if len(password) < 6:
        return None, "كلمة السر لازم 6 حروف أو أرقام على الأقل."
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        invite = conn.execute("""SELECT workspace_id FROM workspace_invites
                                 WHERE code=? AND used_by IS NULL AND expires_at>?""",
                              (code, now)).fetchone()
        if not invite:
            return None, "الكود غلط أو انتهت صلاحيته أو اتستخدم قبل كده."
        workspace_id = int(invite[0])
        if conn.execute("SELECT 1 FROM workspace_members WHERE phone=? AND phone<>''", (phone,)).fetchone():
            return None, "الرقم ده متسجل قبل كده. سجّل دخول بكلمة السر."
        _plan = workspace_plan(workspace_id) or {}
        _max_users = int((_plan.get("limits") or {}).get("max_users") or 0)
        if not is_platform_owner_workspace(workspace_id) and _max_users:
            _members = conn.execute("SELECT COUNT(*) FROM workspace_members WHERE workspace_id=?",
                                    (workspace_id,)).fetchone()[0]
            if _members >= _max_users:
                return None, ("الباقة الحالية بتسمح بـ %d مستخدم بس. كلّم صاحب الشغل يرقّي الباقة."
                              % _max_users)
        user_id = _next_app_user_id()
        try:
            conn.execute("""INSERT INTO workspace_members(workspace_id,telegram_user_id,role,joined_at,name,phone,password_hash)
                            VALUES(?,?,'staff',?,?,?,?)""",
                         (workspace_id, user_id, now, name, phone, hash_password(password)))
        except sqlite3.IntegrityError:
            return None, "مش قادر أنضم للمساحة دي."
        conn.execute("UPDATE workspace_invites SET used_by=? WHERE code=?", (int(user_id), code))
    return {"user_id": user_id, "workspace_id": workspace_id}, ""


def join_workspace(user_id, code, name=""):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        invite = conn.execute("SELECT workspace_id FROM workspace_invites WHERE code=? AND used_by IS NULL AND expires_at>?",
                              (code.upper(), now)).fetchone()
        if not invite:
            return False
        try:
            conn.execute("""INSERT INTO workspace_members(workspace_id,telegram_user_id,role,joined_at,name)
                            VALUES(?,?,'staff',?,?)""",
                         (invite[0], int(user_id), now, (name or "").strip()))
            conn.execute("UPDATE workspace_invites SET used_by=? WHERE code=?", (int(user_id), code.upper()))
            return True
        except sqlite3.IntegrityError:
            return False

PDF_EN = {
    "فاتورة ضريبية مبسطة": "Simplified tax invoice",
    "إقرار ضريبة القيمة المضافة": "VAT return",
    "إشعار دائن": "Credit note",
    "كشف حساب": "Account statement",
    "الإجمالي": "Total",
    "الإجمالي المستحق": "Total due",
    "الإجمالي قبل الضريبة": "Subtotal",
    "إجمالي المبيعات (شامل الضريبة)": "Total sales (VAT included)",
    "الصافي المستحق": "Net due",
    "الضريبة على المبيعات": "Sales VAT",
    "ضريبة المدخلات (مصروفات)": "Input VAT (expenses)",
    "المتبقي": "Due",
    "المتبقي على العميل": "Customer balance",
    "البند": "Item",
    "البيان": "Description",
    "التاريخ": "Date",
    "الكمية": "Qty",
    "السعر": "Price",
    "القيمة": "Amount",
    "رقم الفاتورة": "Invoice number",
    "العميل": "Customer",
    "العنوان": "Address",
    "الهاتف": "Phone",
    "الرقم الضريبي": "Tax number",
    "الحالة": "Status",
    "السبب": "Reason",
    "الشهر": "Month",
    "المسؤول": "Prepared by",
    "الممول": "Taxpayer",
    "إشعارات": "Credit notes",
    "محصّل": "Collected",
    "مرتجع / خصم": "Refund / discount",
    "مفيش بنود مسجلة على الفاتورة.": "No line items recorded on this invoice.",
    "مفيش فواتير على العميل ده لسه.": "No invoices for this customer yet.",
    "دي فاتورة مبسطة للعميل النقدي. للفاتورة الضريبية الكاملة اطلب": "This is a simplified invoice for a cash customer. For the full tax invoice ask for",
    "الفاتورة الأصلية من البرنامج.": "the original invoice from the app.",
    "الإشعار ده بيقلل المتبقي على الفاتورة المرتبطة بقيمته.": "This credit note reduces the balance of the invoice it is linked to.",
    "الورقة دي ملخص حسابي للمراجعة مع المحاسب قبل التقديم على بوابة": "This sheet is a summary for review with your accountant before filing on the portal",
    "مصلحة الضرائب. مش بديل عن الإقرار الرسمي.": "of the tax authority. It is not a substitute for the official return.",
    "جنيه": "EGP",
    "ضريبة القيمة المضافة": "VAT",
    "ت:": "Tel:",
    "%s رقم: %s": "%s No.: %s",
    "فاتورة مبسطة": "Simplified invoice",
    "فاتورة ضريبية مبسطة": "Simplified tax invoice",
    "رقم": "No.",
    "إجمالي الفواتير": "Total invoiced",
    "إجمالي المحصّل": "Total collected",
    "إشعارات دائنة": "Credit notes"
}

_PDF_EN_ORDER = sorted(PDF_EN.keys(), key=len, reverse=True)


_PCT_IN_PARENS = re.compile(r"\((\d+(?:[.,]\d+)?)\s*%\)")


def _isolate_percent(text):
    """Keep «(14%)» as one left-to-right run so bidi doesn't print it as «(%14)»."""
    if not isinstance(text, str) or "%" not in text:
        return text
    return _PCT_IN_PARENS.sub(lambda m: "\u202a(%s%%)\u202c" % m.group(1), text)


def _pdf_translate(text):
    """يترجم ليبلات الـPDF للإنجليزي ويسيب بيانات العميل زي ما هي."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for ar in _PDF_EN_ORDER:
        if ar in out:
            out = out.replace(ar, PDF_EN[ar])
    return out


def _prepare_arabic_pdf(story, align=None, english=False):
    """Shape Arabic text and apply an embedded Arabic font when available."""
    font_path = _find_arabic_font()
    if font_path is None:
        raise RuntimeError(
            "ملف الخط العربي NotoNaskhArabic-Regular.ttf غير موجود. ضعه بجوار ملف البوت "
            "أو في مجلد fonts أو اضبط MAINTPRO_ARABIC_FONT."
        )
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
    except ImportError as exc:
        raise RuntimeError(
            "لتنسيق العربية داخل PDF ثبّت المكتبتين: pip install arabic-reshaper python-bidi"
        ) from exc

    if "MaintProArabic" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("MaintProArabic", str(font_path)))
    # ReportLab's Paragraph parser calls ps2tt(), which needs a family mapping
    # for custom font names (otherwise it raises "Can't map determine family").
    pdfmetrics.registerFontFamily(
        "MaintProArabic", normal="MaintProArabic", bold="MaintProArabic",
        italic="MaintProArabic", boldItalic="MaintProArabic"
    )

    ARABIC_RANGES = ((0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))

    def is_arabic_char(ch):
        cp = ord(ch)
        return any(lo <= cp <= hi for lo, hi in ARABIC_RANGES)

    def has_arabic(value):
        return isinstance(value, str) and any(is_arabic_char(ch) for ch in value)

    def shape(value):
        if not isinstance(value, str):
            return value
        if not has_arabic(value):
            return value
        return get_display(arabic_reshaper.reshape(_isolate_percent(value)))

    def wrap_latin_runs(text):
        """الحروف اللاتينية والأرقام والشرطات بتترسم بخط Helvetica.

        كتير من ملفات خطوط النسخ العربي بتبقى من غير الحروف اللاتينية،
        وكانت النتيجة إن اسم شركة إنجليزي أو تاريخ زي 2026-12-12 يطلع فاضي في الـPDF.
        """
        if not isinstance(text, str) or not text:
            return text
        pieces, buf, buf_arabic = [], [], None
        for ch in text:
            arabic = is_arabic_char(ch)
            if buf_arabic is None or arabic == buf_arabic:
                buf.append(ch)
                buf_arabic = arabic
            else:
                pieces.append((buf_arabic, "".join(buf)))
                buf, buf_arabic = [ch], arabic
        pieces.append((buf_arabic, "".join(buf)))
        out = []
        for arabic, chunk in pieces:
            if not chunk:
                continue
            if arabic:
                out.append(chunk)
            else:
                out.append('<font name="Helvetica">' + chunk + '</font>')
        return "".join(out)

    # Paragraphs resolve their font and text into fragments when they are built,
    # so changing .style or .text afterwards has no effect. Rebuild them instead.
    def rebuild(flowable):
        if isinstance(flowable, Paragraph):
            base = flowable.style
            if english:
                flowable = Paragraph(_pdf_translate(flowable.text), base)
            alignment = align if align is not None else (base.alignment if base.alignment in (1, 2) else TA_RIGHT)
            if has_arabic(flowable.text):
                style = ParagraphStyle(
                    "MaintProArabicBody", parent=base,
                    fontName="MaintProArabic", alignment=alignment,
                )
                return Paragraph(wrap_latin_runs(shape(flowable.text)), style)
            latin_style = ParagraphStyle(
                "MaintProLatinBody", parent=base,
                fontName="Helvetica", alignment=alignment,
            )
            return Paragraph(flowable.text, latin_style)
        if isinstance(flowable, KeepTogether):
            # البلوكات المجمّعة (التوقيع وتعليق الصورة) لازم تتظبط هي كمان،
            # وإلا العناوين العربية اللي جواها بتطلع مربعات.
            flowable._content = [rebuild(item) for item in flowable._content]
            return flowable
        if isinstance(flowable, Table):
            rows = []
            for row in flowable._cellvalues:
                new_row = []
                for cell in row:
                    if english and isinstance(cell, str):
                        cell = _pdf_translate(cell)
                    if isinstance(cell, str):
                        if has_arabic(cell):
                            new_row.append(Paragraph(wrap_latin_runs(shape(escape(cell))), ParagraphStyle(
                                "MaintProArabicCell", fontName="MaintProArabic", fontSize=9,
                                leading=13, alignment=(align if align is not None else TA_RIGHT)
                            )))
                        else:
                            new_row.append(Paragraph(escape(cell), ParagraphStyle(
                                "MaintProLatinCell", fontName="Helvetica", fontSize=9,
                                leading=13, alignment=TA_RIGHT
                            )))
                    elif isinstance(cell, Paragraph):
                        new_row.append(rebuild(cell))
                    else:
                        new_row.append(cell)
                rows.append(new_row)
            flowable._cellvalues = rows
            return flowable
        return flowable

    return [rebuild(item) for item in story]


def _find_arabic_font():
    """Locate the Arabic TTF: beside the script, in fonts/, in the working dir, or via env var."""
    here = Path(__file__).resolve().parent
    candidates = [here / "NotoNaskhArabic-Regular.ttf", here / "fonts" / "NotoNaskhArabic-Regular.ttf",
                  Path.cwd() / "NotoNaskhArabic-Regular.ttf"]
    env_path = os.getenv("MAINTPRO_ARABIC_FONT", "").strip()
    if env_path:
        candidates.insert(0, Path(env_path))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _register_arabic_pdf_font():
    """Register the Arabic font AND its family before any Paragraph is constructed."""
    font_path = _find_arabic_font()
    if font_path is None:
        raise RuntimeError("Arabic font file NotoNaskhArabic-Regular.ttf is missing beside the bot script.")
    if "MaintProArabic" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("MaintProArabic", str(font_path)))
    pdfmetrics.registerFontFamily(
        "MaintProArabic", normal="MaintProArabic", bold="MaintProArabic",
        italic="MaintProArabic", boldItalic="MaintProArabic"
    )


def make_pdf(title, story, language="ar", brand=None):
    _register_arabic_pdf_font()
    buff = BytesIO()
    doc = SimpleDocTemplate(buff, pagesize=A4, rightMargin=35, leftMargin=35, topMargin=35, bottomMargin=35)
    is_arabic = (language != "en")
    title_style = ParagraphStyle(
        "MaintProArabicTitle" if is_arabic else "MaintProEnglishTitle",
        parent=getSampleStyleSheet()["Title"],
        fontName="MaintProArabic" if is_arabic else "Helvetica-Bold",
        alignment=TA_RIGHT if is_arabic else TA_CENTER
    )
    footer_style = ParagraphStyle(
        "MaintProFooter", parent=getSampleStyleSheet()["Normal"],
        fontName="MaintProArabic" if is_arabic else "Helvetica", fontSize=7.5,
        textColor=colors.grey, alignment=TA_CENTER,
    )
    if not is_arabic:
        title = _pdf_translate(title)
    heading = []
    if brand:
        heading.append(Paragraph(escape(brand), ParagraphStyle(
            "MaintProWordmark", fontName="Helvetica-Bold", fontSize=9, leading=14,
            alignment=TA_RIGHT, textColor=colors.HexColor(PDF_NAVY))))
    content = heading + [Paragraph(escape(title), title_style), Spacer(1, 16)] + story
    content = _prepare_arabic_pdf(content, None if is_arabic else TA_LEFT, english=not is_arabic)
    doc.build(content)
    buff.seek(0)
    return buff


def create_quote_pdf(customer, quote_id, items, quote_date, total, language="ar"):
    """عرض السعر: ترويسة الشركة (بدون QR لأنه مش مستند ضريبي) + البنود + الإجمالي."""
    styles = getSampleStyleSheet()
    english = (language == "en")
    prof = _company_profile_safe()
    try:
        rate = 14.0 if prof.get("vat_rate") in (None, "") else float(prof.get("vat_rate"))
    except (TypeError, ValueError):
        rate = 14.0
    gross = float(total or 0)
    net = round(gross / (1 + rate / 100.0), 2) if rate else gross
    vat = round(gross - net, 2)
    totals = {"net": net, "vat": vat, "gross": gross, "rate": rate}
    currency = "EGP" if english else "جنيه"
    doc_no = "QT-%s-%04d" % (str(quote_date)[:4], int(quote_id))
    story = _doc_header(styles, doc_no,
                        "Quotation" if english else "عرض سعر",
                        str(quote_date)[:10], customer, totals,
                        language=language, qr=False)
    heads = ("Description", "Qty", "Unit price", "Total") if english else \
            ("الوصف", "الكمية", "سعر الوحدة", "الإجمالي")
    rows = [[Paragraph(h, _header_style()) for h in heads]]
    for item in items:
        line = float(item["quantity"]) * float(item["unit_price"])
        rows.append([Paragraph(escape(_pdf_value(item["description"])), styles["BodyText"]),
                     "%g" % float(item["quantity"]),
                     _money(float(item["unit_price"])),
                     _money(line)])
    if len(rows) == 1:
        rows.append([Paragraph("No items on this quotation." if english
                               else "مفيش بنود على العرض.", styles["BodyText"]), "", "", ""])
    body = rows if english else _rtl(rows)
    table = Table(body, colWidths=_cols([240, 70, 80, 90], "en" if english else "ar"), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 6)]))
    closing = ("Thank you for your business." if english
               else "شكرًا لثقتك. العرض ساري ١٤ يوم من تاريخه.")
    story += [table, Spacer(1, 12),
              _totals_block(styles, totals, currency=currency, language=language),
              Spacer(1, 14), Paragraph(escape(closing), styles["Normal"])]
    # نفس شكل الفاتورة: اسم البرنامج في سطر لوحده فوق، والعنوان العربي بعده.
    return make_pdf("Quotation" if english else "عرض سعر", story, language=language,
                    brand="MAINTPRO")


MAINT_REPORT_EN_LABELS = ["Report no.", "Date", "Company", "Customer", "Phone", "Equipment",
                          "Fault", "Work done", "Spare parts", "Technician"]


def signature_flowable(signature_path, max_width=240, max_height=90):
    """صورة التوقيع جاهزة للـPDF: مقصوصة على الرسم الفعلي وبحد أقصى ٢٤٠×٩٠ نقطة.

    كان بيتحط عرض ١٧٠ من غير ارتفاع، وكانفس التوقيع طوله ٥٧٢×٣٦٢ (اللوحة كلها)
    الصورة كانت بتطلع ~٢٧٠ نقطة طول فمش بتلاقي مكان في الصفحة فتنزل لوحدها في صفحة تانية.
    """
    from PIL import Image as _PILImage, ImageChops
    with _PILImage.open(str(signature_path)) as raw:
        img = raw.convert("RGBA")
    box = None
    alpha = img.getchannel("A")
    if alpha.getextrema()[0] < 250:
        # خلفية شفافة: الرسم هو اللي الـalpha بتاعه مش صفر.
        box = alpha.point(lambda a: 255 if a > 24 else 0).getbbox()
    else:
        # لوحة بيضاء (زي لوحة التوقيع في الواجهة): الرسم هو اللي مختلف عن الأبيض.
        rgb = img.convert("RGB")
        white = _PILImage.new("RGB", rgb.size, (255, 255, 255))
        diff = ImageChops.difference(rgb, white).convert("L")
        box = diff.point(lambda v: 255 if v > 28 else 0).getbbox()
    if box:
        pad = 6
        img = img.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                        min(img.width, box[2] + pad), min(img.height, box[3] + pad)))
    width, height = img.size
    if width < 2 or height < 2:
        raise ValueError("signature has no drawing")
    scale = min(float(max_width) / width, float(max_height) / height)
    buff = BytesIO()
    img.save(buff, "PNG")
    buff.seek(0)
    return RLImage(buff, width=round(width * scale, 2), height=round(height * scale, 2))


def create_maintenance_pdf(customer, report, signature_path=None, photos=None, meta=None,
                          checks=None, language="ar"):
    styles = getSampleStyleSheet()
    en = (language == "en")
    if en:
        labels = MAINT_REPORT_EN_LABELS
    else:
        labels = ["رقم التقرير", "التاريخ", "الشركة", "العميل", "الهاتف", "المعدة", "العطل",
                  "أعمال الصيانة", "قطع الغيار", "الفني المسؤول"]
    vals = [report[0], report[6], customer[1], customer[2], customer[3], report[1],
            report[2], report[3], report[4], report[5]]
    data = []
    for label, value in zip(labels, vals):
        text = "" if value is None else str(value).strip()
        if not text:
            # بيانات العميل الفاضية بتتشال خالص بدل «غير مسجل»؛ وخانات الشغل بتبقى «-».
            if label in (labels[2], labels[3], labels[4]):
                continue
            text = "-"
        data.append([Paragraph(escape(_pdf_value(text)), styles["BodyText"]),
                     Paragraph(escape(str(label)), styles["BodyText"])])
    t = Table(data, colWidths=[370, 125])
    t.setStyle(TableStyle([("BACKGROUND",(1,0),(1,-1),colors.lightgrey),
                           ("GRID",(0,0),(-1,-1),.5,colors.grey),
                           ("VALIGN",(0,0),(-1,-1),"TOP"),
                           ("PADDING",(0,0),(-1,-1),7)]))
    story = [t]
    if meta:
        extra = []
        if meta.get("checkin_at"):
            extra.append(["Arrival time" if en else "وقت الوصول", meta["checkin_at"]])
        if meta.get("checkout_at"):
            extra.append(["Departure time" if en else "وقت المغادرة", meta["checkout_at"]])
        if meta.get("duration_min") is not None:
            extra.append(["Visit duration" if en else "مدة الزيارة",
                          ("%s min" if en else "%s دقيقة") % meta["duration_min"]])
        if meta.get("lat") is not None and meta.get("lon") is not None:
            extra.append(["Visit location" if en else "موقع الزيارة",
                          "%.5f, %.5f" % (meta["lat"], meta["lon"])])
        if extra:
            et = Table([[Paragraph(escape(a), styles["BodyText"]),
                         Paragraph(escape(str(b)), styles["BodyText"])] for a, b in extra],
                       colWidths=[370, 125])
            et.setStyle(TableStyle([("BACKGROUND", (1, 0), (1, -1), colors.lightgrey),
                                    ("GRID", (0, 0), (-1, -1), .5, colors.grey),
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("PADDING", (0, 0), (-1, -1), 7)]))
            story += [Spacer(1, 12),
                      Paragraph("Visit details" if en else "بيانات الزيارة", styles["Heading3"]), et]
    if photos:
        safe_photos = []
        for entry in photos:
            # كل صورة ممكن تيجي مسار، أو dict فيه المسار والتعليق.
            if isinstance(entry, dict):
                path, caption = entry.get("path"), (entry.get("caption") or "").strip()
            else:
                path, caption = entry, ""
            try:
                if not path or not Path(path).is_file():
                    continue
                from PIL import Image as _PILImage
                with _PILImage.open(str(path)) as _img:
                    _img = _img.convert("RGB")
                    _img.thumbnail((1000, 1000))
                    _tmp = Path(tempfile.gettempdir()) / ("mp-photo-%s.jpg" % secrets.token_hex(4))
                    _img.save(str(_tmp), "JPEG", quality=80)
                safe_photos.append((str(_tmp), caption))
            except Exception:
                continue
        if safe_photos:
            story += [Spacer(1, 14),
                      Paragraph("Visit photos" if en else "صور الزيارة", styles["Heading3"])]
            for path, caption in safe_photos:
                try:
                    block = [RLImage(path, width=330, height=220, kind="proportional")]
                    if caption:
                        block.append(Spacer(1, 4))
                        block.append(Paragraph(escape(caption), styles["Normal"]))
                    block.append(Spacer(1, 10))
                    # KeepTogether عشان الصورة وتعليقها مايتقطعوش بين صفحتين.
                    story.append(KeepTogether(block))
                except Exception:
                    continue
    if checks:
        story += [Spacer(1, 14),
                  Paragraph("Visit checklist" if en else "قائمة الفحص", styles["Heading3"])]
        heads = ("Item", "Result", "Note") if en else ("البند", "النتيجة", "ملاحظة")
        yes, no = ("Done", "Note") if en else ("تم", "ملاحظة")
        crows = [[Paragraph(h, _header_style()) for h in heads]]
        for item in checks:
            crows.append([Paragraph(escape(_pdf_value(item.get("label"))), styles["BodyText"]),
                          yes if item.get("ok") else no,
                          Paragraph(escape(_pdf_value(item.get("note") or "")), styles["BodyText"])])
        ctable = Table(_tbl_dir(crows, language), colWidths=_cols([240, 70, 170], language),
                       repeatRows=1)
        ctable.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), .5, colors.grey),
            ("ALIGN", (0, 1), (1, -1), "CENTER"),
            ("PADDING", (0, 0), (-1, -1), 6)]))
        failed = len([c for c in checks if not c.get("ok")])
        total_line = ("Items: %d · with notes: %d" if en
                      else "إجمالي البنود: %d · فيها ملاحظات: %d") % (len(checks), failed)
        story += [ctable, Spacer(1, 8), Paragraph(total_line, styles["Normal"])]
    if signature_path and Path(signature_path).is_file():
        try:
            sig_flow = signature_flowable(signature_path)
        except Exception:
            sig_flow = None
        if sig_flow is not None:
            # العنوان والصورة في بلوك واحد: التوقيع لازم يقع تحت «توقيع العميل» في نفس الصفحة.
            story.append(KeepTogether([
                Spacer(1, 16),
                Paragraph("Customer signature" if en else "توقيع العميل", styles["Heading3"]),
                Spacer(1, 4),
                sig_flow,
            ]))
        else:
            story += [Spacer(1, 16),
                      Paragraph("Customer signature" if en else "توقيع العميل", styles["Heading3"]),
                      Paragraph("(signature image could not be added)" if en
                                else "(تعذر إدراج صورة التوقيع)", styles["Normal"])]
    return make_pdf("Service and maintenance report" if en else "تقرير خدمة وصيانة",
                    story, language=language)


def create_customer_profile_pdf(customer):
    styles = getSampleStyleSheet()
    story = [Paragraph("بيانات العميل", styles["Heading2"])]
    info = [["رقم العميل", customer[0]], ["الشركة", customer[1]], ["الاسم", customer[2]],
            ["الهاتف", customer[3]], ["العنوان", customer[4]]]
    info_rows = []
    for label, value in info:
        text = "" if value is None else str(value).strip()
        if not text and label != "رقم العميل":
            continue  # الخانة الفاضية بتتشال بدل «غير مسجل»
        info_rows.append([Paragraph(escape(_pdf_value(text)), styles["BodyText"]),
                          Paragraph(escape(str(label)), styles["BodyText"])])
    t = Table(info_rows, colWidths=[370,125])
    t.setStyle(TableStyle([("BACKGROUND",(1,0),(1,-1),colors.lightgrey),
                           ("GRID",(0,0),(-1,-1),.5,colors.grey), ("PADDING",(0,0),(-1,-1),7)]))
    story += [t, Spacer(1,18), Paragraph("سجل عروض الأسعار", styles["Heading2"])]
    quotes = get_quotes(customer[0])
    if not quotes:
        story.append(Paragraph("لا توجد عروض أسعار مسجلة.", styles["Normal"]))
    for qid, qdate, total in quotes:
        story.append(Paragraph(f"عرض سعر رقم {qid} | {escape(qdate)} | الإجمالي: {total:,.2f} جنيه", styles["Heading3"]))
        qrows = [[Paragraph(h, _header_style()) for h in ("الصنف / الوصف", "الكمية", "سعر الوحدة", "إجمالي الصنف")]]
        for desc, qty, price, line_total in get_quote_items(qid):
            qrows.append([Paragraph(escape(_pdf_value(desc)), styles["BodyText"]), str(qty),
                          f"{price:,.2f}", f"{line_total:,.2f}"])
        qt = Table(_rtl(qrows), colWidths=[95,95,50,245], repeatRows=1)
        qt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#243B53")),
                                ("TEXTCOLOR",(0,0),(-1,0),colors.white),
                                ("GRID",(0,0),(-1,-1),.5,colors.grey),
                                ("VALIGN",(0,0),(-1,-1),"TOP"), ("PADDING",(0,0),(-1,-1),5)]))
        story += [qt, Spacer(1,10)]
    story += [Spacer(1,10), Paragraph("سجل الصيانة", styles["Heading2"])]
    reports = get_maintenance_reports(customer[0])
    if not reports:
        story.append(Paragraph("لا توجد تقارير صيانة مسجلة.", styles["Normal"]))
    for r in reports:
        story.append(Paragraph(f"تقرير صيانة رقم {r[0]} | {escape(r[6])}", styles["Heading3"]))
        report_rows = [["المعدة", r[1]], ["العطل", r[2]], ["أعمال الصيانة", r[3]],
                       ["قطع الغيار", r[4] or "-"], ["الفني المسؤول", r[5] or "-"]]
        rt = Table([[Paragraph(escape(_pdf_value(b)), styles["BodyText"]),
                     Paragraph(escape(str(a)), styles["BodyText"])] for a,b in report_rows],
                    colWidths=[370,125])
        rt.setStyle(TableStyle([("BACKGROUND",(1,0),(1,-1),colors.lightgrey),
                                ("GRID",(0,0),(-1,-1),.5,colors.grey),
                                ("VALIGN",(0,0),(-1,-1),"TOP"), ("PADDING",(0,0),(-1,-1),6)]))
        story += [rt, Spacer(1,10)]
    who = _pdf_value(customer[1]) if (customer[1] or "").strip() else _pdf_value(customer[2])
    return make_pdf(f"الملف الشامل للعميل - {who}", story)



HELP_TEXT = """📘 *دليل استخدام MaintPro*

أهلاً بيك في MaintPro، نظام مبسط لإدارة شركات الصيانة والخدمات الفنية. الدليل ده هيعرّفك بكل جزء وإمتى تستخدمه.

━━━━━━━━━━━━━━━━
🧭 *خريطة النظام والقائمة الرئيسية*

1️⃣ *إدارة العملاء*
• ➕ إضافة عميل: سجّل اسم الشركة، اسم الشخص المسؤول، رقم الهاتف والعنوان.
• 👥 عرض العملاء: اعرض العملاء المسجلين في مساحة شركتك.
• ✏️ تعديل بيانات عميل: غيّر بيانات عميل باستخدام رقم ID.
• 📁 ملف العميل: استخرج ملف PDF يجمع بيانات العميل وعروض الأسعار وتقارير الصيانة الخاصة به.

2️⃣ *عروض الأسعار والفواتير*
• 📄 إنشاء عرض سعر: اختار العميل، أضف صنف أو أكثر، وحدد الكمية وسعر الوحدة. النظام يحسب الإجمالي ويحفظ العرض ويرسل PDF.
• 📋 سجل عروض الأسعار: راجع عروض السعر السابقة للعميل.
• 🧾 إصدار فاتورة: حوّل عرض سعر محفوظ إلى فاتورة.
• /pay رقم_الفاتورة المبلغ: سجّل تحصيل كلي أو جزئي على فاتورة، مثال: /pay 12 500
• 📌 المتأخرات والتحصيل أو /due: قائمة الفواتير اللي عليها فلوس، الأقدم الأول، مع عدد أيام التأخير.
• /remind رقم_الفاتورة: تجهزلك رسالة تذكير جاهزة تبعتها للعميل.
• 📷 ابعت صورة قطعة أو لوحة: البوت يقراها بالذكاء الاصطناعي ويجهزلك بند عرض سعر، ويسألك الكمية والسعر والعميل ويطلع العرض PDF.
• 🔧 تقرير صيانة: وفيه خطوة بتسألك عن القطع المستخدمة، فبتتخصم من المخزون لوحدها.
• 🔧 تقرير صيانة (تفاصيل): بعد ما تحفظ التقرير بيسألك على توقيع العميل. ابعت صورة التوقيع وهيتحط في آخر PDF، أو اكتب «تخطي».
• /backup: نسخة احتياطية كاملة من قاعدة البيانات تتبعتلك على تليجرام (لمسؤول النظام بس). وفي نسخة أسبوعية تلقائية كل سبت ٨ مساءً، وكمان نسخة محلية في فولدر backups جنب السكريبت.
• 💳 الاشتراك والدفع: حالة اشتراكك وطرق الدفع (إنستاباي / أورنج كاش) وازاي تفعّل بكود.
• /payinfo phone رقم: نفس الرقم لإنستاباي وأورنج كاش (وللتعديل التفصيلي: instapay / orange / note).
• /redeem الكود: تفعيل الاشتراك بكود وصلك بعد الدفع.
• /newcode عدد_الأيام [العدد]: إنشاء أكواد تفعيل (لمسؤول النظام بس).
• /plan: خطة مساحة العمل، كام عرض استخدمت وكام باقي، وتاريخ انتهاء الاشتراك.
• 💰 تسجيل تحصيل: زرار بيعرض الفواتير اللي عليها فلوس، تختار الفاتورة وتكتب المبلغ، والنظام يحدّث حالة الفاتورة (مدفوعة أو جزئية).
• 🧠 استشارة هندسية (نص أو صورة): في خطوة وصف المشكلة تقدر تبعت صورة، والبوت يوصف المشكلة منها ويكمّل التقرير.
• 📅 الملخص الأسبوعي أو /weekly: عروض وفواتير وتحصيلات ومصروفات وصافي آخر ٧ أيام، وكام على الحساب. وبيتبعت لوحده كل جمعة ٦ مساءً لو فيه نشاط.
• 🧰 قطع الغيار أو /parts: مخزون القطع بالكمية والتكلفة وقيمة المخزون، وبيعلّم القطع اللي وصلت للحد الأدنى.
• /part الاسم | الكمية | التكلفة: إضافة قطعة أو تزويدها، مثال: /part كونتاكتور 40A | 5 | 850
• /use الاسم | الكمية: صرف قطعة من المخزون، مثال: /use كونتاكتور 40A | 2
• 📈 هوامش الربح أو /margin: بيع وتكلفة وربح ونسبة هامش كل عرض سعر، وبيعلّم العروض اللي هامشها أقل من 15%.

3️⃣ *الصيانة والخدمات*
• 🔧 تقرير صيانة: سجّل المعدة والعطل وأعمال الإصلاح وقطع الغيار واسم الفني، وهيطلع تقرير PDF.
• 📚 سجل الصيانة: راجع تقارير الصيانة السابقة للعميل.

4️⃣ *الإدارة المالية*
• 💸 تسجيل مصروف: سجّل وصف المصروف وقيمته وتصنيفه.
• 📊 الأرباح والمبيعات: راجع إجمالي الفواتير والتحصيلات والمصروفات وصافي التدفق النقدي والمبالغ غير المحصلة.
• 📥 تصدير البيانات: نزّل نسخة من بيانات شركتك في ملف ZIP يحتوي على ملفات CSV.

━━━━━━━━━━━━━━━━
🏢 *الشركات والموظفين*

• أول مرة تستخدم البوت: ابعت /start واكتب اسم شركتك لإنشاء مساحة عمل.
• دعوة موظف: صاحب الشركة أو المدير يكتب /invite، وبعدها يرسل كود الدعوة للموظف.
• انضمام موظف: الموظف يكتب /join CODE مع استبدال CODE بكود الدعوة.
• كل شركة لها بيانات مستقلة؛ الموظف يشوف بيانات مساحة العمل اللي انضم ليها فقط.

━━━━━━━━━━━━━━━━
🔐 *أوامر مهمة*

/start — بدء الاستخدام أو الرجوع للقائمة الرئيسية.
/help — عرض دليل الاستخدام.
/invite — إنشاء دعوة لموظف (لصاحب الشركة أو المدير).
/join CODE — الانضمام لمساحة عمل باستخدام كود دعوة.
/cancel — إلغاء العملية الحالية أثناء خطوات الإدخال.
🔁 العقود والصيانة الدورية — /contracts للستة، /contract رقم للتفاصيل، /done رقم بعد الزيارة، /stopcontract رقم للإيقاف. البوت ينبهك تلقائيًا كل يوم الصبح بالزيارات المستحقة.
/pay ID المبلغ — تسجيل تحصيل على فاتورة.\n/consultation ID — عرض تقرير استشارة محفوظ.\n/retry_consultation ID — إعادة إنشاء تقرير استشارة محفوظ.\n/ai_status — حالة ربط الذكاء الاصطناعي.\n\n🔎 البحث عن عميل — البحث بالاسم أو الشركة أو الهاتف أو العنوان.\n🧠 استشارة هندسية بالذكاء الاصطناعي — إنشاء تقرير استشارة مبدئي.\n📑 سجل الاستشارات — متابعة الطلبات السابقة.

━━━━━━━━━━━━━━━━
💡 *نصائح لتجنب الأخطاء*

• احتفظ برقم ID العميل ورقم الفاتورة؛ هتحتاجهم في بعض العمليات.
• اكتب الكميات والأسعار كأرقام موجبة.
• راجع بيانات العميل قبل إنشاء عرض السعر أو تقرير الصيانة.
• سجّل التحصيل وقت استلام الفلوس، مش وقت إصدار الفاتورة.
• صافي التدفق النقدي = التحصيلات المسجلة − المصروفات المسجلة. وده مش بالضرورة صافي الربح المحاسبي.
• اعمل تصدير دوري واحتفظ بنسخة احتياطية آمنة.

لو اتلخبطت في أي خطوة، اكتب /start للرجوع للقائمة الرئيسية، أو /cancel لإلغاء العملية الحالية.

*MaintPro — خلّي إدارة شغلك أوضح وأسهل.*"""

async def unknown_command(update, context):
    await send_reply(update, context,
        "الأمر ده مش معروف.\nاكتب /help تشوف كل الأوامر، أو /start تعرض القائمة.",
        reply_markup=get_main_menu(context))


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["language"] = get_user_language(update.effective_user.id) or "ar"
    # Send the guide as plain text: Telegram Markdown can misread underscores
    # in commands such as /pay رقم_الفاتورة as an unclosed formatting entity.
    if get_user_language(update.effective_user.id) == "en":
        guide = ("MaintPro User Guide\n\nCreate quotations, manage customers, prepare maintenance reports, issue invoices, record expenses, review financial activity, export data, and request AI engineering consultations.\n\nCommands: /start - Main menu | /invite - Invite an employee | /join CODE - Join a workspace | /language - Change language | /cancel - Cancel current operation.\n\nImportant: Review AI-generated engineering reports with a qualified engineer before implementation.")
    else:
        guide = HELP_TEXT.replace("*", "")
    await send_reply(update, context, guide, reply_markup=get_main_menu(context))

async def continue_start(update, context):
    user_id = update.effective_user.id
    context.user_data["language"] = get_user_language(user_id) or context.user_data.get("language", "ar")
    membership = set_user_tenant(user_id)
    if membership:
        if context.user_data["language"] == "en":
            msg = f"Welcome to workspace: {membership[2]} ⚡\nRole: {membership[1]}\nChoose a service from the menu. Type /help for the user guide."
        else:
            msg = f"أهلاً بيك في مساحة عمل: {membership[2]} ⚡\nدورك: {membership[1]}\nاختار الخدمة من القائمة. لو أول مرة، افتح «دليل الاستخدام والخصائص» أو اكتب /help."
        await send_reply(update, context, msg, reply_markup=get_main_menu(context))
        return ConversationHandler.END
    context.user_data["workspace_onboarding"] = True
    if context.user_data["language"] == "en":
        msg = "Welcome to MaintPro ⚡\nEnter your company name to create your workspace.\nIf you are an employee joining an existing company, use /join CODE."
    else:
        msg = "أهلاً بيك في MaintPro ⚡\nقبل ما تبدأ، تقدر تشوف دليل الاستخدام بكتابة /help.\nاكتب اسم شركتك لإنشاء مساحة العمل الخاصة بيك.\nلو موظف وعايز تنضم لشركة موجودة، استخدم /join CODE"
    await send_reply(update, context, msg)
    return ONBOARD_COMPANY

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    language = get_user_language(update.effective_user.id)
    if not language:
        await show_language_options(update, context)
        return LANGUAGE_CHOICE
    context.user_data["language"] = language
    return await continue_start(update, context)

async def language_choice(update, context):
    choice = update.message.text.strip()
    if choice in ("🇬🇧 English", "English", "EN", "en"):
        language = "en"
    elif choice in ("🇪🇬 العربية", "العربية", "Arabic", "AR", "ar"):
        language = "ar"
    else:
        await show_language_options(update, context)
        return LANGUAGE_CHOICE
    set_user_language(update.effective_user.id, language)
    context.user_data["language"] = language
    await send_reply(update, context, "Language saved successfully." if language == "en" else "تم حفظ اللغة بنجاح.")
    return await continue_start(update, context)

async def language_start(update, context):
    context.user_data["language"] = "ar"
    await send_reply(update, context, "البرنامج شغال بالعربي دلوقتي.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def finish_onboarding(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    if len(name) < 2:
        await send_reply(update, context, "اكتب اسم شركة صحيح (حرفين على الأقل):")
        return ONBOARD_COMPANY
    wid = claim_or_create_workspace(update.effective_user.id, name)
    CURRENT_TENANT.set(wid)
    context.user_data.pop("workspace_onboarding", None)
    await send_reply(update, context, f"تم إنشاء مساحة العمل ({name}) بنجاح 🎉\nأنت صاحب الحساب. استخدم /invite لدعوة موظف.\nاكتب /help لقراءة دليل الاستخدام.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def invite_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = create_invite(update.effective_user.id)
    if not code:
        await send_reply(update, context, "الأمر ده متاح لصاحب مساحة العمل أو المدير فقط.")
        return
    await send_reply(update, context, f"كود دعوة الموظف: {code}\nصالح لمدة 24 ساعة ولموظف واحد.\nابعته للموظف وخليه يكتب: /join {code}")


async def join_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await send_reply(update, context, "استخدم الأمر بالشكل ده: /join CODE")
        return
    _full = " ".join(x for x in [(update.effective_user.first_name or ""),
                                 (update.effective_user.last_name or "")] if x).strip()
    ok = join_workspace(update.effective_user.id, context.args[0], _full)
    if not ok:
        await send_reply(update, context, "كود الدعوة غير صحيح أو منتهي أو مستخدم، أو حسابك منضم لمساحة عمل بالفعل.")
        return
    membership = set_user_tenant(update.effective_user.id)
    await send_reply(update, context, f"تم انضمامك لمساحة عمل {membership[2]} بنجاح.\nدورك: موظف", reply_markup=get_main_menu(context))

# إضافة عميل
async def add_start(update, context):
    clear_flow_data(context); await send_reply(update, context, "اكتب اسم الشركة:"); return ADD_COMPANY
async def add_company(update, context):
    value=update.message.text.strip()
    if len(value)<2:
        await send_reply(update, context, "اسم الشركة مطلوب (حرفين على الأقل):"); return ADD_COMPANY
    context.user_data["new_company"]=value; await send_reply(update, context, "اكتب اسم العميل:"); return ADD_NAME
async def add_name(update, context):
    value=update.message.text.strip()
    if len(value)<2:
        await send_reply(update, context, "اسم العميل مطلوب (حرفين على الأقل):"); return ADD_NAME
    context.user_data["new_name"] = value; await send_reply(update, context, "اكتب رقم الهاتف:"); return ADD_PHONE
async def add_phone(update, context):
    context.user_data["new_phone"] = update.message.text.strip(); await send_reply(update, context, "اكتب عنوان العميل:"); return ADD_ADDRESS
async def add_address(update, context):
    add_customer(context.user_data["new_company"],context.user_data["new_name"],context.user_data["new_phone"],update.message.text.strip())
    clear_flow_data(context); await send_reply(update, context, "تم حفظ العميل بنجاح ✅",reply_markup=get_main_menu(context)); return ConversationHandler.END
async def cancel_add(update, context):
    clear_flow_data(context); await send_reply(update, context, "تم الإلغاء.",reply_markup=get_main_menu(context)); return ConversationHandler.END

# عرض العملاء
async def show_customers(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context)); return
    language = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    blocks=[]
    for c in customers:
        if language == "en":
            blocks.append(f"ID: {c[0]}\nCompany: {c[1]}\nName: {c[2]}\nPhone: {c[3] or '-'}\nAddress: {c[4] or 'Not provided'}")
        else:
            blocks.append(f"ID: {c[0]}\nالشركة: {c[1]}\nالاسم: {c[2]}\nالهاتف: {c[3] or '-'}\nالعنوان: {c[4] or 'غير مسجل'}")
    heading = "📋 Customer List" if language == "en" else "📋 قائمة العملاء"
    msg=f"{heading} ({len(customers)}):\n\n" + "\n\n".join(blocks)
    # Split at customer boundaries so every customer appears exactly once.
    chunks=[]
    current=heading + f" ({len(customers)}):\n\n"
    for block in blocks:
        addition=block + "\n\n"
        if len(current)+len(addition)>3800 and current.strip():
            chunks.append(current.rstrip())
            current=heading + " (continued):\n\n" + addition
        else:
            current += addition
    if current.strip(): chunks.append(current.rstrip())
    for index, chunk in enumerate(chunks):
        await send_reply(update, context, chunk, reply_markup=get_main_menu(context) if index == len(chunks)-1 else None)

# تعديل بيانات عميل
async def edit_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return EDIT_ID
async def edit_choose_field(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب رقم ID صحيح:"); return EDIT_ID
    customer=get_customer(cid)
    if not customer:
        await send_reply(update, context, "العميل غير موجود، حاول تاني:"); return EDIT_ID
    context.user_data["edit_id"]=cid
    await send_reply(update, context, "اختار البيان:\n1- الشركة\n2- الاسم\n3- الهاتف\n4- العنوان"); return EDIT_FIELD
async def edit_get_field(update, context):
    fields={"1":"company","2":"name","3":"phone","4":"address"}
    choice=update.message.text.strip()
    if choice not in fields:
        await send_reply(update, context, "اختار رقم من 1 إلى 4:"); return EDIT_FIELD
    context.user_data["edit_field"]=fields[choice]
    await send_reply(update, context, "اكتب القيمة الجديدة:"); return EDIT_VALUE
async def edit_save(update, context):
    value=update.message.text.strip()
    if not value:
        await send_reply(update, context, "القيمة لا يمكن أن تكون فارغة. اكتبها تاني:"); return EDIT_VALUE
    ok=update_customer(context.user_data.pop("edit_id"),context.user_data.pop("edit_field"),value)
    await send_reply(update, context, "تم تعديل بيانات العميل ✅" if ok else "فشل التعديل.",reply_markup=get_main_menu(context))
    return ConversationHandler.END
async def cancel_edit(update, context):
    context.user_data.pop("edit_id",None); context.user_data.pop("edit_field",None)
    await send_reply(update, context, "تم إلغاء التعديل.",reply_markup=get_main_menu(context)); return ConversationHandler.END

# إنشاء عرض سعر متعدد الأصناف
async def quote_start(update, context):
    if not can_create_quote(tenant_id()):
        await send_reply(update, context, plan_blocked_message(tenant_id()), reply_markup=get_main_menu(context))
        return ConversationHandler.END
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "أضف عميل الأول.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    context.user_data["quote_items"]=[]
    await send_reply(update, context, "اختار ID العميل:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return QUOTE_CUSTOMER
async def quote_customer(update, context):
    lang = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "Enter a valid customer ID:" if lang == "en" else "اكتب ID صحيح:"); return QUOTE_CUSTOMER
    c=get_customer(cid)
    if not c:
        await send_reply(update, context, "Customer not found. Enter a valid ID:" if lang == "en" else "العميل غير موجود. اكتب ID صحيح:"); return QUOTE_CUSTOMER
    context.user_data["quote_customer"]=c
    msg = f"Selected: {c[1]} - {c[2]}\nEnter the first item description:" if lang == "en" else f"تم اختيار {c[1]} - {c[2]}\nاكتب وصف الصنف الأول:"
    await send_reply(update, context, msg); return QUOTE_DESC
async def quote_desc(update, context):
    lang = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    desc=update.message.text.strip()
    if not desc:
        await send_reply(update, context, "Description cannot be empty. Try again:" if lang == "en" else "الوصف لا يمكن أن يكون فارغًا:"); return QUOTE_DESC
    context.user_data["current_desc"]=desc
    await send_reply(update, context, "Enter quantity (greater than zero):" if lang == "en" else "اكتب الكمية (رقم أكبر من صفر):"); return QUOTE_QTY
async def quote_qty(update, context):
    lang = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    try:
        qty=Decimal(update.message.text.strip())
        if not qty.is_finite() or qty<=0: raise ValueError
    except (InvalidOperation,ValueError):
        await send_reply(update, context, "Invalid quantity. Enter a number greater than zero:" if lang == "en" else "الكمية غير صحيحة. اكتب رقم أكبر من صفر:"); return QUOTE_QTY
    context.user_data["current_qty"]=qty
    await send_reply(update, context, "Enter unit price in EGP:" if lang == "en" else "اكتب سعر الوحدة بالجنيه:"); return QUOTE_PRICE
async def quote_price(update, context):
    lang = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    try:
        price=Decimal(update.message.text.strip())
        if not price.is_finite() or price<=0: raise ValueError
    except (InvalidOperation,ValueError):
        await send_reply(update, context, "Invalid price. Enter a number greater than zero:" if lang == "en" else "السعر غير صحيح. اكتب رقم أكبر من صفر:"); return QUOTE_PRICE
    context.user_data["current_price"]=price
    await send_reply(update, context,
        "اكتب تكلفة الوحدة (اللي دفعته فيها فعلًا). اكتب 0 لو مش عايز تحسب الهامش على الصنف ده:")
    return QUOTE_COST


async def quote_cost(update, context):
    raw=update.message.text.strip().replace(",","").replace("٬","")
    if raw in ("تخطي","skip","تخطى"):
        cost=Decimal("0")
    else:
        try:
            cost=Decimal(raw)
            if not cost.is_finite() or cost<0: raise ValueError
        except (InvalidOperation,ValueError):
            await send_reply(update, context, "اكتب تكلفة صحيحة (رقم من صفر وأكبر)، أو 0 لو مش عايز تحسبها:")
            return QUOTE_COST
    price=context.user_data.pop("current_price")
    items=context.user_data["quote_items"]
    items.append({"description":context.user_data.pop("current_desc"),
                  "quantity":context.user_data.pop("current_qty"),
                  "unit_price":price,"cost":cost})
    item=items[-1]
    line_total=item["quantity"]*price
    line_cost=item["quantity"]*cost
    line_profit=line_total-line_cost
    await send_reply(update, context,
        f"تمت إضافة الصنف. إجمالي الصنف: {line_total:,.2f} جنيه\n"
        f"التكلفة: {line_cost:,.2f} | الربح: {line_profit:,.2f}\n\n"
        "هل تريد إضافة صنف آخر؟ اكتب نعم أو لا.")
    return QUOTE_MORE
async def quote_more(update, context):
    lang = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
    answer=update.message.text.strip().lower()
    if answer in ("نعم","اه","أيوه","ايوه","yes","y"):
        await send_reply(update, context, "Enter the next item description:" if lang == "en" else "اكتب وصف الصنف التالي:"); return QUOTE_DESC
    if answer not in ("لا","لأ","لا شكرا","no","n"):
        await send_reply(update, context, "Type Yes to add an item or No to finish:" if lang == "en" else "اكتب نعم لإضافة صنف أو لا لإنهاء العرض:"); return QUOTE_MORE
    customer=context.user_data["quote_customer"]
    items=context.user_data["quote_items"]
    qdate=datetime.now().strftime("%Y-%m-%d %H:%M")
    qid,total=save_quote(customer[0],items,qdate)
    cost_total=sum((x.get("cost",0)*x["quantity"] for x in items), Decimal("0"))
    profit_total=total-cost_total
    margin_pct=(profit_total/total*100) if total else Decimal("0")
    caption=(f"تم حفظ عرض السعر رقم {qid} ✅\nعدد الأصناف: {len(items)}\n"
             f"الإجمالي: {total:,.2f} جنيه\n"
             f"التكلفة: {cost_total:,.2f} | الربح: {profit_total:,.2f} | الهامش: {margin_pct:.0f}%")
    try:
        pdf=create_quote_pdf(customer,qid,items,qdate,total,language="ar")
        await update.message.reply_document(document=pdf,filename=f"Quotation_{qid}.pdf",caption=caption)
    except Exception as pdf_error:
        body="\n".join(f"• {x['description']} | {_qty(x['quantity'])} × {x['unit_price']:,.2f} = {x['quantity']*x['unit_price']:,.2f}" for x in items)
        await send_reply(update, context, f"{caption} (بدون PDF: {str(pdf_error)[:160]})\n\n{body}")
    clear_flow_data(context)
    await send_reply(update, context, "Returned to the main menu." if lang == "en" else "رجعناك للقائمة الرئيسية.",reply_markup=get_main_menu(context))
    return ConversationHandler.END
async def cancel_quote(update, context):
    clear_flow_data(context); await send_reply(update, context, "تم إلغاء عرض السعر.",reply_markup=get_main_menu(context)); return ConversationHandler.END

# سجل عروض الأسعار
async def quote_history_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل لعرض عروض الأسعار:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return QUOTE_HISTORY_CUSTOMER
async def quote_history_show(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID صحيح:"); return QUOTE_HISTORY_CUSTOMER
    customer=get_customer(cid)
    if not customer:
        await send_reply(update, context, "العميل غير موجود. حاول تاني:"); return QUOTE_HISTORY_CUSTOMER
    quotes=get_quotes(cid)
    if not quotes:
        await send_reply(update, context, "لا توجد عروض أسعار لهذا العميل.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, f"📋 سجل عروض الأسعار\n{customer[1]} - {customer[2]}\nعدد العروض: {len(quotes)}")
    for qid,qdate,total in quotes:
        items=get_quote_items(qid)
        lines="\n".join(f"• {d} | {_qty(qty)} × {price:,.2f} = {line:,.2f}" for d,qty,price,line in items)
        await send_reply(update, context, f"عرض رقم {qid}\nالتاريخ: {qdate}\n{lines}\nالإجمالي: {total:,.2f} جنيه")
    await send_reply(update, context, "انتهى سجل عروض الأسعار.",reply_markup=get_main_menu(context))
    return ConversationHandler.END

# تقارير الصيانة
async def maintenance_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "أضف عميل الأول.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return MAINT_CUSTOMER
async def maintenance_customer(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID صحيح:"); return MAINT_CUSTOMER
    c=get_customer(cid)
    if not c:
        await send_reply(update, context, "العميل غير موجود:"); return MAINT_CUSTOMER
    context.user_data["maint_customer"]=c
    await send_reply(update, context, "اكتب اسم المعدة:"); return MAINT_EQUIPMENT
async def maintenance_equipment(update, context):
    context.user_data["maint_equipment"]=update.message.text.strip(); await send_reply(update, context, "اكتب وصف العطل:"); return MAINT_PROBLEM
async def maintenance_problem(update, context):
    context.user_data["maint_problem"]=update.message.text.strip(); await send_reply(update, context, "اكتب أعمال الإصلاح:"); return MAINT_SOLUTION
async def maintenance_solution(update, context):
    context.user_data["maint_solution"]=update.message.text.strip(); await send_reply(update, context, "اكتب قطع الغيار أو لا يوجد:"); return MAINT_PARTS
async def maintenance_parts(update, context):
    context.user_data["maint_parts"]=update.message.text.strip()
    await send_reply(update, context,
        "هل استخدمت قطع من المخزون؟\n"
        "اكتب: الاسم | الكمية — وتقدر تكتب أكتر من قطعة مفصولة بفاصلة.\n"
        "مثال: كونتاكتور 40A | 2, كابل 4 مم | 10\n"
        "أو اكتب «لا» تكمّل من غير خصم.")
    return MAINT_STOCK
async def maintenance_technician(update, context):
    tech=update.message.text.strip()
    if not tech:
        await send_reply(update, context, "اكتب اسم الفني:"); return MAINT_TECHNICIAN
    c=context.user_data["maint_customer"]
    values=(c[0],context.user_data["maint_equipment"],context.user_data["maint_problem"],
            context.user_data["maint_solution"],context.user_data["maint_parts"],tech,
            datetime.now().strftime("%Y-%m-%d %H:%M"))
    add_maintenance_report(*values)
    reports=get_maintenance_reports(c[0])
    contract_note = ""
    try:
        for _contract in contracts_for_customer(c[0]):
            _days = _days_left(_contract[5])
            if _days is not None and _days <= 0:
                _new_due = advance_contract(_contract[0])
                contract_note = (f"\n\n🔁 العقد #{_contract[0]} اترحّل تلقائيًا: الزيارة الجاية {_new_due} "
                                 f"(كل {int(_contract[4] or 30)} يوم).")
                break
    except Exception:
        contract_note = ""
    context.user_data["maint_saved_report"]=reports[0]
    deducted=[]
    for name, quantity in context.user_data.get("maint_stock", []):
        part_id, remaining, _ = upsert_part(name, -quantity)
        if part_id:
            deducted.append(f"{name}: {_qty(quantity)} (المتبقي {_qty(remaining)})")
    stock_line = ""
    if deducted:
        stock_line = "\n\nاتخصم من المخزون:\n- " + "\n- ".join(deducted)
    await send_reply(update, context,
        f"تم حفظ تقرير الصيانة رقم {reports[0][0]} ✅{stock_line}{contract_note}\n\n"
        "لو عايز توقيع العميل، ابعت صورة توقيعه دلوقتي. أو اكتب «تخطي» عشان يتبعت من غير توقيع.")
    return MAINT_SIGNATURE
async def cancel_maintenance(update, context):
    for k in list(context.user_data):
        if k.startswith("maint_"): context.user_data.pop(k)
    await send_reply(update, context, "تم إلغاء تقرير الصيانة.",reply_markup=get_main_menu(context)); return ConversationHandler.END

# سجل الصيانة
async def history_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return HISTORY_CUSTOMER
async def history_show(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID صحيح:"); return HISTORY_CUSTOMER
    c=get_customer(cid)
    if not c:
        await send_reply(update, context, "العميل غير موجود:"); return HISTORY_CUSTOMER
    reports=get_maintenance_reports(cid)
    if not reports:
        await send_reply(update, context, "لا توجد تقارير صيانة لهذا العميل.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, f"📚 سجل الصيانة - {c[1]} / {c[2]} - عدد التقارير: {len(reports)}")
    for r in reports:
        await send_reply(update, context, f"تقرير {r[0]} | {r[6]}\nالمعدة: {r[1]}\nالعطل: {r[2]}\nالإصلاح: {r[3]}\nقطع الغيار: {r[4] or '-'}\nالمسؤول: {r[5] or '-'}")
    await send_reply(update, context, "انتهى السجل.",reply_markup=get_main_menu(context)); return ConversationHandler.END

# الملف الشامل للعميل
async def profile_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "مفيش عملاء مسجلين.",reply_markup=get_main_menu(context)); return ConversationHandler.END
    await send_reply(update, context, "اختار ID العميل لإنشاء ملفه الشامل:\n"+"\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers)); return PROFILE_CUSTOMER
async def profile_send(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب ID صحيح:"); return PROFILE_CUSTOMER
    c=get_customer(cid)
    if not c:
        await send_reply(update, context, "العميل غير موجود:"); return PROFILE_CUSTOMER
    quotes=get_quotes(cid); reports=get_maintenance_reports(cid)
    profile_caption=f"الملف الشامل للعميل {c[2]}\nعروض الأسعار: {len(quotes)} | تقارير الصيانة: {len(reports)}"
    try:
        pdf=create_customer_profile_pdf(c)
        await update.message.reply_document(document=pdf,filename=f"Customer_{cid}_Profile.pdf",
            caption=profile_caption)
    except Exception as pdf_error:
        await send_reply(update, context,
            f"{profile_caption}\nالشركة: {c[1]}\nالهاتف: {c[3] or '-'}\nالعنوان: {c[4] or 'غير مسجل'}\n"
            f"(بدون PDF: {str(pdf_error)[:160]})")
    await send_reply(update, context, "رجعناك للقائمة الرئيسية.",reply_markup=get_main_menu(context)); return ConversationHandler.END

async def cancel_simple(update, context):
    clear_flow_data(context)
    await send_reply(update, context, "تم إلغاء العملية.", reply_markup=get_main_menu(context))
    return ConversationHandler.END


# -------------------- الاستشارات الهندسية المدعومة بالذكاء الاصطناعي --------------------
def save_consultation(customer_id, service_type, site_location, project_type,
                      problem_description, urgency, budget, ai_report="", status="new"):
    with db() as conn:
        cur = conn.execute("""INSERT INTO consultations
            (customer_id,service_type,site_location,project_type,problem_description,
             urgency,budget,ai_report,status,created_at,tenant_id)
            SELECT ?,?,?,?,?,?,?,?,?,?,? WHERE EXISTS
            (SELECT 1 FROM customers WHERE id=? AND tenant_id=?)""",
            (customer_id,service_type,site_location,project_type,problem_description,
             urgency,budget,ai_report,status,datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             tenant_id(),customer_id,tenant_id()))
        return cur.lastrowid if cur.rowcount else None


def update_consultation_report(consultation_id, report, status):
    with db() as conn:
        conn.execute("UPDATE consultations SET ai_report=?,status=? WHERE id=? AND tenant_id=?",
                     (report,status,consultation_id,tenant_id()))


def list_consultations(limit=20):
    with db() as conn:
        return conn.execute("""SELECT x.id,c.company,c.name,x.service_type,x.status,x.created_at
            FROM consultations x JOIN customers c ON c.id=x.customer_id
            WHERE x.tenant_id=? AND c.tenant_id=? ORDER BY x.id DESC LIMIT ?""",
            (tenant_id(),tenant_id(),limit)).fetchall()


def get_consultation_report(consultation_id):
    with db() as conn:
        return conn.execute("SELECT ai_report,status FROM consultations WHERE id=? AND tenant_id=?",
                            (int(consultation_id),tenant_id())).fetchone()


def get_consultation_source(consultation_id):
    with db() as conn:
        return conn.execute("""SELECT service_type,site_location,project_type,
            problem_description,urgency,budget FROM consultations
            WHERE id=? AND tenant_id=?""", (int(consultation_id),tenant_id())).fetchone()


def gemini_enabled():
    return bool(GEMINI_API_KEY.strip() and GEMINI_API_KEY != "ضع_مفتاح_Gemini_هنا")


def _gemini_request_once(prompt, model):
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    payload = json.dumps({"model": model, "input": prompt}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY.strip()
    }, method="POST")
    with urllib.request.urlopen(req, timeout=90) as response:
        data = json.loads(response.read().decode("utf-8"))
    chunks=[]
    for step in data.get("steps", []):
        if step.get("type") == "model_output":
            for part in step.get("content", []):
                if part.get("type") == "text" and part.get("text"):
                    chunks.append(part["text"])
    result="\n".join(chunks).strip() or data.get("output_text", "").strip()
    if not result:
        raise RuntimeError("وصل رد من Gemini لكن لم أستطع استخراج التقرير النصي.")
    return result


def _gemini_consultation_call(prompt):
    if not gemini_enabled():
        raise RuntimeError("مفتاح Gemini API غير مضبوط")

    models = [GEMINI_MODEL]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_MODEL:
        models.append(GEMINI_FALLBACK_MODEL)
    errors=[]
    for model in models:
        # محاولتان إضافيتان فقط عند أخطاء الخدمة المؤقتة، بتأخير 1 ثم 2 ثانية.
        for attempt, delay in enumerate((0, 1, 2)):
            if delay:
                time.sleep(delay)
            try:
                return _gemini_request_once(prompt, model)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:600]
                errors.append(f"{model}: HTTP {exc.code} {detail}")
                if exc.code not in (429, 500, 502, 503, 504):
                    # الموديل مش متاح على المفتاح أو الطلب مرفوض: جرّب الموديل الاحتياطي بدل ما توقف.
                    break
                if attempt == 2:
                    break
            except (urllib.error.URLError, TimeoutError) as exc:
                errors.append(f"{model}: {exc}")
                if attempt == 2:
                    break
            except Exception as exc:
                raise RuntimeError(f"تعذر إنشاء التقرير: {exc}") from exc
    raise RuntimeError("تعذر إنشاء التقرير بعد إعادة المحاولة والنموذج الاحتياطي. " + " | ".join(errors)[-1400:])


def build_consultation_prompt(data):
    return f"""أنت مساعد إعداد تقارير لمكتب استشارات هندسية متعدد التخصصات.
اكتب تقريرًا عربيًا مهنيًا منظمًا بناءً على بيانات العميل التالية:
التخصص/الخدمة: {data['service']}
موقع المشروع: {data['site']}
نوع المشروع: {data['project']}
وصف المشكلة/المطلوب: {data['problem']}
درجة الاستعجال: {data['urgency']}
الميزانية التقريبية التي ذكرها العميل: {data['budget'] or 'غير محددة'}

التزم بالهيكل التالي:
1) ملخص تنفيذي ونطاق الطلب.
2) المعلومات المتاحة وما ينقص قبل إصدار توصية نهائية.
3) أسئلة فنية محددة يجب توجيهها للعميل أو جمعها ميدانيًا.
4) منهجية المعاينة والتحليل المقترحة خطوة بخطوة.
5) بدائل الحلول الممكنة ومزايا/قيود كل بديل، دون افتراض بيانات غير موجودة.
6) المخاطر الفنية والتشغيلية والسلامة وإجراءات التحكم.
7) المخرجات التي سيسلمها المكتب للعميل.
8) خطة تنفيذ مبدئية ومراحلها، مع توضيح أن المدد تقديرية وتحتاج تأكيدًا.
9) طريقة تسعير الخدمة وبنود عرض السعر التي ينبغي حسابها، ولا تخترع أسعار سوق أو كميات.
10) قرار مبدئي: هل البيانات كافية؟ وما الخطوة التالية؟

قواعد إلزامية:
- هذا تقرير فرز واستشارة أولية وليس تصميمًا تنفيذيًا أو اعتمادًا هندسيًا.
- لا تخترع أحمالًا أو مقاطع كابلات أو قواطع أو قيم حماية أو أقطار مواسير أو سعات معدات.
- لا تعتمد حسابات سلامة أو أحمال أو اختيار معدات دون القياسات والمخططات والمعايير المعتمدة ومراجعة مهندس مختص.
- لا تنسب اشتراطًا إلى كود أو معيار إلا إذا كنت متأكدًا من اسمه وإصداره؛ وإلا اذكر ضرورة التحقق من الكود المحلي الساري.
- إذا كانت المعلومات غير كافية، صرّح بذلك بوضوح ولا تملأ الفراغات بالتخمين.
- استخدم لغة عربية واضحة وعناوين ونقاط عملية، وميّز بين الحقائق والافتراضات والتوصيات.
"""


async def search_customer_start(update, context):
    await send_reply(update, context, "اكتب اسم الشركة أو اسم العميل أو رقم الهاتف أو جزء من العنوان:")
    return SEARCH_CUSTOMER


async def search_customer_result(update, context):
    term=update.message.text.strip()
    if len(term)<2:
        await send_reply(update, context, "اكتب حرفين على الأقل للبحث:")
        return SEARCH_CUSTOMER
    rows=search_customers(term)
    if not rows:
        await send_reply(update, context, "ملقتش عميل مطابق للبحث.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    msg="🔎 نتائج البحث:\n\n"+"\n\n".join(
        f"ID: {c[0]}\nالشركة: {c[1]}\nالاسم: {c[2]}\nالهاتف: {c[3] or '-'}\nالعنوان: {c[4] or 'غير مسجل'}"
        for c in rows)
    await send_reply(update, context, msg[:3900],reply_markup=get_main_menu(context))
    return ConversationHandler.END


async def consultation_start(update, context):
    customers=get_customers()
    if not customers:
        await send_reply(update, context, "لازم تضيف العميل الأول من «إضافة عميل».",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    context.user_data["consultation"]={}
    await send_reply(update, context, "🧠 استشارة هندسية جديدة\nاكتب ID العميل:\n"+
        "\n".join(f"{c[0]} - {c[1]} - {c[2]}" for c in customers[-40:]))
    return CONSULT_CUSTOMER


async def consultation_customer(update, context):
    try: cid=int(update.message.text.strip())
    except ValueError:
        await send_reply(update, context, "اكتب رقم ID صحيح:"); return CONSULT_CUSTOMER
    customer=get_customer(cid)
    if not customer:
        await send_reply(update, context, "العميل غير موجود في مساحة عملك. اكتب ID صحيح:"); return CONSULT_CUSTOMER
    context.user_data["consultation"]["customer_id"]=cid
    await send_reply(update, context, "حدد نوع الخدمة/التخصص (مثال: تصميم كهرباء، مراجعة لوحات، طاقة شمسية، تكييف، صيانة، حصر كميات، إشراف):")
    return CONSULT_SERVICE


async def consultation_service(update, context):
    v=update.message.text.strip()
    if len(v)<3: await send_reply(update, context, "اكتب نوع الخدمة بشكل أوضح:"); return CONSULT_SERVICE
    context.user_data["consultation"]["service"]=v
    await send_reply(update, context, "اكتب موقع المشروع (المدينة/المنطقة، بدون بيانات حساسة غير ضرورية):")
    return CONSULT_SITE


async def consultation_site(update, context):
    v=update.message.text.strip()
    if len(v)<2: await send_reply(update, context, "اكتب موقع المشروع:"); return CONSULT_SITE
    context.user_data["consultation"]["site"]=v
    await send_reply(update, context, "ما نوع المشروع؟ (مصنع، مبنى سكني، محل، محطة، مزرعة، غير ذلك):")
    return CONSULT_PROJECT


async def consultation_project(update, context):
    v=update.message.text.strip()
    if len(v)<2: await send_reply(update, context, "اكتب نوع المشروع:"); return CONSULT_PROJECT
    context.user_data["consultation"]["project"]=v
    await send_reply(update, context, "اشرح المشكلة أو المطلوب بالتفصيل، واذكر أي قراءات أو بيانات متاحة. لا ترسل أسرارًا أو بيانات شخصية:")
    return CONSULT_PROBLEM


async def consultation_problem(update, context):
    v=(update.message.text or '').strip()
    if len(v)<10:
        await send_reply(update, context, "محتاج وصف أوضح (10 أحرف على الأقل)، أو ابعت صورة المشكلة وأنا أوصفها:")
        return CONSULT_PROBLEM
    context.user_data["consultation"]["problem"]=v
    await send_reply(update, context, "ما درجة الاستعجال؟ اكتب: عادي / خلال أسبوع / عاجل / حالة طوارئ")
    return CONSULT_URGENCY


async def consultation_urgency(update, context):
    v=update.message.text.strip()
    context.user_data["consultation"]["urgency"]=v
    await send_reply(update, context, "هل فيه ميزانية تقريبية؟ اكتب المبلغ بالجنيه أو (غير محددة):")
    return CONSULT_BUDGET


async def consultation_budget(update, context):
    v=update.message.text.strip()
    data=context.user_data.get("consultation",{})
    data["budget"]="" if v in ("غير محددة","مش محددة","لا يوجد") else v
    consultation_id=save_consultation(data["customer_id"],data["service"],data["site"],
        data["project"],data["problem"],data["urgency"],data["budget"],
        status="processing" if gemini_enabled() else "waiting_ai")
    if not consultation_id:
        context.user_data.pop("consultation",None)
        await send_reply(update, context, "تعذر حفظ الاستشارة. راجع العميل وحاول مرة تانية.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    if not gemini_enabled():
        context.user_data.pop("consultation",None)
        await send_reply(update, context, 
            f"تم تسجيل طلب الاستشارة رقم {consultation_id} ✅\n"
            "لكن الذكاء الاصطناعي غير مفعّل بعد. لتفعيله: أنشئ مفتاح Gemini API من Google AI Studio، "
            "ثم ضعه محليًا في المتغير GEMINI_API_KEY أعلى الملف. لا ترسله هنا.\n"
            "بعد ضبط المفتاح، أعد إرسال الطلب لإنشاء التقرير.",reply_markup=get_main_menu(context))
        return ConversationHandler.END
    await send_reply(update, context, "تم تسجيل الطلب. جاري إعداد تقرير فني مبدئي بالذكاء الاصطناعي... ⏳")
    prompt=build_consultation_prompt(data)
    try:
        report=await asyncio.to_thread(_gemini_consultation_call,prompt)
        update_consultation_report(consultation_id,report,"ai_draft_ready")
        # PDF إذا كان الخط العربي متاحًا، وإلا نرسل التقرير كنص.
        try:
            styles=getSampleStyleSheet()
            safe_report=escape(report).replace("\n","<br/>")
            pdf=make_pdf(f"تقرير استشارة هندسية مبدئي رقم {consultation_id}",[
                Paragraph(f"رقم الطلب: {consultation_id}",styles["Heading2"]),
                Paragraph("مسودة آلية للمراجعة والاعتماد بواسطة مهندس مختص.",styles["Normal"]),
                Spacer(1,10),Paragraph(safe_report,ParagraphStyle(
                    "ConsultReport",parent=styles["BodyText"],leading=15,alignment=TA_RIGHT))])
            await update.message.reply_document(document=pdf,filename=f"Engineering_Consultation_{consultation_id}.pdf",
                caption=f"مسودة التقرير الفني للاستشارة رقم {consultation_id}. يلزم تدقيق واعتماد مهندس مختص.")
        except Exception as pdf_error:
            await send_reply(update, context, "تعذر تجهيز PDF (راجع ملف الخط العربي)، هبعت التقرير كنص.")
            for i in range(0,len(report),3800):
                await send_reply(update, context, report[i:i+3800])
        await send_reply(update, context, "تم حفظ التقرير في سجل الاستشارات. راجعه هندسيًا قبل إرساله للعميل أو تنفيذ أي توصية.",reply_markup=get_main_menu(context))
    except Exception as exc:
        update_consultation_report(consultation_id,"", "ai_error")
        await send_reply(update, context, 
            f"تم حفظ الطلب رقم {consultation_id} لكن إنشاء التقرير فشل: {str(exc)[:700]}\n"
            "راجع اتصال الإنترنت ومفتاح Gemini وحدود الاستخدام، ثم أعد المحاولة لاحقًا.",reply_markup=get_main_menu(context))
    context.user_data.pop("consultation",None)
    return ConversationHandler.END


async def consultation_report_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /consultation رقم_الاستشارة")
        return
    try:
        consultation_id=int(context.args[0])
    except ValueError:
        await send_reply(update, context, "اكتب رقم استشارة صحيح.")
        return
    row=get_consultation_report(consultation_id)
    if not row:
        await send_reply(update, context, "رقم الاستشارة غير موجود في مساحة عملك.")
        return
    if not row[0]:
        await send_reply(update, context, f"لا يوجد تقرير محفوظ حتى الآن. الحالة: {row[1]}")
        return
    await send_reply(update, context, f"📄 التقرير المحفوظ للاستشارة رقم {consultation_id}:")
    for i in range(0,len(row[0]),3800):
        await send_reply(update, context, row[0][i:i+3800])


async def retry_consultation_command(update, context):
    if not context.args:
        await send_reply(update, context, "الاستخدام: /retry_consultation رقم_الاستشارة\nمثال: /retry_consultation 1")
        return
    try:
        consultation_id=int(context.args[0])
    except ValueError:
        await send_reply(update, context, "اكتب رقم استشارة صحيح.")
        return
    source=get_consultation_source(consultation_id)
    if not source:
        await send_reply(update, context, "رقم الاستشارة غير موجود في مساحة عملك.")
        return
    if not gemini_enabled():
        await send_reply(update, context, "مفتاح Gemini غير مضبوط. لم يتم إرسال أي طلب.")
        return
    data={"service":source[0],"site":source[1],"project":source[2],
          "problem":source[3],"urgency":source[4],"budget":source[5] or ""}
    update_consultation_report(consultation_id,"","processing")
    await send_reply(update, context, f"جاري إعادة إنشاء تقرير الاستشارة رقم {consultation_id} من البيانات المحفوظة... ⏳")
    try:
        report=await asyncio.to_thread(_gemini_consultation_call,build_consultation_prompt(data))
        update_consultation_report(consultation_id,report,"ai_draft_ready")
        for i in range(0,len(report),3800):
            await send_reply(update, context, report[i:i+3800])
        await send_reply(update, context, "تم حفظ التقرير بنجاح. راجعه هندسيًا قبل اعتماده.",reply_markup=get_main_menu(context))
    except Exception as exc:
        update_consultation_report(consultation_id,"","ai_error")
        await send_reply(update, context, f"إعادة المحاولة لم تنجح: {str(exc)[:1800]}\nالطلب ما زال محفوظًا؛ يمكنك المحاولة لاحقًا بنفس الأمر.",reply_markup=get_main_menu(context))


async def ai_status_command(update, context):
    enabled=gemini_enabled()
    await send_reply(update, context, 
        f"حالة الذكاء الاصطناعي: {'مفعّل' if enabled else 'غير مفعّل'}\n"
        f"النموذج: {GEMINI_MODEL}\n"
        "المفتاح لا يتم عرضه أو إرساله في الرد."
    )


async def consultations_history(update, context):
    rows=list_consultations()
    if not rows:
        await send_reply(update, context, "مفيش استشارات مسجلة حتى الآن.",reply_markup=get_main_menu(context)); return
    labels={"new":"New","waiting_ai":"Waiting for AI","processing":"Processing","ai_draft_ready":"Draft ready for review","ai_error":"Report generation failed"}
    msg="📑 آخر الاستشارات:\n\n"+"\n\n".join(
        f"رقم: {r[0]}\nالعميل: {r[1]} - {r[2]}\nالتخصص: {r[3]}\nالحالة: {labels.get(r[4],r[4])}\nالتاريخ: {r[5]}"
        for r in rows)
    await send_reply(update, context, msg[:3900],reply_markup=get_main_menu(context))


async def handle_message(update, context):
    if update.message.text in ("🌐 تغيير اللغة", "🌐 Change Language"):
        await show_language_options(update, context)
        return
    if update.message.text in ("ℹ️ دليل الاستخدام والخصائص", "ℹ️ Help & User Guide"):
        await help_command(update, context)
    elif update.message.text in ("👥 عرض العملاء", "👥 View Customers"):
        await show_customers(update, context)
    elif update.message.text in ("📑 سجل الاستشارات", "📑 Consultation History"):
        await consultations_history(update, context)
    else:
        await send_reply(update, context, "اختار خدمة من القائمة أو اكتب /start لعرضها.",reply_markup=get_main_menu(context))



def tenant_required(func):
    @wraps(func)
    async def wrapped(update, context, *args, **kwargs):
        context.user_data["language"] = get_user_language(update.effective_user.id) or context.user_data.get("language", "ar")
        membership = set_user_tenant(update.effective_user.id)
        if not membership:
            await send_reply(update, context, "لازم تنشئ مساحة عمل أو تنضم لشركة الأول. استخدم /start أو /join CODE")
            return ConversationHandler.END
        return await func(update, context, *args, **kwargs)
    return wrapped


# All existing customer/quotation/maintenance handlers run inside the caller's workspace.
for _handler_name in (
    "add_start", "add_company", "add_name", "add_phone", "add_address", "cancel_add",
    "show_customers", "search_customer_start", "search_customer_result", "consultation_start",
    "consultation_customer", "consultation_service", "consultation_site", "consultation_project",
    "consultation_problem", "consultation_urgency", "consultation_budget", "consultations_history",
    "consultation_report_command", "retry_consultation_command", "ai_status_command",
    "edit_start", "edit_choose_field", "edit_get_field", "edit_save", "cancel_edit",
    "quote_start", "quote_customer", "quote_desc", "quote_qty", "quote_price", "quote_more", "cancel_quote",
    "quote_history_start", "quote_history_show", "maintenance_start", "maintenance_customer",
    "maintenance_equipment", "maintenance_problem", "maintenance_solution", "maintenance_parts",
    "maintenance_technician", "cancel_maintenance", "history_start", "history_show", "profile_start",
    "profile_send", "cancel_simple", "handle_message", "profit_dashboard", "export_data", "invoice_start", "invoice_create", "expense_start", "expense_desc", "expense_amount", "expense_category", "pay_command", "arrears_command", "remind_command", "margins_command", "parts_command", "part_add_command", "part_use_command", "photo_start", "photo_qty", "photo_price", "photo_customer", "maintenance_signature", "weekly_command", "payment_start", "payment_invoice", "payment_amount", "consultation_problem_photo", "plan_command", "maintenance_stock", "redeem_command", "subscription_command"
):
    globals()[_handler_name] = tenant_required(globals()[_handler_name])


ERROR_NOTIFY_MINUTES = 60


def error_signature(where, error):
    return "%s | %s" % (str(where)[:60], str(error)[:120])


def log_error(where, error, tenant=None, user_id=None):
    """تسجيل أي خطأ غير متوقع عشان يتراجع من التطبيق."""
    message = str(error)[:500]
    detail = traceback.format_exc()
    if not detail.strip() or detail.strip() == "NoneType: None":
        detail = message
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with db() as conn:
            cur = conn.execute(
                """INSERT INTO error_log(tenant_id,user_id,signature,where_text,message,detail,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (tenant, user_id, error_signature(where, error), str(where)[:120],
                 message, detail[:4000], now))
            return cur.lastrowid
    except Exception:
        return None


def should_notify_error(where, error, minutes=ERROR_NOTIFY_MINUTES):
    """تنبيه واحد لكل نوع خطأ كل ساعة، عشان المالك ميتغرقش في رسائل."""
    cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT 1 FROM error_log WHERE signature=? AND notified=1 AND created_at>=? LIMIT 1",
                (error_signature(where, error), cutoff)).fetchone()
        return row is None
    except Exception:
        return True


def mark_error_notified(error_id):
    if not error_id:
        return
    try:
        with db() as conn:
            conn.execute("UPDATE error_log SET notified=1 WHERE id=?", (int(error_id),))
    except Exception:
        pass


def error_stats(limit=20):
    with db() as conn:
        return conn.execute(
            """SELECT signature, where_text, message, COUNT(*) AS times,
                      MAX(created_at) AS last_at, MIN(created_at) AS first_at
               FROM error_log GROUP BY signature ORDER BY last_at DESC LIMIT ?""",
            (int(limit),)).fetchall()


def recent_errors(limit=50):
    with db() as conn:
        return conn.execute(
            """SELECT id, tenant_id, user_id, where_text, message, created_at
               FROM error_log ORDER BY id DESC LIMIT ?""", (int(limit),)).fetchall()


def clear_errors():
    with db() as conn:
        conn.execute("DELETE FROM error_log")


async def global_error_handler(update, context):
    error = getattr(context, "error", None) or RuntimeError("خطأ غير معروف")
    user_id = None
    where = "handler"
    try:
        if getattr(update, "effective_user", None):
            user_id = update.effective_user.id
        if getattr(update, "callback_query", None):
            where = "callback"
        elif getattr(update, "message", None):
            where = "message"
    except Exception:
        pass
    tenant = CURRENT_TENANT.get(None)
    error_id = log_error(where, error, tenant=tenant, user_id=user_id)
    try:
        if should_notify_error(where, error):
            mark_error_notified(error_id)
            admins = set(platform_admin_ids())
            legacy = legacy_admin_id()
            if not admins and legacy:
                admins = {legacy}
            text = ("خطأ غير متوقع في MaintPro\n"
                    "المكان: %s\nالمستخدم: %s\nالخطأ: %s\n\n"
                    "كل الأخطاء في التطبيق: تبويب الأخطاء." %
                    (where, user_id or "-", str(error)[:300]))
            for admin in admins:
                try:
                    await context.bot.send_message(chat_id=int(admin), text=text)
                except Exception:
                    pass
    except Exception:
        pass
    try:
        if getattr(update, "effective_message", None):
            await update.effective_message.reply_text(
                "حصل خطأ غير متوقع، سجلته. جرب تاني، ولو اتكرر صاحب البرنامج هيشوفه.")
    except Exception:
        pass


def build_app():
    request=HTTPXRequest(connection_pool_size=10,connect_timeout=30,read_timeout=30,write_timeout=30,pool_timeout=30)
    app=ApplicationBuilder().token(TOKEN).request(request).concurrent_updates(False).post_init(_post_init).build()
    app.add_error_handler(global_error_handler)
    app.add_handler(ConversationHandler(entry_points=[CommandHandler("start", start)],
        states={LANGUAGE_CHOICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, language_choice)], ONBOARD_COMPANY: [MessageHandler(filters.TEXT & ~filters.COMMAND, finish_onboarding)]},
        fallbacks=[CommandHandler("cancel", cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[CommandHandler("language", language_start)],
        states={LANGUAGE_CHOICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, language_choice)],
                ONBOARD_COMPANY: [MessageHandler(filters.TEXT & ~filters.COMMAND, finish_onboarding)]},
        fallbacks=[CommandHandler("cancel", cancel_simple)], allow_reentry=True))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("invite", invite_command))
    app.add_handler(CommandHandler("join", join_command))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:➕ إضافة عميل|➕ Add Customer)$"),add_start)],
        states={ADD_COMPANY:[MessageHandler(filters.TEXT & ~filters.COMMAND,add_company)],
                ADD_NAME:[MessageHandler(filters.TEXT & ~filters.COMMAND,add_name)],
                ADD_PHONE:[MessageHandler(filters.TEXT & ~filters.COMMAND,add_phone)],
                ADD_ADDRESS:[MessageHandler(filters.TEXT & ~filters.COMMAND,add_address)]},
        fallbacks=[CommandHandler("cancel",cancel_add)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:✏️ تعديل بيانات عميل|✏️ Edit Customer)$"),edit_start)],
        states={EDIT_ID:[MessageHandler(filters.TEXT & ~filters.COMMAND,edit_choose_field)],
                EDIT_FIELD:[MessageHandler(filters.TEXT & ~filters.COMMAND,edit_get_field)],
                EDIT_VALUE:[MessageHandler(filters.TEXT & ~filters.COMMAND,edit_save)]},
        fallbacks=[CommandHandler("cancel",cancel_edit)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:📄 إنشاء عرض سعر|📄 Create Quotation)$"),quote_start)],
        states={QUOTE_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_customer)],
                QUOTE_DESC:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_desc)],
                QUOTE_QTY:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_qty)],
                QUOTE_PRICE:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_price)],
                QUOTE_MORE:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_more)],
                QUOTE_COST:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_cost)]},
        fallbacks=[CommandHandler("cancel",cancel_quote)],allow_reentry=True))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:📋 سجل عروض الأسعار|📋 Quotation History)$"),quote_history_start)],
        states={QUOTE_HISTORY_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,quote_history_show)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:🔧 تقرير صيانة|🔧 Maintenance Report)$"),maintenance_start)],
        states={MAINT_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_customer)],
                MAINT_EQUIPMENT:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_equipment)],
                MAINT_PROBLEM:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_problem)],
                MAINT_SOLUTION:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_solution)],
                MAINT_PARTS:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_parts)],
                MAINT_STOCK:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_stock)],
                MAINT_TECHNICIAN:[MessageHandler(filters.TEXT & ~filters.COMMAND,maintenance_technician)],
                MAINT_SIGNATURE:[MessageHandler((filters.PHOTO | filters.TEXT) & ~filters.COMMAND,maintenance_signature)]},
        fallbacks=[CommandHandler("cancel",cancel_maintenance)],allow_reentry=True))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:📚 سجل الصيانة|📚 Maintenance History)$"),history_start)],
        states={HISTORY_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,history_show)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:📁 ملف العميل|📁 Customer Profile)$"),profile_start)],
        states={PROFILE_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,profile_send)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:🧾 إصدار فاتورة|🧾 Create Invoice)$"),invoice_start)],
        states={INVOICE_QUOTE:[MessageHandler(filters.TEXT & ~filters.COMMAND,invoice_create)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:💸 تسجيل مصروف|💸 Add Expense)$"),expense_start)],
        states={EXPENSE_DESC:[MessageHandler(filters.TEXT & ~filters.COMMAND,expense_desc)],
                EXPENSE_AMOUNT:[MessageHandler(filters.TEXT & ~filters.COMMAND,expense_amount)],
                EXPENSE_CATEGORY:[MessageHandler(filters.TEXT & ~filters.COMMAND,expense_category)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)]))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:🔎 البحث عن عميل|🔎 Search Customer)$"),search_customer_start)],
        states={SEARCH_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,search_customer_result)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)],allow_reentry=True))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:🧠 استشارة هندسية \(نص أو صورة\)|🧠 استشارة هندسية بالذكاء الاصطناعي)$"),consultation_start)],
        states={CONSULT_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_customer)],
                CONSULT_SERVICE:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_service)],
                CONSULT_SITE:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_site)],
                CONSULT_PROJECT:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_project)],
                CONSULT_PROBLEM:[MessageHandler(filters.PHOTO,consultation_problem_photo),
                                 MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_problem)],
                CONSULT_URGENCY:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_urgency)],
                CONSULT_BUDGET:[MessageHandler(filters.TEXT & ~filters.COMMAND,consultation_budget)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)],allow_reentry=True))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📑 سجل الاستشارات|📑 Consultation History)$"),consultations_history))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📌 المتأخرات والتحصيل)$"),arrears_command))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📈 هوامش الربح)$"),margins_command))
    app.add_handler(CommandHandler("margin",margins_command))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📅 الملخص الأسبوعي)$"),weekly_command))
    app.add_handler(CommandHandler("weekly",weekly_command))
    app.add_handler(CommandHandler("plan",plan_command))
    app.add_handler(CommandHandler("redeem",redeem_command))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:💳 الاشتراك والدفع)$"),subscription_command))
    app.add_handler(CommandHandler("subscribe",subscription_command))
    app.add_handler(CommandHandler("payinfo",payinfo_command))
    app.add_handler(CommandHandler("newcode",newcode_command))
    app.add_handler(CommandHandler("web",web_command))
    app.add_handler(CommandHandler("app",app_command))
    app.add_handler(CommandHandler("version",version_command))
    app.add_handler(CommandHandler("platform",platform_command))
    app.add_handler(CommandHandler("backup",backup_command))
    app.add_handler(CommandHandler("activate",activate_command))
    app.add_handler(CommandHandler("workspaces",workspaces_command))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:💰 تسجيل تحصيل)$"),payment_start)],
        states={PAY_INVOICE:[MessageHandler(filters.TEXT & ~filters.COMMAND,payment_invoice)],
                PAY_AMOUNT:[MessageHandler(filters.TEXT & ~filters.COMMAND,payment_amount)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)],allow_reentry=True))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:🧰 قطع الغيار)$"),parts_command))
    app.add_handler(CommandHandler("parts",parts_command))
    app.add_handler(CommandHandler("part",part_add_command))
    app.add_handler(CommandHandler("use",part_use_command))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.PHOTO,photo_start)],
        states={PHOTO_QTY:[MessageHandler(filters.TEXT & ~filters.COMMAND,photo_qty)],
                PHOTO_PRICE:[MessageHandler(filters.TEXT & ~filters.COMMAND,photo_price)],
                PHOTO_CUSTOMER:[MessageHandler(filters.TEXT & ~filters.COMMAND,photo_customer)]},
        fallbacks=[CommandHandler("cancel",cancel_simple)],allow_reentry=True))
    app.add_handler(CommandHandler("due",arrears_command))
    app.add_handler(CommandHandler("remind",remind_command))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📊 الأرباح والمبيعات|📊 Financial Dashboard)$"),profit_dashboard))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:📥 تصدير البيانات|📥 Export Data)$"),export_data))
    app.add_handler(CommandHandler("pay",pay_command))
    app.add_handler(CommandHandler("consultation",consultation_report_command))
    app.add_handler(CommandHandler("retry_consultation",retry_consultation_command))
    app.add_handler(CommandHandler("ai_status",ai_status_command))

    # 🔁 العقود والصيانة الدورية
    app.add_handler(MessageHandler(filters.Regex(r"^(?:🔁 العقود والصيانة الدورية)$"), contracts_command))
    app.add_handler(CommandHandler("contracts", contracts_command))
    app.add_handler(CommandHandler("contract", contract_detail_command))
    app.add_handler(CommandHandler("done", contract_done_command))
    app.add_handler(CommandHandler("stopcontract", contract_stop_command))
    app.add_handler(MessageHandler(filters.Regex(r"^(?:↩️ رجوع للقائمة الرئيسية)$"), back_to_main))
    app.add_handler(ConversationHandler(entry_points=[MessageHandler(filters.Regex(r"^(?:➕ عقد جديد)$"), contract_new_start)],
        states={CONTRACT_CUSTOMER: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_customer)],
                CONTRACT_SITE: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_site)],
                CONTRACT_EQUIP: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_equip)],
                CONTRACT_FREQ: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_freq)],
                CONTRACT_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_date)],
                CONTRACT_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, contract_value)]},
        fallbacks=[CommandHandler("cancel", contract_cancel)], allow_reentry=True))
    # /cancel بره أي محادثة: كان بيروح لـ«أمر غير معروف» مع إنه أمر معروف.
    # بيتسجل بعد كل المحادثات عشان الـfallback بتاع كل محادثة يفضل له الأولوية.
    app.add_handler(CommandHandler("cancel", cancel_simple))
    # المعالج العام لازم يفضل آخر Handler.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,handle_message))
    # أي أمر غلط أو مش معروف ياخد رد واضح بدل ما يفضل من غير أي إجابة.
    app.add_handler(MessageHandler(filters.COMMAND,unknown_command))
    return app


if __name__ == "__main__":
    if not TELEGRAM_AVAILABLE:
        raise SystemExit(
            "مكتبة python-telegram-bot مش متسطّبة، فالبوت مش هيشتغل.\n"
            "الواجهة بتشتغل لوحدها من غير تلجرام: شغّل api_server.py"
        )
    if not TOKEN or TOKEN == "PASTE_NEW_TOKEN_HERE":
        raise SystemExit("ضع التوكن الجديد في متغير TELEGRAM_BOT_TOKEN أو داخل TOKEN على جهازك فقط.")
    if not Path(DB_NAME).is_file():
        print(f"تنبيه: قاعدة البيانات {DB_NAME} غير موجودة، سيتم إنشاء قاعدة جديدة فارغة.")
    init_db()
    print("MaintPro is running...")
    if os.getenv("MAINTPRO_WEB", "1") != "0":
        _code = ensure_claim_code()
        if _code:
            print("كود ربط مساحة العمل الموجودة: %s" % _code)
            print("اكتبه في التطبيق ← عندي مساحة عمل قديمة، عشان بياناتك القديمة تفضل معاك.")
        start_web_server()
    build_app().run_polling()


# ================= الدفعة الثانية: كشف حساب / إشعار دائن / تقرير ضريبي =================
def create_statement_pdf(customer, statement, language="ar"):
    styles = getSampleStyleSheet()
    totals = {"net": statement["totals"]["total"], "vat": 0,
              "gross": statement["totals"]["remaining"], "rate": 0}
    doc_no = "ST-%s-%04d" % (datetime.now().strftime("%Y%m"), int(customer[0]))
    story = _doc_header(styles, doc_no, "كشف حساب", datetime.now().strftime("%Y-%m-%d"),
                        customer, totals, kind="statement")
    heads = (("Invoice no.", "Date", "Total", "Collected", "Credit notes", "Due")
             if language == "en" else
             ("رقم الفاتورة", "التاريخ", "الإجمالي", "محصّل", "إشعارات", "المتبقي"))
    rows = [[Paragraph(h, _header_style()) for h in heads]]
    for inv in statement["invoices"]:
        rows.append([str(inv["id"]), escape(str(inv["date"])),
                     _money(inv["total"]), _money(inv["paid"]),
                     _money(inv["credited"]), _money(inv["remaining"])])
    if len(rows) == 1:
        empty = ("No invoices for this customer yet." if language == "en"
                 else "مفيش فواتير على العميل ده لسه.")
        rows.append([Paragraph(empty, styles["BodyText"]), "", "", "", "", ""])
    table = Table(_tbl_dir(rows, language), colWidths=_cols([80, 90, 75, 70, 70, 90], language), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 6)]))
    t = statement["totals"]
    story += [table, Spacer(1, 14),
              Paragraph("إجمالي الفواتير: %s جنيه" % _money(t["total"]), styles["Normal"]),
              Paragraph("إجمالي المحصّل: %s جنيه" % _money(t["paid"]), styles["Normal"]),
              Paragraph("إشعارات دائنة: %s جنيه" % _money(t["credited"]), styles["Normal"]),
              Paragraph("المتبقي على العميل: %s جنيه" % _money(t["remaining"]), _total_style())]
    return make_pdf("كشف حساب - MAINTPRO", story, language=language)


def create_simplified_invoice_pdf(customer, data, language="ar", profile=None):
    styles = getSampleStyleSheet()
    totals = {"net": data["net"], "vat": data["vat"], "gross": data["gross"],
              "rate": data["rate"]}
    doc_no = "REC-%s-%04d" % (str(data["date"])[:4], int(data["invoice_id"]))
    story = _doc_header(styles, doc_no, "فاتورة ضريبية مبسطة",
                        str(data["date"])[:10], customer, totals, language=language, profile=profile)
    heads = (("Item", "Qty", "Price", "Total") if language == "en"
             else ("البند", "الكمية", "السعر", "الإجمالي"))
    rows = [[Paragraph(h, _header_style()) for h in heads]]
    for line in data["lines"]:
        rows.append([Paragraph(escape(str(line["description"] or "")), styles["BodyText"]),
                     _money(line["quantity"]), _money(line["unit_price"]),
                     _money(line["total"])])
    if len(rows) == 1:
        empty = ("No line items recorded on this invoice." if language == "en"
                 else "مفيش بنود مسجلة على الفاتورة.")
        rows.append([Paragraph(empty, styles["BodyText"]), "", "", ""])
    table = Table(_tbl_dir(rows, language), colWidths=_cols([240, 70, 80, 90], language), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 6)]))
    note = ("This is a simplified invoice for a cash customer. For the full tax invoice ask "
            "for the original invoice from the app." if language == "en" else
            "دي فاتورة مبسطة للعميل النقدي. للفاتورة الضريبية الكاملة اطلب "
            "الفاتورة الأصلية من البرنامج.")
    story += [table, Spacer(1, 14), _totals_block(styles, totals, language=language),
              Spacer(1, 14), Paragraph(note, styles["Normal"])]
    return make_pdf("Simplified tax invoice" if language == "en" else "فاتورة ضريبية مبسطة",
                    story, language=language, brand="MAINTPRO")


def create_vat_return_pdf(profile, data, language="ar"):
    styles = getSampleStyleSheet()
    en = (language == "en")
    if en:
        story = [Paragraph("VAT return", _total_style()),
                 Paragraph("Month: %s" % data["month"], styles["Normal"])]
        if profile.get("name"):
            story.append(Paragraph("Taxpayer: %s" % escape(profile["name"]), styles["Normal"]))
        if profile.get("tax_id"):
            story.append(Paragraph("Tax number: %s" % escape(str(profile["tax_id"])), styles["Normal"]))
    else:
        story = [Paragraph("إقرار ضريبة القيمة المضافة", _total_style()),
                 Paragraph("الشهر: %s" % data["month"], styles["Normal"])]
        if profile.get("name"):
            story.append(Paragraph("الممول: %s" % escape(profile["name"]), styles["Normal"]))
        if profile.get("tax_id"):
            story.append(Paragraph("الرقم الضريبي: %s" % escape(str(profile["tax_id"])), styles["Normal"]))
    story.append(Spacer(1, 12))
    if en:
        labels = ("Description", "Amount")
        rows = [[Paragraph(h, _header_style()) for h in labels],
                [Paragraph("Total sales (VAT inclusive)", styles["BodyText"]),
                 _money(data["sales_gross"])],
                [Paragraph("Sales VAT", styles["BodyText"]), _money(data["sales_vat"])],
                [Paragraph("Input VAT (expenses)", styles["BodyText"]),
                 _money(data["purchases_vat"])],
                [Paragraph("Net due", styles["BodyText"]), _money(data["net_due"])]]
        summary = "Invoices: %d · VAT rate: %.0f%%" % (data["invoices"], data["rate"])
        state_line = "Status: %s" % _vat_state_en(data["state"])
        note = ("This sheet is a summary for review with your accountant before filing on the "
                "portal of the tax authority. It is not a substitute for the official return.")
    else:
        labels = ("البيان", "القيمة")
        rows = [[Paragraph(h, _header_style()) for h in labels],
                [Paragraph("إجمالي المبيعات (شامل الضريبة)", styles["BodyText"]),
                 _money(data["sales_gross"])],
                [Paragraph("الضريبة على المبيعات", styles["BodyText"]), _money(data["sales_vat"])],
                [Paragraph("ضريبة المدخلات (مصروفات)", styles["BodyText"]),
                 _money(data["purchases_vat"])],
                [Paragraph("الصافي المستحق", styles["BodyText"]), _money(data["net_due"])]]
        summary = "عدد الفواتير: %d · نسبة الضريبة: %.0f%%" % (data["invoices"], data["rate"])
        state_line = "الحالة: %s" % data["state"]
        note = ("الورقة دي ملخص حسابي للمراجعة مع المحاسب قبل التقديم على بوابة "
                "مصلحة الضرائب. مش بديل عن الإقرار الرسمي.")
    table = Table(_tbl_dir(rows, language), colWidths=_cols([300, 140], language), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("PADDING", (0, 0), (-1, -1), 7)]))
    story += [table, Spacer(1, 12), Paragraph(summary, styles["Normal"]),
              Paragraph(state_line, _total_style()), Spacer(1, 10),
              Paragraph(note, styles["Normal"])]
    return make_pdf("VAT return - MAINTPRO" if en else "إقرار ض.ق.م - MAINTPRO", story, language=language)


def _vat_state_en(state):
    """Turn the Arabic return status into its English label, leaving unknown values as they are."""
    mapping = {"مسودة": "Draft", "مقدم": "Filed", "مقدّم": "Filed", "تم التقديم": "Filed",
               "مدفوع": "Paid", "مراجعة": "Under review",
               "مستحق": "Amount due", "رصيد ليك": "Balance in your favour",
               "رصيد لك": "Balance in your favour"}
    return mapping.get(str(state).strip(), str(state))


def create_credit_note_pdf(customer, note, language="ar"):
    styles = getSampleStyleSheet()
    rate = 0
    net_value = float(note.get("amount") or 0) - float(note.get("vat") or 0)
    if net_value > 0:
        rate = round(float(note.get("vat") or 0) * 100 / net_value, 2)
    totals = {"net": round(float(note["amount"]) - float(note.get("vat") or 0), 2),
              "vat": float(note.get("vat") or 0), "gross": float(note["amount"]), "rate": rate}
    doc_no = "CN-%s-%04d" % (str(note["at"])[:4], int(note["id"]))
    story = _doc_header(styles, doc_no, "إشعار دائن", str(note["at"])[:10], customer, totals)
    if language == "en":
        linked = "Linked to invoice: %s" % note["invoice_id"]
        reason = "Reason: %s" % escape(note.get("reason") or "Refund / discount")
        note_txt = "This credit note reduces the balance of the invoice it is linked to."
    else:
        linked = "مرتبط بفاتورة رقم: %s" % note["invoice_id"]
        reason = "السبب: %s" % escape(note.get("reason") or "مرتجع / خصم")
        note_txt = "الإشعار ده بيقلل المتبقي على الفاتورة المرتبطة بقيمته."
    story += [Paragraph(linked, styles["Normal"]), Spacer(1, 8),
              Paragraph(reason, styles["Normal"]), Spacer(1, 14),
              _totals_block(styles, totals, language=language), Spacer(1, 14),
              Paragraph(note_txt, styles["Normal"])]
    return make_pdf("إشعار دائن - MAINTPRO", story, language=language)


def create_vat_report_pdf(report, language="ar"):
    styles = getSampleStyleSheet()
    en = (language == "en")
    totals = {"net": report["totals"]["net"], "vat": report["totals"]["vat"],
              "gross": report["totals"]["gross"], "rate": report.get("rate") or 0}
    prof = _company_profile_safe()
    if en:
        story = [Paragraph("VAT report %s" % report["year"], _total_style()),
                 Paragraph("Company: %s" % escape(prof.get("name") or "MaintPro"), styles["Normal"]),
                 Paragraph("Tax number: %s" % escape(prof.get("tax_id") or "-"), styles["Normal"])]
        heads = ("Month", "Invoices", "Total sales", "Net of VAT", "VAT")
        empty = "No invoices this year."
        note = "Prices are VAT inclusive; the net is calculated at %g%%." % (report.get("rate") or 0)
        title = "VAT report - MAINTPRO"
    else:
        story = [Paragraph("تقرير ضريبة القيمة المضافة %s" % report["year"], _total_style()),
                 Paragraph("الشركة: %s" % escape(prof.get("name") or "MaintPro"), styles["Normal"]),
                 Paragraph("الرقم الضريبي: %s" % escape(prof.get("tax_id") or "-"), styles["Normal"])]
        heads = ("الشهر", "عدد الفواتير", "إجمالي المبيعات", "قبل الضريبة", "الضريبة")
        empty = "مفيش فواتير في السنة دي."
        note = "الأسعار شاملة الضريبة، والقيمة قبل الضريبة محسوبة على نسبة %g%%." % (report.get("rate") or 0)
        title = "تقرير ضريبي - MAINTPRO"
    story.append(Spacer(1, 14))
    rows = [[Paragraph(h, _header_style()) for h in heads]]
    for m in report["months"]:
        rows.append([escape(m["month"]), str(m["count"]), _money(m["gross"]),
                     _money(m["net"]), _money(m["vat"])])
    if len(rows) == 1:
        rows.append([Paragraph(empty, styles["BodyText"]), "", "", "", ""])
    table = Table(_tbl_dir(rows, language), colWidths=_cols([90, 80, 100, 100, 90], language), repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .5, colors.grey),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 6)]))
    story += [table, Spacer(1, 14), _totals_block(styles, totals, language=language),
              Spacer(1, 10), Paragraph(note, styles["Normal"])]
    return make_pdf(title, story, language=language)


# ===== helpers مشتركة لهيدر وملخص المستند =====
def _company_profile_safe():
    try:
        with db() as conn:
            return pro_features.get_profile(conn, tenant_id())
    except Exception:
        return {"name": "", "tax_id": "", "address": "", "phone": "", "vat_rate": 0,
                "inv_prefix": "INV", "inv_seq": 0, "quote_prefix": "QT", "quote_seq": 0}


def _doc_header(styles, doc_no, title_ar, date_value, customer, totals, kind="invoice",
                language="ar", qr=True, profile=None):
    prof = profile if profile is not None else _company_profile_safe()
    english = (language == "en")
    title_txt = _pdf_translate(title_ar) if english else title_ar
    lines = [escape(prof.get("name") or "MaintPro")]
    if prof.get("tax_id"):
        if english:
            lines.append("Tax registration no.: %s" % escape(prof["tax_id"]))
        else:
            lines.append("الرقم الضريبي: \u202a%s\u202c" % escape(prof["tax_id"]))
    if prof.get("address"):
        lines.append(escape(prof["address"]))
    if prof.get("phone"):
        if english:
            lines.append("Tel: %s" % escape(prof["phone"]))
        else:
            lines.append("ت: \u202a%s\u202c" % escape(prof["phone"]))
    qr_cell = ""
    if qr:
        qr_cell = pro_features.qr_drawing(
            pro_features.einvoice_qr(prof.get("name"), prof.get("tax_id"), date_value,
                                     totals.get("gross"), totals.get("vat")))
    rows = []
    for index, line in enumerate(lines):
        rows.append([Paragraph(line, styles["Heading3"] if index == 0 else styles["Normal"]),
                     qr_cell if index == 0 else ""])
    head = Table(rows, colWidths=[370, 110])
    style_cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                  ("ALIGN", (1, 0), (1, -1), "CENTER"),
                  ("BOX", (0, 0), (-1, -1), .6, colors.HexColor("#C9D6E4")),
                  ("PADDING", (0, 0), (-1, -1), 8)]
    if len(rows) > 1:
        style_cmds.append(("SPAN", (1, 0), (1, len(rows) - 1)))
    head.setStyle(TableStyle(style_cmds))
    def _cust_line(label, value):
        """سطر بيانات العميل: بيتشال خالص لو القيمة فاضية.

        «غير مسجل» على ورقة بتتسلّم لعميل أسوأ من إن السطر مايبقاش موجود أصلاً.
        """
        text = "" if value is None else str(value).strip()
        if not text or text.lower() in ("none", "null"):
            return None
        return Paragraph("%s: %s" % (label, escape(text)), styles["Normal"])

    if english:
        pairs = [("Customer", customer[1]), ("Contact", customer[2]),
                 ("Phone", customer[3]), ("Address", customer[4])]
        story = [head, Spacer(1, 10),
                 Paragraph("%s No.: %s" % (title_txt, escape(str(doc_no))), _total_style()),
                 Paragraph("Date: %s" % escape(str(date_value)), styles["Normal"])]
    else:
        pairs = [("العميل", customer[1]), ("المسؤول", customer[2]),
                 ("الهاتف", customer[3]), ("العنوان", customer[4])]
        story = [head, Spacer(1, 10),
                 Paragraph("%s رقم: %s" % (title_txt, escape(str(doc_no))), _total_style()),
                 Paragraph("التاريخ: %s" % escape(str(date_value)), styles["Normal"])]
    for label, value in pairs:
        line = _cust_line(label, value)
        if line is not None:
            story.append(line)
    story.append(Spacer(1, 12))
    return story


def _totals_block(styles, totals, currency="جنيه", language="ar"):
    if language == "en":
        rows = [["Subtotal", "%s %s" % (_money(totals["net"]), currency)]]
        if totals.get("rate"):
            rows.append(["VAT (%s%%)" % ("%g" % totals["rate"]),
                         "%s %s" % (_money(totals["vat"]), currency)])
        rows.append(["Total due", "%s %s" % (_money(totals["gross"]), currency)])
        table = Table([[Paragraph(a, styles["Normal"]), Paragraph(b, styles["Normal"])]
                       for a, b in rows], colWidths=[200, 295])
    else:
        rows = [["الإجمالي قبل الضريبة", "%s %s" % (_money(totals["net"]), currency)]]
        if totals.get("rate"):
            rows.append(["ضريبة القيمة المضافة (%s%%)" % ("%g" % totals["rate"]),
                         "%s %s" % (_money(totals["vat"]), currency)])
        rows.append(["الإجمالي المستحق", "%s %s" % (_money(totals["gross"]), currency)])
        table = Table(_rtl([[Paragraph(a, styles["Normal"]), Paragraph(b, styles["Normal"])]
                            for a, b in rows]), colWidths=[200, 295])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#C9D6E4")),
                               ("BACKGROUND", (0, len(rows) - 1), (-1, len(rows) - 1),
                                colors.HexColor("#E8EFF7")),
                               ("PADDING", (0, 0), (-1, -1), 6),
                               ("ALIGN", (0, 0), (0, -1), "RIGHT")]))
    return table
