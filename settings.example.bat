@echo off
rem ======================================================================================
rem  Rent bot settings. setup.bat copies this file to settings.bat once; start.bat and
rem  setup.bat read settings.bat. New versions never overwrite settings.bat.
rem  To change something: remove "rem " in front of its line and write your value.
rem  Secrets (Avito, Telegram, RealtyCalendar) stay in operator_chat\.env and rc-bot\.env.
rem ======================================================================================

rem ---- Where the checkers live (default: the folders next to start.bat) ----
rem set PASSPORTS_DIR=C:\services\passport_analyzer
rem set RECEIPTS_DIR=C:\services\receipt_analyzer

rem ---- Receipts ----
rem OCR engine: auto (Tesseract if installed, else PaddleOCR), tesseract or paddle
rem set RECEIPT_OCR=auto
rem Tesseract in another place:
rem set TESSERACT_CMD=D:\Tools\Tesseract-OCR\tesseract.exe
rem Accuracy goal of the receipt test, percent:
rem set RECEIPT_TARGET=80

rem ---- Passports ----
rem accurate (best) or fast (quicker, a bit less exact)
rem set PASSPORT_OCR_MODE=accurate
rem Accuracy goal of the passport test, percent of fields:
rem set PASSPORT_TARGET=90

rem ---- Opening the app from another device or a tunnel (comma separated host names) ----
rem set INBOX_ALLOWED_HOSTS=my-tunnel.example.com
