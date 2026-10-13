@echo off
chcp 65001 >nul
title ระบบรายงานจัดซื้อ - อย่าปิดหน้าต่างนี้
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo ไม่พบ .venv - ติดตั้งก่อนด้วยคำสั่ง
  echo     python -m venv .venv
  echo     .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)
if not exist ".env" (
  echo ไม่พบไฟล์ .env - คัดลอกจาก .env.example แล้วใส่ค่าจริงก่อน
  pause
  exit /b 1
)

echo ================================================
echo   ระบบรายงานจัดซื้อ กำลังเปิด...
echo.
echo   เครื่องนี้เปิดที่   http://localhost:8080
echo   เครื่องอื่นเปิดที่   http://192.168.2.75:8080
echo.
echo   ปิดระบบด้วยการกด Ctrl+C หรือปิดหน้าต่างนี้
echo ================================================
echo.

.venv\Scripts\python.exe -m app

echo.
echo ระบบหยุดทำงานแล้ว
pause
