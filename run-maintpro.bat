@echo off
chcp 65001 >nul
title MaintPro
cd /d "%~dp0"

echo ============================================
echo   MaintPro - تشغيل البرنامج
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [خطأ] مفيش Python في الجهاز.
  echo نزّله من https://www.python.org/downloads/ وعلّم على "Add Python to PATH" وقت التنصيب.
  echo.
  pause
  exit /b 1
)

python -c "import reportlab, PIL, arabic_reshaper, bidi" >nul 2>nul
if errorlevel 1 (
  echo بننزّل المكتبات المطلوبة أول مرة... ^(محتاج نت^)
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
  python -c "import reportlab, PIL, arabic_reshaper, bidi" >nul 2>nul
  if errorlevel 1 (
    echo.
    echo [تنبيه] مكتبة من دول مش ركبت: reportlab / pillow / arabic-reshaper / python-bidi
    echo البرنامج هيفتح والشاشات هتشتغل، بس زراير الـPDF هتدي خطأ لحد ما تتركب.
    echo.
  )
)

if "%MAINTPRO_APP_PORT%"=="" set MAINTPRO_APP_PORT=8080

start "MaintPro Server" cmd /k python api_server.py
timeout /t 4 >nul

if exist cloudflared.exe (
  start "MaintPro Public Link" cmd /k cloudflared.exe tunnel --url http://localhost:%MAINTPRO_APP_PORT%
  echo.
  echo البرنامج شغال على http://localhost:%MAINTPRO_APP_PORT%
  echo والرابط العام هيظهر في نافذة "MaintPro Public Link".
) else (
  echo.
  echo البرنامج شغال على http://localhost:%MAINTPRO_APP_PORT%
  echo.
  echo مفيش cloudflared.exe جنب الملفات، فالرابط العام مش هيفتح.
  echo لو عايز رابط يفتح من أي مكان، نزّله من:
  echo https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
  echo وسمّيه cloudflared.exe وحطه في الفولدر ده وشغّل الملف ده تاني.
)

echo.
echo اقفل النافذة دي في أي وقت. البرنامج بيفضل شغال في نافذة "MaintPro Server".
pause
