<div align="center">

# Rems Dl

**دانلودر دسکتاپ چندنخی برای بوردهای تصویری انیمه‌ای — دانلود گروهی از ۱۷ منبع، تشخیص تکراری بین سایت‌ها و گالری محلی قابل جستجو**

پشتیبانی کامل از Rule34، Safebooru، Gelbooru، Gsbooru، Zerochan، Nekos.best، Nekos.life، Yande.re، Konachan، Danbooru، Sankaku، e-shuushuu، NekosAPI، Nekosia، AnimePictures، Pixiv و X (Twitter).

[![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-yellow.svg)](https://python.org)
[![Version](https://img.shields.io/badge/Version-6.0.0-ff9ff3.svg)](CHANGELOG.md)

[English](README.md) | [فارسی](README_fa.md) | [لینوکس و داکر](#linux-docker)

</div>

---

<div dir="rtl">

تغییرات هر نسخه در [CHANGELOG.md](CHANGELOG.md) ثبت می‌شود.

---

## اسکرین‌شات‌ها

| گالری | نمایشگر |
|---|---|
| ![گالری](docs/screenshots/gallery.png) | ![نمایشگر تصویر](docs/screenshots/viewer.png) |
| ![نوار ابزار و تگ‌های نمایشگر](docs/screenshots/viewer-tags.png) | ![انتخاب چندگانه و منوی راست‌کلیک](docs/screenshots/gallery-selection.png) |
| ![صف دانلود](docs/screenshots/downloader.png) | ![تنظیمات](docs/screenshots/settings.png) |
| ![تب اصلی](docs/screenshots/main.png) | ![شخصی‌سازی](docs/screenshots/customize.png) |
| ![تاریخچهٔ دانلود](docs/screenshots/history.png) | |

---

## شروع سریع

### ۱. کلون مخزن

```bash
git clone https://github.com/RemLover-Dev/Rem-Dl.git
cd Rem-Dl
```

### ۲. نصب وابستگی‌ها

تمامی پکیج‌های مورد نیاز را به راحتی از طریق فایل `requirements.txt` نصب کنید:

```bash
pip install -r requirements.txt
```

### ۳. تنظیمات (اختیاری)

فایل `.env.example` را به `.env` کپی و ویرایش کنید (`cp .env.example .env`) یا از تب **Settings** در رابط وب استفاده کنید:

```env
RULE34_API_KEY=your_api_key_here
RULE34_USER_ID=your_user_id_here
USE_PROXY=false
PROXY_URL=http://127.0.0.1:10808
VERIFY_TLS=true
API_TIMEOUT=10
RETRY_WAIT=5
ANTI_BAN_PAUSE=3.0
```

اعتبارسنجی گواهی TLS به‌طور پیش‌فرض **روشن** است، چون اعتبارنامه‌ها روی همین اتصال‌ها جابه‌جا می‌شوند. فقط اگر پراکسی محلی HTTPS را رهگیری می‌کند و گواهی CA آن را نمی‌توانید به سیستم اضافه کنید، با `VERIFY_TLS=false` یا از تنظیمات برنامه خاموشش کنید.

### ۴. اجرا

```bash
python Rems_Dl.py
```

پنجره مستقل دسکتاپ به صورت خودکار باز می‌شود (اگر `pywebview` نصب نباشد، رابط وب در مرورگر پیش‌فرض روی `http://127.0.0.1:<port>` باز می‌شود).

> **آپدیت از نسخه 5.0؟** پوشه قدیمی `Rem God` در اولین اجرا خودکار به `Rems Dl` تغییر نام می‌دهد. هیچ کار دستی لازم نیست.

---

## دریافت API Key و اعتبارنامه‌ها

وارد کردن این اطلاعات در تب **Settings** محدودیت‌های دانلود را حذف کرده و اجازه دسترسی به محتوای مسدود شده را می‌دهد.

**۱. سایت Rule34.xxx**
* در سایت [Rule34.xxx](https://rule34.xxx) لاگین کنید.
* به مسیر **My Account** -> **Settings** بروید.
* در بخش **API Key** روی **Generate** کلیک کرده و کلید را کپی کنید.
* روی نام کاربری خود در سایت کلیک کنید تا پروفایل باز شود. در آدرس مرورگر (URL) عددی مقابل `id=` نوشته شده است. این عدد همان **User ID** شماست.

**۲. سایت Gelbooru**
* در [Gelbooru.com](https://gelbooru.com) لاگین کنید.
* به مسیر **My Account** -> **Options** بروید.
* در بخش **Miscellaneous Options**، روی **Generate API Key** کلیک کنید.
* در آدرس پروفایلتان (مثلاً `uid=123456&`)، عدد مورد نظر همان **User ID** شماست.

**۳. سایت Sankaku**
* نیازی به API نیست. صرفاً **ایمیل/نام کاربری** و **رمز عبور** اکانت خود را در بخش تنظیمات برنامه وارد کنید.

**۴. سایت Zerochan**
* برای دور زدن محدودیت‌های کاربری عادی، کافیست **نام کاربری** و **رمز عبور** اکانت Zerochan خود را در تنظیمات وارد کنید تا هسته‌ی نرم‌افزار به صورت خودکار تصاویر را استخراج کند.

---

## امکانات

- **چندپلتفرمه** -- ماژول داخلی برای ۱۷ سورس (از جمله Danbooru، Sankaku، Pixiv و Gsbooru)
- **رابط کاربری مدرن** -- سایدبار با فیلتر سریع منابع، تم تاریک/روشن/سیستم، در پنجره مستقل دسکتاپ یا مرورگر پیش‌فرض؛ حالت سبک (lightweight) به‌طور پیش‌فرض فعال است
- **موتور کشف و بایگانی** -- استخراج زنده تگ‌ها و نام هنرمندان از مدیای دانلود شده، نمایش در تب بایگانی تصاویر
- **علاقه‌مندی‌ها و تاریخچه جستجو** -- تگ‌ها را به لیست علاقه‌مندی اضافه کن برای جستجوی یک‌کلیکی و تاریخچه جستجو را حفظ کن
- **پشتیبانی ویدیو و GIF** -- فیلتر اختصاصی برای دانلود فرمت‌های `.mp4`، `.webm` و GIF
- **فیلتر فقط GIF** -- حالت فقط GIF در کنار Images/Videos/All
- **لاگ بلادرنگ** -- خروجی کنسول زنده از طریق WebSocket (Socket.IO) با دکمه پاک‌سازی هر تب
- **شخصی‌سازی کامل UI** -- رنگ دلخواه متن، اکسنت، دکمه‌ها و پس‌زمینه تب‌ها؛ والپیپر جداگانه هر تب برای حالت تاریک/روشن
- **جستجوی پیشرفته** -- کوئری تگ AND/OR، حذف تگ (`-video`، `-image`)، سورت سفارشی، مرور دسته‌بندی
- **موتور ضدبن** -- وقفه‌های تاکتیکی، حلقه تلاش مجدد، مدیریت محدودیت API
- **پشتیبانی پروکسی** -- تنظیمات کامل پروکسی از رابط کاربری (v2rayN، Clash و غیره)
- **مدیریت کلید API** -- مدیریت اعتبارنامه‌ها مستقیماً از رابط وب
- **پیشنهاد خودکار تگ** -- autocomplete زنده برای همه پلتفرم‌ها با دیتابیس آفلاین
- **دانلود ضدتکرار** -- داپلیکیت بین سایت‌ها با هش ادراکی + هش سورس: تصویر تکراری فقط یک بار دانلود می‌شود، کپی بزرگ‌تر نگه داشته می‌شود و تگ‌های نسخه تکراری در رکورد نگه‌داشته‌شده ادغام می‌شوند
- **ذخیره تنظیمات** -- پروکسی، کلیدها و تنظیمات دانلود در فایل `.env` ذخیره می‌شوند
- **گالری و نمایشگر** -- جستجوی سبک بورد (`kafka, "braid", -ai_generated`)، فیلتر منبع و امتیاز، نمایشگر تمام‌صفحه با زوم و حالت تمرکز، تاری (blur) بر اساس امتیاز، انتخاب چندگانه و منوی راست‌کلیک کامل
- **لیست برنامه‌ریزی و واچرها** -- مرحله‌بندی جستجوها قبل از اجرا (ورود دسته‌جمعی، حذف تکراری) و پایش تگ/حساب در ۱۲ سایت به‌همراه Pixiv و X در یک فید اعلان یکپارچه
- **JPEG XL** -- تبدیل خودکار پس از دانلود و آزمایشگاه JXL برای تبدیل/بازیابی دستی با حالت‌های lossless و lossy
- **نمایشگر رنگ و HDR** -- تصاویر عمیق‌بیت/وایدگموت/HDR روی سرور با دقت float دیکود و به صورت پیکسل Display-P3 float16 به نمایشگر می‌رسند؛ دیکود ۸ بیتی مرورگر آن‌ها را نمی‌بُرد و هایلایت HDR بالای سفیدی SDR می‌ماند. حد باقی‌مانده فیزیکی است: هدروم HDR به کامپوزیتور سیستم‌عامل و مانیتور بستگی دارد
- **حذف دائمی تگ‌ها** -- تگ‌های ممنوعه همیشگی به تفکیک هر سایت، خودکار از همه جستجوها حذف می‌شوند

---

## ساختار پروژه

```
Rems Dl/
├── Rems_Dl.py            # هسته پایتون (Flask + Socket.IO + پنجره pywebview)
├── Rems_Dl.spec          # فایل بیلد PyInstaller (خروجی exe ویندوز)
├── install-desktop.sh    # نصب لانچر دسکتاپ لینوکس (فایل .desktop را می‌سازد)
├── docs/                   # مستندات (RELEASE_NOTES.md، UI_CONVENTIONS.md) و اسکرین‌شات‌ها
├── core/
│   ├── shared.py           # ابزارهای مشترک، مدیریت تگ، موتور BaseDownloader و لاگ
│   ├── database.py         # مدیریت متمرکز دیتابیس‌های JSON
│   ├── dedup_store.py      # ایندکس تشخیص تصاویر تکراری (هش ادراکی + هش سورس)
│   ├── jxl/                # کدک، متادیتا، ورکر و روت‌های JPEG XL
│   └── watchers/           # واچرهای تگ، Pixiv و X
├── workers/                # ماژول‌های دانلود اختصاصی هر API
├── tools/                  # ابزارهای کمکی (backfill_tags.py، check_environment.py و benchmarks/)
├── test/                   # تست‌های خودکار دسته‌بندی‌شده با pytest
├── icon/
│   ├── icon.ico            # آیکون ویندوز (exe و نصب‌کننده)
│   └── icon.png            # آیکون لینوکس (لانچر دسکتاپ، 512×512)
├── database/               # دیتابیس تگ‌ها و داده کاربر
│   ├── dan_tag_names.json      # دیتابیس آفلاین تگ‌های Danbooru (محلی ساخته می‌شود، git-ignored)
│   ├── safe_tag_names.json     # دیتابیس آفلاین تگ‌های Safebooru
│   ├── yande_tag_names.json    # دیتابیس آفلاین تگ‌های Yande.re
│   ├── kona_tag_names.json     # دیتابیس آفلاین تگ‌های Konachan (بیش از 82 هزار تگ)
│   ├── tag_history.json        # دیتابیس تاریخچه جستجو (git-ignored)
│   ├── fav_tags.json           # دیتابیس علاقه‌مندی‌ها (git-ignored)
│   ├── image_history.json      # بایگانی تگ تصاویر (git-ignored)
│   └── ui_config.json          # تنظیمات تم و والپیپر (git-ignored)
├── .env                    # کلیدهای API و تنظیمات پروکسی (git-ignored)
├── .gitignore
├── LICENSE
├── README.md               # مستندات انگلیسی
├── README_fa.md            # مستندات فارسی
├── CHANGELOG.md
└── web/
    ├── index.html          # HTML اصلی (تب‌ها، فرم‌ها، بایگانی، تنظیمات)
    ├── css/                # استایل‌ها (style.css، shell.css، jxl.css و themes.css)
    ├── js/                 # اسکریپت‌های فرانت‌اند (script.js، ux.js، jxl.js و ...)
    ├── icons/              # آیکون‌های SVG و فاوآیکون‌ها
    ├── vendor/             # فونت‌های آفلاین و فایل‌های جانبی
    └── wallpaper/          # تصاویر پس‌زمینه هر تب (حالت تاریک/روشن)
```

---

## منابع پشتیبانی‌شده

| پلتفرم | تگ‌ها | NSFW | توضیحات |
|---------|-------|------|---------|
| **Rule34** | جستجوی کامل با AND/OR، حذف، سورت، پشتیبانی فرمت ویدیو | بله | برای بهترین نتیجه به کلید API نیاز دارد |
| **Safebooru** | جستجوی استاندارد تگ، پشتیبانی فرمت ویدیو، استخراج هنرمند | خیر | ممکن است به پروکسی نیاز داشته باشد (Cloudflare) |
| **Gelbooru** | جستجوی کامل، فیلتر فرمت، پشتیبانی ویدیو/GIF، استخراج هنرمند | بله | سیستم امتیازدهی مثل Danbooru |
| **Danbooru** | جستجوی کامل تگ، فیلتر امتیاز، استخراج هنرمند، دیتابیس آفلاین، جداسازی ویدیو/عکس | بله | مرتب‌سازی در پوشه‌های Safe/Sensitive/Questionable/NSFW |
| **Zerochan** | جستجوی تگ با پیشنهادات زنده و لاگین | خیر | تلاش مجدد و محدودیت نرخ داخلی |
| **X (Twitter)** | عکس‌های اصلی از پروفایل | ترکیبی | با کوکی‌های واردشدهٔ خودتان؛ نوارهای عمودی یک پست را به هم می‌چسباند |
| **Nekos.best** | دسته‌بندی (PNG / GIF) | خیر | پشتیبانی چند فرمت |
| **Nekos.life** | دسته‌بندی با نشانگر نوع (GIF/Static/Mixed) | بله | نکو متحرک، بغل، ناز و غیره |
| **Yande.re** | جستجوی کامل تگ، فیلتر امتیاز، استخراج هنرمند، دیتابیس محلی | بله | API موبور، فقط تصاویر، مرتب‌سازی در پوشه‌های Safe/Questionable/NSFW |
| **Konachan** | جستجوی کامل تگ، فیلتر امتیاز، استخراج هنرمند، دیتابیس محلی، فیلتر ویدیو/GIF | بله | API موبور، مرتب‌سازی در پوشه‌های Safe/Questionable/NSFW |
| **Sankaku** | جستجوی کامل تگ، فیلتر امتیاز، استخراج هنرمند، دیتابیس آفلاین | بله | با لاگین در تنظیمات محدودیت‌ها بیشتر باز می‌شود |
| **Gsbooru** | جستجوی کامل، فیلتر امتیاز، کش تگ، تگ دسته‌بندی‌شده | بله | API سازگار با Gelbooru، پیشنهاد خودکار آفلاین سریع |
| **AnimePictures** | جستجوی تگ با جعل TLS (`curl_cffi`) | ترکیبی | عبور از بلاک 403 کلادفلر |
| **e-shuushuu** | جستجوی تگ با دیتابیس محلی | ترکیبی | پیشنهاد خودکار آفلاین سریع |
| **NekosAPI** | جستجوی تگ با فیلتر امتیاز و دیتابیس محلی | ترکیبی | مرتب‌سازی در پوشه‌های Safe/Sensitive/Questionable/NSFW |
| **Nekosia** | جستجوی تگ با فیلتر امتیاز و دیتابیس محلی | ترکیبی | مرتب‌سازی در زیرپوشه‌های امتیاز |
| **Pixiv** | جستجوی تگ، تبدیل ugoira به GIF | ترکیبی | نیاز به refresh token در تنظیمات |

---

<a id="linux-docker"></a>
## دانلودها

بیلدهای اتوماتیک GitHub Actions برای ویندوز و لینوکس با نام‌گذاری استاندارد و دقیق منتشر می‌شوند:

| پلتفرم | نوع بسته | نام فایل | توضیحات |
|--------|----------|----------|---------|
| **ویندوز (x64)** | **نصاب (Installer)** | `Rems-Dl-Windows-x64-Setup.exe` | **پیشنهادی:** نصاب کامل همراه با میانبر دسکتاپ، منوی استارت، آیکون اختصاصی و **بررسی و نصب خودکار پیش‌نیاز Microsoft Visual C++ Redistributable** جهت جلوگیری از ارورهای DLL. |
| **ویندوز (x64)** | **پرتابل** | `Rems-Dl-Windows-x64-Portable.zip` | نسخه مستقل بدون نیاز به نصب، فقط آنزیپ کنید و `Rems_Dl.exe` را اجرا کنید. |
| **لینوکس (x86_64)** | **بسته Tarball** | `Rems-Dl-Linux-x86_64.tar.gz` | نسخه مستقل لینوکس همراه با فایل‌های یکپارچه‌سازی دسکتاپ. |

---

## ویندوز

### گزینه ۱: استفاده از فایل نصاب (Setup.exe) - پیشنهادی
۱. فایل `Rems-Dl-Windows-x64-Setup.exe` را از بخش Releases دانلود کنید.
۲. برنامه نصب را اجرا کنید. نصاب به طور خودکار بررسی می‌کند که آیا کتابخانه‌های **Microsoft Visual C++ 2015-2022 Redistributable (x64)** روی ویندوز شما نصب است یا خیر. در صورت نیاز، آن را بدون دردسر نصب می‌کند تا ارورهای فقدان C++ runtime پیش نیاید.
۳. میانبرهای برنامه با آیکون اختصاصی در دسکتاپ و استارت منو ایجاد می‌شوند.
۴. در تسک‌بار ویندوز، آیکون اختصاصی برنامه نمایش داده می‌شود (نه آیکون پیش‌فرض پایتون).

### گزینه ۲: نسخه پرتابل (Zip)
۱. فایل `Rems-Dl-Windows-x64-Portable.zip` را دانلود کنید.
۲. آن را در هر پوشه‌ای استخراج کرده و `Rems_Dl.exe` را اجرا کنید.
۳. در صورت بروز هرگونه خطای C++ Runtime (مانند `VCRUNTIME140.dll missing`)، فایل نصاب همراه **`vc_redist.x64.exe`** را اجرا کنید.
۴. ران‌تایم Microsoft Edge WebView2 (که در ویندوز ۱۰ و ۱۱ به طور پیش‌فرض نصب است) برای رابط گرافیکی استفاده می‌شود. در صورت نبود، برنامه در مرورگر وب سیستم باز خواهد شد.

---

## لینوکس، هدلس و داکر

برنامه Rems Dl در لینوکس به ۳ روش قابل اجرا است: **پنجره نیتیو دسکتاپ** (WebKitGTK)، **حالت سرور/مرورگر وب**، یا از طریق **داکر**.

### ۱. پیش‌نیازهای پنجره دسکتاپ در توزیع‌های مختلف لینوکس
اگر می‌خواهید برنامه به صورت پنجره مستقل دسکتاپ باز شود، پکیج‌های WebKitGTK و ابزارهای کلیپ‌بورد/پیکر را نصب کنید:

- **اوبونتو / دبیان / مینت / پاپ او‌اس (Debian / Ubuntu / Mint):**
  ```bash
  sudo apt update
  sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 xclip zenity
  ```
  *(در نسخه‌های قدیمی‌تر مانند Ubuntu 20.04 از `gir1.2-webkit2-4.0` استفاده کنید. در محیط Wayland می‌توانید به جای xclip از `wl-clipboard` استفاده کنید).*

- **آرچ لینوکس / مانجارو (Arch Linux / Manjaro):**
  ```bash
  sudo pacman -S python-gobject webkit2gtk-4.1 gtk3 xclip zenity
  ```

- **فدورا / ردهت (Fedora / RHEL):**
  ```bash
  sudo dnf install -y python3-gobject webkit2gtk4.1 gtk3 xclip zenity
  ```

- **پیش‌نمایش ویدیوها (اختیاری):**
  نصب `ffmpeg` (`sudo apt install ffmpeg` یا معادل آن) امکان پیش‌نمایش شناور ویدیوها بدون صدا و استخراج تامبنیل را فراهم می‌کند.

### ۲. اجرای بسته آماده لینوکس (بدون نیاز به پایتون سیستم)
```bash
tar -xzf Rems-Dl-Linux-x86_64.tar.gz
cd Rems_Dl
./Rems_Dl
```

### ۳. افزودن لانچر دسکتاپ به منوی لینوکس
برای افزودن خودکار Rems Dl به منوی برنامه‌ها همراه با آیکون:
```bash
# اجرای اسکریپت نصاب همراه بسته
./install-desktop.sh
```
یا به صورت دستی:
```bash
# اسکریپت، فایل .desktop را با مسیرهای مطلق همین سیستم می‌سازد
./install-desktop.sh
update-desktop-database ~/.local/share/applications/
```

### ۴. حالت فال‌بک خودکار و حالت هدلس (Headless / سرور / SSH)
- **اگر WebKitGTK نصب نبود چه می‌شود؟** برنامه کرش نمی‌کند! Rems Dl به صورت خودکار پیام راهنمایی را نمایش داده و رابط کاربری را در مرورگر پیش‌فرض سیستم با آدرس `http://127.0.0.1:<port>` باز می‌کند.
- **اجرا روی سرور راه دور یا بدون مانیتور:**
  ```bash
  REMS_HEADLESS=1 PORT=5000 python Rems_Dl.py
  # یا
  PORT=5000 python Rems_Dl.py --headless
  ```
  با `PORT=5000` برنامه روی `127.0.0.1:5000` گوش می‌دهد (بدون PORT پورت آزاد تصادفی روی loopback انتخاب می‌شود). برای دسترسی از راه دور، تونل SSH بسازید:
  ```bash
  ssh -L 5000:127.0.0.1:5000 user@server
  ```
  سپس در مرورگر محلی `http://127.0.0.1:5000` را باز کنید. با بستن تب مرورگر سرور متوقف **نمی‌شود**.

  اتصال مستقیم شبکه فقط با تنظیم صریح `REMS_HOST=0.0.0.0`، توکن ۳۲ کاراکتری یا بیشتر در `REMS_ACCESS_TOKEN` و فهرست میزبان‌های مجاز در `REMS_ALLOWED_HOSTS` فعال می‌شود. اگر برنامه پشت یک ریورس پروکسی باشد، پروکسی باید هدر `Host` اصلی را منتقل کند (nginx: `proxy_set_header Host $host;`) — نمونهٔ کامل nginx در بخش داکر آمده است. توکن در لاگ چاپ نمی‌شود؛ اگر توکن را تنظیم نکرده باشید، توکن خودکار در `database/rems_access_token` با مجوز `0600` ذخیره می‌شود. برای ورود، آن را به‌صورت محلی با `cat database/rems_access_token` بخوانید.

### ۵. اجرا با داکر (Docker)
```bash
docker pull ghcr.io/remlover-dev/rem-dl:latest
docker run -d -p 127.0.0.1:5000:5000 \
  -e REMS_HOST=0.0.0.0 \
  -e REMS_ACCESS_TOKEN="$(openssl rand -hex 32)" \
  -e REMS_ALLOWED_HOSTS=localhost,127.0.0.1 \
  -v "$(pwd)/Rems Dl:/app/Rems Dl" \
  -v "$(pwd)/database:/app/database" \
  --name rems-dl-app ghcr.io/remlover-dev/rem-dl:latest
```
کانتینر داخل شبکهٔ خودش روی همهٔ رابط‌ها گوش می‌دهد، اما پورت میزبان فقط روی loopback منتشر می‌شود. برای دسترسی از راه دور از تونل SSH استفاده کنید: `ssh -L 5000:127.0.0.1:5000 user@server`؛ سپس `http://localhost:5000` را باز کنید. برای انتشار مستقیم روی LAN یا اینترنت، توکن قوی، فهرست دقیق میزبان‌های مجاز و فایروال الزامی است.

#### وب‌سایت عمومی پشت ریورس پروکسی

انتشار روی loopback را نگه دارید و nginx را جلو بگذارید؛ میزبان عمومی را در allowlist بنویسید و هدر `Host` اصلی را منتقل کنید:

```bash
docker run -d -p 127.0.0.1:5000:5000 \
  -e REMS_ACCESS_TOKEN="$(openssl rand -hex 32)" \
  -e REMS_ALLOWED_HOSTS=rems.example.com \
  -v "$(pwd)/Rems Dl:/app/Rems Dl" \
  -v "$(pwd)/database:/app/database" \
  --name rems-dl-app ghcr.io/remlover-dev/rem-dl:latest
```

```nginx
server {
  listen 443 ssl;
  server_name rems.example.com;
  # ssl_certificate     /etc/letsencrypt/live/rems.example.com/fullchain.pem;
  # ssl_certificate_key /etc/letsencrypt/live/rems.example.com/privkey.pem;

  location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;              # اپلیکیشن همین هاست را allowlist می‌کند
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;   # وب‌سوکت socket.io
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 60s;
  }
}
```

`https://rems.example.com` را باز کنید و یک بار مقدار `REMS_ACCESS_TOKEN` را در صفحهٔ ورود وارد کنید. کوکی نشست `HttpOnly` و `SameSite=Strict` است و روی HTTPS پرچم `Secure` می‌گیرد. پورت 5000 را مستقیم روی `0.0.0.0` منتشر نکنید و برای خارج کردن توکن از تاریخچهٔ شل، به‌جای دستور مستقیم از `--env-file` استفاده کنید.

#### سرو کردن زیر یک زیرمسیر URL

برای میزبانی در `https://example.com/remdl/` به‌جای دامنهٔ جداگانه، `REMS_BASE_PATH=/remdl` را تنظیم کنید و nginx پیشوند را حذف کند:

```nginx
location = /remdl { return 301 /remdl/; }
location /remdl/ {
  proxy_pass http://127.0.0.1:5000/;        # اسلش پایانی پیشوند /remdl/ را حذف می‌کند
  proxy_http_version 1.1;
  proxy_set_header Host $host;
  proxy_set_header X-Forwarded-Proto $scheme;
  proxy_set_header Upgrade $http_upgrade;   # وب‌سوکت socket.io
  proxy_set_header Connection "upgrade";
  proxy_read_timeout 60s;
}
```

برنامه سپس همهٔ URLهایی که به مرورگر می‌فرستد (لینک‌ها، fetch، socket.io، کوکی) را با `/remdl` پیشوند می‌دهد، در حالی که مسیرهای Flask بدون تغییر می‌مانند. برای استقرار در ریشه، `REMS_BASE_PATH` را تنظیم نکنید.

---

<a id="build-source"></a>
## ساخت از سورس

### فایل `.exe` ویندوز (تک‌دستوری)
```bash
pip install -r requirements.txt
pip install pyinstaller
pyinstaller Rems_Dl.spec
mkdir dist\Rems_Dl\database 2>nul & xcopy database\*_tag_names.json dist\Rems_Dl\database\ 2>nul
```
خروجی آماده در `dist/Rems_Dl/Rems_Dl.exe` قرار می‌گیرد و آیکون `icon/icon.ico` داخل فایل اجرایی حک شده است. پوشه `dist/Rems_Dl` را زیپ و منتشر کنید -- روی سیستم مقصد نیازی به پایتون نیست.

> فایل spec پوشه‌های `web/` (رابط + فاوآیکون) و `icon/` را داخل بیلد می‌برد. دیتابیس‌های تگ `database/*_tag_names.json` به‌صورت محلی ساخته می‌شوند (git-ignored و در کلون تازه وجود ندارند)؛ دستور اختیاری `xcopy` هرکدام را که ساخته باشید کنار exe کپی می‌کند تا پیشنهاد خودکار آفلاین فوراً کار کند — بدون آن‌ها برنامه در زمان اجرا دوباره می‌سازدشان. پوشه دانلود `Rems Dl/` و فایل `.env` در اولین اجرا کنار exe ساخته می‌شوند.

### باینری لینوکس (با WSL)
PyInstaller کراس‌پلتفرم نیست -- باینری لینوکس حتماً باید **روی لینوکس** ساخته شود. از داخل ویندوز با WSL:
```bash
wsl -d Ubuntu
cd /mnt/e/Rems\ Dl            # مسیر mount همین پوشه پروژه (در صورت نیاز اصلاح کن)
pip install -r requirements.txt
pip install pyinstaller
sudo apt install python3-gi gir1.2-webkit2-4.1   # برای پنجره دسکتاپ pywebview (اختیاری)
pyinstaller Rems_Dl.spec --noconfirm
mkdir -p dist/Rems_Dl/database && cp database/*_tag_names.json dist/Rems_Dl/database/ 2>/dev/null || true  # اختیاری، محلی ساخته می‌شود
```
خروجی لینوکس در `dist/Rems_Dl/Rems_Dl` ساخته می‌شود (بدون پسوند `.exe`). نکته‌ها:
- وقتی هدف لینوکس است، بیلد را **داخل WSL** بگیر، نه روی ویندوز.
- روی سرور بدون مانیتور، `pywebview` را نصب نکن -- برنامه خودکار به حالت مرورگر می‌رود (`http://127.0.0.1:<port>`، یا پشت داکر).
- برای سرور/کانتینر معمولاً ایمیج داکر (بخش بالا) از باینری ساده‌تر است.

---

## سلب مسئولیت

این نرم‌افزار صرفاً برای **اهداف آموزشی و بایگانی** ارائه شده است. برخی از APIهای پشتیبانی شده شامل محتوای NSFW هستند -- کاربران باید در حوزه قضایی خود بزرگسال باشند. لطفاً به محدودیت نرخ APIها احترام بگذارید و درخواست‌های پرتکرار ارسال نکنید.

---

## مجوز

[GPL-3.0 License](LICENSE) (GPL-3.0-only) برای کد خودمان؛ `workers/pixiv.py` تحت GPL-2.0-or-later (اقتباس از gallery-dl) و وابستگی `rule34Py` تحت GPL-3.0-only است. فهرست کامل اطلاعیه‌های شخص ثالث در [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) و سابقهٔ انتساب در [NOTICE.md](NOTICE.md) آمده است.

</div>
