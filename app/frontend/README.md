# README — سامانه انبارداری قطعات (inventory)

> 📋 **این سند قالب تحویل پروژه (Handoff) هست.** بخش‌هایی که با `TODO:` شروع می‌شن رو پر کن — هر جا جواب نمی‌دونی، همون سوال رو برای Agent جدید باز بذار تا با هم حلش کنید.

---

## ۱. پروژه چیه؟

**TODO: دو-سه خط توضیح** — مثال برای شروع:
سامانه انبارداری قطعات الکترونیکی، تک‌فایلی (HTML/CSS/JS همه در `index.html`)، کاملاً آفلاین. شامل: درخت دسته‌بندی/پالت‌ها، قطعات با مشخصات و ویژگی‌های دلخواه (attrs)، سفارش‌ها/تولید، رزرو و کسر موجودی، گزارش‌ها و خروجی Excel/CSV، تقویم جلالی، لاگ رویدادها.

## ۲. قراردادهای طراحی (چرا اینطوریه؟)

**این بخش خواندنش برای Agent حیاتی‌ست — برخلافش عمل نکن مگر اینکه با من هم‌فکری کنی.**

- **تک‌فایل بودن (`index.html`):** عمدی‌ست — برای انتقال/بکاپ راحت. JS داخل تگ `<script>` جاسازی شده. اگر نیازی به تفکیک نبود، دست نزن.
- **دوقلوی تحلیلی (`../inventory-demo-analysis/app.js`):** نسخه‌ی تحلیلیِ خودکارِ بلاک JS هست (برای ایندکس Codebase). **هر تغییر در `index.html` باید دوباره استخراج و ایندکس بشه.** فایل دستی ویرایش نکن.
- **ذخیره‌سازی: localStorage (کلید STORE_KEY):** عمدی‌ست برای حالت آفلاین/تک‌کاربره. اگر مسیر نهایی (SQLite لوکال) پیاده شد، این بخش تغییر می‌کنه — اول با من هم‌فکری کن.
- **زبان UI: فارسی، RTL، تم تیره.** اعداد با `faNum` فارسی می‌شن. تاریخ‌ها با تقویم جلالی (توابع `toJalaali`/`jalaliDatePickers`).
- **بدون build، بدون وابستگی خارجی (no framework):** همه‌چیز vanilla JS. کتابخانه‌ی jalaali-js به‌صورت inline ادغام شده (`jdiv`, `jalCal`, `g2d`, `d2j`, …).

**TODO: قراردادهای دیگری که تو می‌دونی و اینجا نیست رو اضافه کن.**

## ۳. معماری (از گراف Codebase Memory)

پروژه در گراف `inventory-demo-analysis` ایندکس شده (۳۴۴ گره / ۱۸۸۵ یال). برای Agent:

- **قبل از هر تغییر:** با `trace_path` / `detect_changes` چک کن چی می‌شکنه.
- **پراستفاده‌ترین توابع (hotspots):** `esc` (۶۱ فراخوان‌کننده)، `toast` (۵۸)، `save` (۵۴)، `renderView` (۵۲)، `faNum` (۴۱)، `renderAll` (۳۹)، `closeModal` (۲۶). تغییر امضای این‌ها = موج شکست.
- **خوشه‌های معماری (ماژول‌های واقعی):**
  1. سفارش/پروژه‌ها (~۸۰ عضو): `renderOrderPage`, `renderProjectDetail`, `isoToJalali`
  2. هسته UI (~۷۱): `toast`, `save`, `openModal`
  3. ناوبری (~۵۴): `navPush`, `navBack`, `renderTabBacks`
  4. پالت‌ها (~۳۱)، گزارش‌ها (~۱۶)، تقویم جلالی (~۱۵)، جزئیات قطعه (~۱۲)
- **کاندیداهای refactoring (پیچیدگی بالا):**
  | تابع | cyclomatic | cognitive |
  |---|---|---|
  | `renderOrderPage` | ۳۲ | ۵۷ ⚠️ سنگین‌ترین |
  | `renderPartDetail` | ۱۶ | ۱۶ |
  | `editBatchModal` | ۱۳ | ۱۴ |
  | `importData` | ۱۲ | ۳۰ |
  | `openModal` | ۹ | ۳۰ |
- **کدهای دوقلو (SIMILAR_TO):** `descendants`/`descendantsG`, `locationOptions`/`palletGroupOptions`, `renderNode`/`renderPalNode`, `bomTh`/`opartTh`/`resTh`/`sortableTh` — اگه آپدیت داری، دوتایی‌ها رو باهم چک کن.

## ۴. وضعیت فعلی و کارهای باز

**TODO: چه چیزهایی کار می‌کنه، چه چیزهایی ناتمام‌ست؟**
- [ ] TODO: مثال — نسخه‌ی نهایی با SQLite لوکال هنوز پیاده‌سازی نشده
- [ ] TODO: مثال — هشدار موجودی کم نداریم
- [ ] TODO: خودت بنویس

## ۵. اولویت‌های بعدی (roadmap)

**TODO: به ترتیب اهمیت، چی قراره اضافه بشه؟**
1. TODO: …
2. TODO: …

## ۶. باگ‌های شناخته‌شده

**TODO: اگه باگ یا رفتار عجیبی می‌دونی، اینجا بنویس.**
- TODO: …

## ۷. چطور اجرا/تست کنم؟

- اجرا: دابل‌کلیک روی `index.html` (یا باز کردن در مرورگر)
- **هشدار تست:** داده‌ها توی localStorage مرورگر نگه‌داری می‌شن — قبل از تغییرات، خروجی JSON بگیر (دکمه‌ی خروجی داخل اپ) تا بکاپ داشته باشی.

## ۸. گراف Codebase Memory — راهنمای Agent

```powershell
# روی این سیستم (گراف مشترک همه‌ی Agentها):
codebase-memory-mcp cli list_projects --include-details true
codebase-memory-mcp cli get_architecture --project C-Users-Amir-Hermes-VS-Code-inventory-demo-analysis
codebase-memory-mcp cli trace_path --project C-Users-Amir-Hermes-VS-Code-inventory-demo-analysis --function-name <X> --direction inbound
codebase-memory-mcp cli search_graph --project C-Users-Amir-Hermes-VS-Code-inventory-demo-analysis --query <کلمه>
```

- ابزارها به‌صورت MCP هم در دسترس‌ان (۱۵ ابزار: index_repository, search_graph, trace_path, detect_changes, query_graph, get_architecture, …).
- هر تغییر در `index.html` ⇒ استخراج مجدد `app.js` ⇒ ایندکس مجدد.
- **قانون ایمنی:** قبل از هر commit/تحویل، `detect_changes` رو اجرا کن.

## ۹. ADR — تاریخچه‌ی تصمیم‌های معماری

**TODO: تصمیم‌های مهم رو با فرمت زیر ثبت کن (برای هر تصمیم یه بلاک):**

```
### ADR-001: <عنوان تصمیم>
- تاریخ: …
- وضعیت: پذیرفته‌شده / جایگزین‌شده با …
- زمینه: چه مشکلی داشتیم؟
- تصمیم: چی رو انتخاب کردیم؟
- بدیل‌های رد‌شده: …
- پیامد: چه نتیجه‌ای روی معماری/فرآیند داشت؟
```

مثال‌های آماده برای پر کردن:
- ADR-00x: استفاده از localStorage به‌جای فایل JSON کنار اپ (چون …)
- ADR-00x: تک‌فایل HTML به‌جای پروژه‌ی چندفایلی (چون …)
- ADR-00x: تقویم جلالی inline به‌جای CDN (چون باید آفلاین باشه)

## ۱۰. تماس و زمینه‌ی محیطی

- صاحب پروژه: **TODO: اسم/راه ارتباطی**
- سیستم توسعه: Windows 11، ویرایش با VS Code
- پروژه‌های مرتبط: TODO (اگه هست)
