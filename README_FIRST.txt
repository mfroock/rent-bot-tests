RENT BOT - VERSION 7.2 «ПАСПОРТА» (29.11.2026)

QUICK START (Windows) - no manual installs
  1. Unpack this zip into a NEW folder (not over the old one).
  2. Double-click setup.bat, or to bring your chats and settings from the old version:
         setup.bat --from C:\path\to\old\bot
     It copies your .env / config.json / data / test files, makes settings.bat, installs Tesseract (Russian),
     the debt service, the receipt checker and the passport checker (with its models), then runs the tests.
     Safe to run again: finished parts are skipped. "setup.bat --only passports" = one part.
  3. Your options (folders, OCR mode, targets): settings.bat - Notepad, remove "rem " in front of a line.
     New versions never overwrite settings.bat. Secrets stay in operator_chat\.env and rc-bot\.env.
  4. Every day: double-click start.bat (it reads settings.bat).
  Needs: Python 3.10+ (python.org, tick "Add to PATH"). setup.bat offers to install Tesseract and git with winget.

SELF-TEST ON YOUR PC: selftest.bat (start the app with start.bat first)
  1. services: inbox, editor, RealtyCalendar, receipt and passport checkers (models loaded?), Avito
  2. every part's own tests, each with its venv (a few minutes)            selftest.bat --no-unit = skip
  3. a NEW test chat «Selftest HH:MM:SS» plays a guest from the first message: passport photo -> automatic check
     -> «я на месте» -> instruction -> payment -> receipt photo -> automatic check -> «можно заселяться».
     Test chats never send anything to Avito/Telegram/WhatsApp. Photos: the first image in
     passport_analyzer\test_passports and receipt_analyzer\test_receipts (or --passport X --receipt Y).
     A check that waits for the owner is approved by the test and shown as a WARNING (e.g. a test chat has no
     RealtyCalendar debt, so a receipt cannot be compared: that warning is normal).
  Report on screen and in selftest_reports\. Other options: --rc-login (log in to RealtyCalendar now),
  --password (owner password, or INBOX_OWNER_PASSWORD in settings.bat), --url (inbox address).

QWEN CHATS WITH ITSELF: qwen_chat.bat (Ollama needed, the app need not run)
  Qwen plays the guests from qwen_guests.txt (edit it in Notepad: one line = one guest), the bot answers.
  All chats go into ONE file in qwen_chats\, saved after every chat; Ctrl+C keeps what is done. Nothing is sent to anyone.
  Options: --chats 30 (the list is repeated)   --guest Анна   --messages 20   --mode check

VERSION 11 «ИНСТРУКЦИЯ ТОЛЬКО КОГДА ГОСТЬ НА МЕСТЕ» (29.11.2026), scheme tools/build_scheme_v11.py
  2+ nights: passport confirmed -> «напишите «я на месте»» -> on site -> instruction with codes -> payment 7 min ->
  receipt check -> «можно заселяться». Paid early: receipt checked, codes still only after «я на месте».
  Said «я на месте» during the passport check: the instruction comes right after the passport. 1 night: unchanged.

VERSION 10.1 «НАСТРОЙКИ AVITO И REALTYCALENDAR В ОКНЕ» (29.11.2026)
  Settings (⚙) -> Avito keys: Client ID, Client secret, User ID and NEW "Read chats every (seconds)" -> Save keys ->
    Reload Avito (says at once whether Avito accepted the keys). No .env editing needed.
  Settings -> RealtyCalendar login: Login, Password, Service token -> Save login -> Reload RealtyCalendar ->
    NEW "Test login": logs in to realtycalendar.ru now and says «Вход выполнен» or why not (at most once in 30 s).
  With an owner password set, all of this asks for it. Secrets are never shown back (only "saved: N characters").
  Fixed: a comment on the same line in .env (as in .env.example: RC_LOGIN=me@mail.ru   # login) was read as part of
    the value — the login/user id did not work. Now everything after " #" is a comment; a password with " #" in it
    must be typed in the page (it refuses it) or written in quotes in .env.

VERSION 10 «ПАСПОРТ → ИНСТРУКЦИЯ → ЧЕК → МОЖНО ЗАСЕЛЯТЬСЯ» (29.11.2026)
  Scheme v10 (rent_workflow_studio/tools/build_scheme_v10.py, from zaselenie_v9.json), 2+ nights and unknown nights:
    passport confirmed (automatic check or you in Review) -> FULL instruction with codes at once
    -> «оплатите остаток и пришлите чек» (7 minutes, then [ADMIN] as before)
    -> receipt photo -> «Оплата на проверке»: the RECEIPT CHECKER (receipt_analyzer, port 8000) reads it;
       paid + amount >= the guest's RealtyCalendar debt + not an old receipt = approved by itself
    -> «Оплата получена» -> «Всё готово — можно заселяться» -> «Остались ли у вас вопросы?»
    Receipt not good -> «пришлите чек ещё раз» -> 2nd check -> not good again (or 30 min) -> administrator.
    No debt in RealtyCalendar -> instruction -> «остатка нет, администратор подтвердит» -> you confirm -> ready.
    Debt unknown -> the receipt waits for you (the amount cannot be compared). 1 night keeps its order.
  The check steps are IN THE GRAPH: in the editor they have a 🔎 паспорт / 🔎 чек badge and say in their description
  which arrow is "passed" and which "failed". Settings -> Owner review: switches for the passport check, the receipt
  check and "approve by itself".

PASSPORT CHECK IN THE CHAT (29.11.2026)
  When a guest is in a passport phase and sends a photo, the inbox sends it to the passport checker (port 8002).
  - Clean pass (main page, all key fields read, no screen-photo / printed-copy / fake signs): approved by itself,
    the guest gets the next step at once. The chat gets a note "Passport check passed" (no numbers in it).
  - Anything else (another page, unreadable, fields missing, doubtful): waits for you in the Review window, which now
    shows the result and the fields read (name, born, series, number, ...) and a "Check again" button.
  - Checker not started: a note says so, you decide as before. The bot no longer answers the passport photo with
    "Извините, я вас не понял" while the check runs.
  Settings -> Owner review: "Read passport photos with the passport checker" and "Approve by itself" (both on).
  The checker needs ~1.5 GB of memory with its models (start.bat starts it).

VERSION 7.2: the passport checker inside the app (button "Passports" on the left)
  - Reads the main spread of a Russian passport: name, birth date and place, series/number, issue date, code, issued by.
  - Says when it is NOT the main spread (registration page, foreign passport, other document), when fields are missing
    (and which), and warns about glare, blur, a photo of a screen, a printed copy, and fields that fail the
    passport's own checks.
  - Accuracy test like Receipts: put photos in passport_analyzer\test_passports, write the true values in
    passport_analyzer\ground_truth.json (start from ground_truth.example.json), click "Run the test". The number is the
    share of fields read right (target 90 %). History keeps numbers only, never passport values.
  - Values on the page are hidden (А•••••) until you tick "Show values". With an owner password set, the test results
    and recognising ask for it. Passport photos are never served back and never put in a zip.
  - Console check: cd passport_analyzer && venv\Scripts\python service.py --check
  Setup, once (it needs git and ~1 GB of RAM while running):
               cd passport_analyzer
               python -m venv venv
               venv\Scripts\pip install -r requirements.txt
       Or use your existing one: start.py --passports-dir C:\services\passport_analyzer
       (copy api.py, service.py, app.py and tests\ from this passport_analyzer into it first).
  start.bat starts it too ([passports] lines, port 8002). --no-passports = without it. The models load in the
  background: the page says "loading" for a few seconds after start.

VERSION 7.1 «ЧЕКИ» (29.11.2026)

VERSION 7.1: the receipt checker inside the app (button "Receipts" on the left)
  - Recognises a transfer screenshot or a PDF receipt: amount, bank, recipient, phone, date.
  - Accuracy test: "Run the test" sends every file of receipt_analyzer\test_receipts through the checker and compares
    it with receipt_analyzer\ground_truth.json (green = at or above the target, 80 %). Each run is kept in History
    (receipt_analyzer\eval_history.json), so you can see accuracy go up or down as the test set and the code change.
  - Swagger of the checker is on the same page (Try it out works), and alone at http://127.0.0.1:8000/docs .
  - A screenshot is not proof of payment: still check that the money arrived.
  Setup, once:
    1. Tesseract OCR with Russian: https://github.com/UB-Mannheim/tesseract/wiki , tick "Russian" in the installer.
       Check:  "C:\Program Files\Tesseract-OCR\tesseract.exe" --list-langs   -> the list has rus
    2. The checker's venv (in the receipt_analyzer folder):
               python -m venv venv
               venv\Scripts\pip install -r requirements.txt
       Or keep your old folder and its venv: start.py --receipts-dir C:\services\receipt_analyzer
       (copy service.py, api.py and tests\ from this receipt_analyzer into it first).
  start.bat then starts it too; its lines start with [receipts]. --no-receipts = without it.
  Without the venv the checker is not started; start.py says why and the rest works.
  Developers: receipt_analyzer\TODOS.md (TDD dashboard: python tdd_dashboard.py -> http://127.0.0.1:8001).


RENT BOT - VERSION 7 «500 ГОСТЕЙ И ЛОВУШКИ» (28.11.2026)

VERSION 7 (scheme zaselenie.json = version 7, the previous one is schemes\zaselenie_v6.json)
  - Tested with 500 complete guest chats; 200 of the guests use traps (messages that look like a step but are not).
    New test: rent_workflow_studio\test500.bat. Results: rent_workflow_studio\chat_test_reports\test500_20261128\SUMMARY.txt
    Guests with no mistake: 66.8 % -> 99.2 %. Traps the bot fell for: 95 of 358 -> 0.
  - The bot no longer CANCELS a booking on "не передумали, всё в силе", "хотели отменить, но решили остаться",
    "рейс / встречу отменили"; "отказываюсь присылать паспорт" is a passport refusal, not a cancellation.
  - No more false payment ("оплатил бы, но...", "деньги вернулись", "перевод завис"), false arrival time
    ("на 2 ночи", "2 кровати", "10 минут"), false "on site" ("буду через 20 минут"), false receipt ("а чек обязательно?").
  - Engine fix: a typo like "отказзаться" is understood again.
  - Old tests did not get worse: hidden set steps 86.9 % -> 91.3 %, off-script 98.6 % -> 98.8 %; 245 of 245 autotests pass.

VERSION 6.1 «ГОСТИ НЕ ПО СЦЕНАРИЮ» + ДОКУМЕНТЫ И КОПИИ (28.11.2026)

VERSION 6.1 (inbox): My rules, guest photos deleted after 3 days, daily backups, louder sound
  - Settings -> My rules (all apartments): deposit, early check-in, pets, ... Qwen answers guests by them; what is
    not written there it does not promise, it calls you.
  - Settings -> Guest photos: passport and receipt photos are deleted after 3 days (0 = never). Before that: the
    "Docs" button on the left lists every guest with photos, when each is deleted, and "Download .zip".
    A photo whose review is still open is kept until you decide.
  - Settings -> Backups: every day a copy of the chats and settings goes to operator_chat\backup
    (inbox-backup-<date>.zip, newest 14 kept; guest photos and passwords are NOT in it). Docs -> "Make a backup now".
    To restore: close the app, unpack the zip's data folder over operator_chat\data.
  - With an owner password set, My rules, photos and backups settings and the Docs window ask for it.
  - The sound when the bot did not understand a guest is louder (two tones). Click the page once after opening it:
    browsers play sound only after that.

VERSION 6 (scheme zaselenie.json = version 6, the previous one is schemes\zaselenie_v5.json)
  - No discounts: in any phase the bot politely says the price is final. Pets, more guests, parties -> the owner.
  - Messages about other things (small talk, questions, "as I wrote above") are no longer taken as a step.
  - The bot understands more ways guests say the steps. New test: rent_workflow_studio\offscript_test.bat
    (--holdout = the hidden set). Results: rent_workflow_studio\chat_test_reports\offscript_20261128\SUMMARY.txt
    Hidden set: steps 86.9 %, off-script 98.6 % (goal 85 %).
  - Faster: the scheme is not re-checked on every step.

VERSION 5.2 «ПРОВЕРКА ВЛАДЕЛЬЦЕМ» (28.11.2026)

Folders
  rent_workflow_studio   the bot's logic and the graph editor (run.bat)  - the scheme is schemes/zaselenie.json (VERSION 5 «Авито»)
  operator_chat          the guest inbox (run.bat)                        - Debt button, phase bar, steps, timers
  rc-bot                 RealtyCalendar debt checker (rc_debt.py)
  receipt_analyzer       receipt checker (service.py; api.py = the parser)  - the Receipts view, port 8000
  passport_analyzer      passport checker (service.py; api.py = RussianDocsOCR)  - the Passports view, port 8002

Settings files (in the zip with EMPTY secrets - fill them in with Notepad):
  operator_chat\.env          Avito keys, Qwen/Ollama model, owner password for mcp.bat
  operator_chat\config.json   app settings (the app's Settings window changes them too)
  rc-bot\.env                 RC_LOGIN=...  and  RC_PASSWORD=...   (RealtyCalendar)
  Each has an example next to it with filled-in sample values: .env.example, config.example.json.
  Empty values = that part is off (no Avito keys = Avito off), the rest works.
  CAREFUL: if you unpack over your old folder, these files REPLACE yours. Unpack into a new folder, then
  copy your old .env / config.json (and operator_chat\data = your chats and apartments) into it.

Put operator_chat and rent_workflow_studio next to each other in one folder (the inbox finds the editor's schemes
at ..\rent_workflow_studio\schemes).

Start (Windows, Python 3.10+)
  Once, for the debt service (in the rc-bot folder):
               python -m venv venv
               venv\Scripts\pip install playwright
               venv\Scripts\playwright install chromium
  Then every day: double-click start.bat (in this folder), or run  python start.py
    It starts the editor, the debt service and the inbox together and opens http://127.0.0.1:18090/ .
    On the left: Chats (the inbox), Editor (the graph editor), Owner, API, Review. The debt is in each chat (Debt button).
    Lines from the debt service start with [debt]. Ctrl+C or closing the window stops everything.
    Options: python start.py --no-debt (without the debt service), --no-browser, --port 18090.
    Without rc-bot\venv the debt service is not started; the program says why and the rest works.
  The AI: start.bat starts Ollama by itself and loads your model (OLLAMA_MODEL in operator_chat\.env); its lines start
    with [ai]. Needed once: install Ollama and download the model (ollama pull <model>). Without it the bot answers
    alone. Off: start.bat --no-ai

  The old way still works (three windows):
  1. rc-bot:   venv\Scripts\python rc_debt.py --serve
  2. editor:   rent_workflow_studio\run.bat   -> http://127.0.0.1:8080/
  3. inbox:    operator_chat\run.bat          -> http://127.0.0.1:18090/

VERSION 5.2 «ПРОВЕРКА ВЛАДЕЛЬЦЕМ» (owner review)
  The automatic passport and receipt (чек) checkers are removed. Instead, when a guest is in a passport or receipt
  phase, the Review window opens (on any tab; the Review button on the left shows how many are waiting):
  the guest's photo, the chat, the debt for a receipt, and two buttons:
    ✓ Approve  -> the phase's "passed" step      ✕ Decline -> the phase's "failed" step (the guest is asked again)
  Settings -> Owner review: turn it off, or change which phases are reviewed.
  Old config.json files: the "receipts" section is simply ignored now.

Old versions
  Each folder has its history (hidden .git folder). With Git for Windows installed:
    git log --oneline                     list of versions
    git checkout original -- <file>       the file as it was before today
    git checkout master -- <file>         back to the newest
  Your original scheme is also in rent_workflow_studio\schemes\zaselenie_original_backup.json,
  and the earlier fixed one in zaselenie_fixed.json.

Details: README.md in each folder (sections "RealtyCalendar debt", "Phase and steps", "Your graph, version 2").

Testing the bot and learning from real chats (27.11.2026)
  rent_workflow_studio\chat_test.bat   real-sounding guests chat with the bot; notes on every failure, with graphs and
                                       the chats, go to rent_workflow_studio\chat_test_reports\. Guest messages are in
                                       rent_workflow_studio\guest_phrases.json (add your own).
  operator_chat\learn.bat              what the bot did not understand in REAL chats (the inbox now writes down every
                                       guest message with its phase). Report: operator_chat\data\learn_<date>.txt.
                                       It also adds those messages to guest_phrases.json, so the chat tester tests them.
                                       learn.bat --add-rules  also turns short messages into rules (it asks first, checks
                                       each rule does not break what worked, and keeps a copy of the scheme).
  New guest wording was added to schemes\zaselenie.json (tools\add_wording_v3.py); the scheme before it is
  schemes\zaselenie_before_v3.json.
  Editor: the "Chat test" button runs the same test inside the editor. Phases where the bot fails glow red with
  the number of failures; click a failure on the right to see the phase, the fix, the path and the chat.
  "With typos" puts a typo into half of the guest messages. "Save notes (.txt)" saves the full report.
  Rules now also understand other word forms and small typos (паспорта, оплатили, оплотил, синул днеьги). Endings
  that change the meaning are kept strict: "оплатит" and "оплатить" are not "оплатил". To turn it off: Process
  settings in the editor, "Rules also understand other word forms and small typos".
  chat_test.bat --typos   the same with typos from the command line.

Owner list and test chats with your own settings
  Owner → "All apartments": a list of all your apartments with what is filled in before/after the passport, what is
  missing for check-in (address, check-in instructions, Wi-Fi, codes), the Avito ids and how many chats each has.
  Filters All / Active / Inactive / Not ready, search, and "Download list (.csv)" (without Wi-Fi, codes or private notes).
  Chats → menu → Test message → "Apartment, booking and time": choose the apartment, check-in date, nights, guests,
  the hour "now", the debt and every other live data field of your scheme. Empty = the real value. The test chat keeps
  its settings (open the window again to change them); tick "Start this test chat from the first step" to begin again.
  Real guests' chats are never affected.

VERSION 4 (28.11.2026) - what was new (version 5 below builds on it)
  schemes\zaselenie.json is now VERSION 4A, the fixed scheme. The bot and the inbox use it with no settings change.
    4A: the 7-minute payment after the passport check is a surcharge (доплата); the instruction comes after it.
    4B: schemes\zaselenie_v4b.json - no second payment, the instruction right after the passport check.
        To use 4B: in operator_chat\config.json set  "scheme": "zaselenie_v4b"
    The scheme before today is schemes\zaselenie_v3.json. tools\build_scheme_v4.py builds 4A and 4B from it and
    lists every change.
  Fixed in the scheme: no useless weekday split; questions can be asked at once; the arrival time is not asked twice;
    timeouts for 1 night and for every "please resend"; "under 18" goes to the admin instead of cancelling; cancel
    after payment and hard questions before payment go to the admin; the debt question works in more phases.
  Fixed in the bot (workflow_builder\chat.py): "exclude" rules, so "я ещё не оплатил", "ещё в пробке",
    "паспорт скину позже", "а отменить можно?" are no longer taken as paid / on site / passport sent / cancel.
  Tests: rent_workflow_studio\chat_test_reports\ai_test_20261128\SUMMARY_AFTER_FIX.txt (start there).
    rent_workflow_studio\ai_guest_prompt.txt   the prompt for an AI playing the guest
    rent_workflow_studio\tools\trap_check.py    trap test:
       python tools\trap_check.py chat_test_reports\ai_test_20261128\new_trap_messages.json traps.txt schemes\zaselenie.json
  If chats in the inbox are in the middle of a conversation, they continue: only the weekday phases were removed
  in 4A, and the bot passes through them by itself.

VERSION 5 «АВИТО: БЕЗОПАСНАЯ СДЕЛКА» (28.11.2026) - the scheme follows how a stay on Avito really goes
  schemes\zaselenie.json        VERSION 5 (the bot uses it, no settings change)
  schemes\zaselenie_v4a.json    version 4A (before today's Avito changes), zaselenie_v4b.json, zaselenie_v3.json
  tools\build_scheme_v5.py      builds version 5 from 4A and lists every change:
                                 python tools\build_scheme_v5.py schemes\zaselenie_v4a.json schemes\zaselenie.json

  Avito step                                   what the bot does now
  1 Booking request / instant booking          questions and "cancel the request" work already before "бронь готова"
  2 Prepayment (~10 %) THROUGH AVITO           "оплатил" counts only when Avito shows the prepayment; not yet -> the bot
                                               says it does not see it yet (chats not from Avito: as before)
  3 Free cancellation                          from the booking (Avito rules in Settings, the site's tariff), not the guest
  4 Passport (law) + door code BEFORE arrival  the passport is asked as soon as the guest says when they arrive;
                                               reminder after 1 h, the admin after 2 more h (no automatic cancel)
  5 The rest paid to the owner AT CHECK-IN     after the passport the bot waits for "я на месте", then the 7-minute
                                               payment, then the code. Nothing left to pay: the admin confirms first
                                               (a cached 0 may be stale - the code is never sent on it alone)
  6 Guest at the door too early                "я у двери" gets what is still missing (documents / check / payment)
  7 After moving in                            "Гость заселился": check cleanliness, hot water, appliances; problems
                                               ("нет горячей воды", "код не подходит", "не как на фото") go to the admin,
                                               with Avito support and the prepayment refund mentioned
  8 End                                        the manager presses "Гость выехал"
  The inbox now gives the bot from Avito (only when the booking was matched by its number, phone or check-in date,
  never by a name alone): avito_prepaid, free_cancel and debt = what the guest pays at check-in.
  rc-bot also reads the booking site's tariff ("Невозвратный") and cancellation text.

  Tests and reports: rent_workflow_studio\chat_test_reports\v5_avito_20261128\SUMMARY_V5.txt


VERSION 5.1 «QWEN-ПОМОЩНИК» (28.11.2026) - apartments by prompt, rollback, API tab (Swagger)
  The bot's graph did not change (still version 5 «Авито»). New in the app:

  1. Owner -> button «✦ Qwen»: write what to add or change, e.g.
       «Добавь квартиру Садовая 3, wifi Home / 12345678, парковка во дворе»
       «Во всех квартирах добавь в правила: тишина после 23:00»
       «У Ленина 17 поменяй код сейфа на 4821»
     Qwen plans the changes and the app saves them ALL OR NOTHING: one wrong step (unknown apartment, a field that
     does not exist like "price", an Avito item already on another apartment) = nothing changes, you see why.
     What changed is shown old -> new.
  2. Rollback: before every change the whole list is copied (the last 50 copies, in data\apartment_history).
     «Roll back» in the same window puts any copy back. The state before a rollback is copied too, so a rollback
     can be undone. Careful: a rollback also undoes what you changed by hand after that point.
  3. Deletes: Qwen NEVER deletes. A prompt that deletes opens a window «After your prompt this will delete: ...»
     with Delete / Deny (Deny is the default, Esc = Deny). A copy is kept before a confirmed delete.
     A request not answered in 30 minutes expires.
  4. API tab (left rail): Swagger UI with every method of the app; «Try it out» calls it for real.
     Methods with a lock need the owner password (button «Authorize», or open the Owner page first).
     Swagger UI is loaded from the internet (cdn.jsdelivr.net); offline a plain list is shown.
     At the top: «Ask Qwen about my app» - e.g. «Есть ли метод, чтобы написать гостю?»: Qwen says yes/no, the
     method, and gives curl and JavaScript examples. The full description: http://127.0.0.1:18090/api/openapi.json
  5. MCP server for Qwen (Qwen Code, LM Studio, Qwen-Agent, any MCP client): operator_chat\mcp.bat
     (= python -m inbox mcp). The inbox must be running. Tools: list_apartments, get_apartment, get_general,
     change_apartments, delete_apartments (only ASKS: you confirm in the Owner page), list_rollback_points,
     rollback, api_methods. Example for Qwen Code (~/.qwen/settings.json) or LM Studio (mcp.json):
       {"mcpServers": {"rent-apartments": {"command": "python", "args": ["-m", "inbox", "mcp"],
          "cwd": "C:\\path\\to\\operator_chat", "env": {"INBOX_OWNER_PASSWORD": "your owner password"}}}}
  Qwen here = the same Ollama model as the bot (OLLAMA_MODEL in .env). Tested with a fake Qwen (no Ollama on the
  test server): please try a few prompts on your PC; a wrong plan changes nothing, a bad change rolls back.
