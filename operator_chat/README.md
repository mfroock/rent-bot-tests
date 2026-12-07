# Guest Inbox

A Telegram-style chat window for guest conversations from every messenger and booking site in one place, like Beeper.
The AI assistant (your scheme's bot plus Qwen) answers guests when you press **AI reply** (or by itself, if you
choose so in Settings). You can take over any chat and talk to the guest yourself, and the AI calls you when it
can't answer properly.

## Start

Run `run.bat` (Windows), or:

    cd operator_chat
    python -m inbox --port 18090

Then open http://127.0.0.1:18090/. It needs only Python; it uses the blueprint editor in `../rent_workflow_studio`
for the scheme, the bot and Qwen. Ollama settings are the same as the editor's (`OLLAMA_MODEL`, `VISION_MODEL`,
`OLLAMA_BASE_URL`).

## One window

`start.bat` in the main folder (or `python start.py`) starts the editor, the debt service and this inbox together.
The rail on the left (a bar at the bottom on phones) switches between:

- **Chats**: this inbox.
- **Editor**: the blueprint editor, opened through this app at `/editor/` (it still runs on port 8080). If it is not
  running, the view says so.
- **Owner**: the owner's page (`/owner`), when it is installed.

The app remembers the last view (and the address shows it: `#chats`, `#editor`, `#owner`).
The debt of a guest is in each chat: the **Debt** button at the top of the chat.
`run.bat` still starts the inbox alone, as before.

## How to use it

- **AI reply** (top of a chat): by default the AI does not answer on its own. New guest messages mark the chat
  **Waiting** and pop up a toast; press **AI reply (N)** and the AI answers all N new messages in one go. Or just write
  to the guest yourself. Settings → "When the AI answers" → "Automatically" brings back the old behaviour.
- **Draft: see what the bot wants to write** — Settings → "What the AI writes" → "Shows it to me first". Then every
  reply of the bot/AI (also after Review approvals, timers and the check-out message) waits in a box above your message
  field instead of going to the guest; the chat gets a **Draft** flag and a toast. **Send** sends it (edit the text first
  if you like: an edited message is sent as yours), **Take over** does not send it, stops the AI and puts the text into
  your message field, **Discard** drops it. The scenario's phase has already moved on when the draft appears.
- **Chat list** (left): each guest has an avatar with a small messenger badge (Telegram, WhatsApp, Avito, Booking.com...).
  The chips on top filter by messenger, by "Needs you" (chats where the AI asked for help) and by "Talking" (chats you took over).
- **Take over** (top of a chat): the AI goes silent and you write to the guest. Writing a message in an AI chat also
  takes it over. **Return to AI** gives the chat back: the scenario continues where it was, and the AI sees what you wrote.
- **The AI calls you** with a toast (top right, with a short sound) and in the **bell** when:
  - Qwen decides it can't answer properly (a question outside the scenario, an upset guest, something looks wrong).
    It starts its reply with `[ADMIN: reason]`. The guest never sees that part; you see the reason.
  - the bot did not understand the guest and only sent its fallback message, or nothing at all;
  - Qwen/Ollama is not reachable, or a message could not be delivered.

  The chat gets a red **Needs you** flag and a yellow banner with the reason. Take over, or press Dismiss.
- **Menu → Test message**: write as a guest from any messenger to try things out. Test chats never send anything outside.
- **Menu → Settings**: the scheme the AI follows, Qwen's mode (off / helps when the bot is stuck / checks every
  message), and the messenger connections.

## Avito

1. Put your keys in `.env` (next to run.bat):

       AVITO_CLIENT_ID=your client id
       AVITO_CLIENT_SECRET=your client secret

2. Restart the app. The bottom of the chat list shows "Avito: connected as <your account>".

What happens then:
- Every 10 seconds (`AVITO_POLL_SECONDS`) the app reads your Avito chats. New guest messages appear with the Avito
  badge and the AI answers them through the Avito messenger. No public address is needed.
- Messages that were already in Avito when you first connected are not answered; only new ones are.
- Each chat shows its **listing** and the guest's **booking**: status, check-in and check-out, nights, guests,
  price, prepayment and contact. It appears in a strip under the chat header; click it (or the (i) button) for details,
  and press **Refresh** to reload. The booking is found among the listing's bookings by the guest's name.
- Qwen is given the booking and the listing, and told not to ask the guest for them. The scheme's live data is
  filled from the booking: `nights`, the arrival `weekday` and the number of guests.
- Avito system messages (for example about a booking) appear as grey notes and reload the booking.
- The booking panel shows what Avito's order page shows: check-in and check-out, nights, guests, stay cost,
  the guest's total, prepayment, Avito's commission, what you get from the prepayment, and what the guest pays at
  check-in (stay cost minus prepayment). Avito's API gives only dates, so the check-in and check-out **times** come
  from Settings → Avito (14:00 and 11:00 by default).
- **Cancellation rules** are not in Avito's API either. Copy them from your listing to Settings → Avito →
  Cancellation rules: free cancellation until N days before check-in, and what is kept after that (nothing, the first
  night, a percent, the prepayment, or the whole stay), plus any other conditions as text. Each booking then shows
  "free to cancel until ...", what is kept and what is refunded if the guest cancels now; the AI is told the same.
- Bookings are asked from 30 days back to a year ahead with unpaid ones included; if Avito refuses past dates (HTTP 400), the window starts today.
- Settings → Avito → "Booking details by chat or order" takes a chat id or link, or an order link
  (`/str/order/seller/<number>`), and shows Avito's raw JSON for it.
- **Booking JSON by chat id**: take the end of an Avito chat link (`/profile/messenger/channel/u2i-...`) and open

      http://127.0.0.1:18090/api/avito/booking/u2i-mksF_O96GppIYshxreJ0WA
      http://127.0.0.1:18090/profile/messenger/channel/u2i-mksF_O96GppIYshxreJ0WA   (same answer)

  It returns `{"chat_id", "found", "booking_details", "stay_rules", "guest", "listing", "booking", "booking_raw", "other_bookings"}`.
  `booking_details` is the flat summary with the money:
  `{"chat_id", "item_id", "avito_booking_id", "guest_name", "check_in", "check_out", "total_price", "prepayment",
  "payout_remainder", "status"}`, where `total_price` = `base_price`, `prepayment` = what the guest paid online
  through Avito, and `payout_remainder` = `total_price - prepayment` (what the guest pays at check-in). Avito's API has
  no payout field, so it is calculated. The same object is saved in each Avito chat's context.
  Put `AVITO_DEBUG=1` in `.env` to print the raw JSON of every `/realty/v1/.../bookings` answer to the console.
  `stay_rules` (always there) has the check-in/out times and the cancellation rules; `booking` has `check_in_at` /
  `check_out_at` ("2026-11-27 14:00") and `cancellation` (`free_until`, `free_now`, `cost_if_cancelled_now`,
  `refund_if_cancelled_now`, ...): `booking` is
  the same view as the booking panel, `booking_raw` is Avito's booking as it came. Status 404 if Avito does not know
  the chat, 502 if Avito fails. The chat does not have to be in the inbox, and nothing is answered.
- Settings → Avito turns reading off without removing the keys.

## Phase and steps (things the guest does not do)

The bar above the message box shows the **phase** of the scheme the chat is in, and buttons for the steps the bot is
waiting for that the guest does not do: a passport or receipt check ("passport_reader_passed"), a manager decision
("manager_cancels"), a timer. They are the blueprint editor's Simulate buttons for a real chat: the Review window presses them for you
(see below); otherwise a chat waits at "Проверка паспорта" for ever. Pressing one adds a note, and
the bot sends the texts of that step to the guest.

**Timers** of the scheme (for example 7 minutes to pay): by default the inbox only tells you when one is due, and you
press it. Settings → Timers → "Take timer steps by themselves" lets it take them alone. They count from the moment
the chat entered the phase.

API: `GET /api/chats/<id>/steps`, `POST /api/chats/<id>/event` with `{"event": "<id>"}`.

## Owner review: passport and receipt (чек)

Nothing checks passports or receipts by machine. You do, in the **Review** window:

1. When a chat enters a passport or receipt phase of the scheme («Проверка паспорта», «Проверка чека», the second
   tries...), a review opens: the **Review** button on the left rail shows the count, a notification arrives, and
   the window opens by itself on any tab.
2. The window shows the guest's photo(s) sent since the chat entered the phase, newest first (click to open full
   size). With no new photo it shows the last earlier ones and says so. For a receipt it also shows the debt from
   RealtyCalendar, and the guest's last messages.
3. **✓ Approve** takes the phase's "passed" step, **✕ Decline** its "failed" step (the guest is asked again, as the
   scheme says). An optional note goes into the chat for you; the guest does not see it.
4. If the chat leaves the phase some other way (you pressed a step in the chat, restarted it), the review disappears.

With an owner password (Settings → Owner) the window asks for it, like the Owner page.

Settings → Owner review: turn it off (then you press the steps in the chat yourself), and the phases, one per line:
`phase id: passport or receipt: approve step / decline step`. The defaults are the 6 passport and 4 receipt phases
of the zaselenie scheme.

API: `GET /api/reviews`, `POST /api/reviews/<id>` with `{"approve": true, "note": "..."}`.

## RealtyCalendar debt ("Задолженность")

The inbox can show each guest's debt from RealtyCalendar (the amount after "Задолженность:" on the booking's edit
card) and tell it to the AI, so the AI can answer "сколько мне доплатить?".

1. Start the debt service on a computer where it can log in to RealtyCalendar (folder `rc-bot`):

       python rc_debt.py --serve

   It needs `RC_LOGIN` and `RC_PASSWORD` in `rc-bot/.env`, and `pip install playwright` + `playwright install chromium`
   once. It answers on http://127.0.0.1:8765.
2. Settings → RealtyCalendar: the service address (http://127.0.0.1:8765 when both run on the same computer).
   The status line says whether the inbox reaches it.

What happens then:
- **Avito chats:** before the AI answers, the inbox asks the debt for the listing's address and the booking's check-in
  date (at most once every 30 minutes per chat; "Re-check after" in Settings). The AI is told the amount.
- **Any chat:** the **Debt** button at the top of a chat opens a window: type an address and a date (or leave the
  Avito ones) and press Check. The result appears as a note in the chat, as a pill in the booking strip, and is kept
  for the next AI answers of this chat.
- **Your bot's scheme:** in the blueprint editor, add a live data field with the id `debt` (number). The inbox fills
  it, so bot texts can say `Ваша доплата: {debt} ₽` and arrows can have conditions such as `debt > 0`.
  (Don't give it a default of 0 if a text depends on it: when the service can't answer, the default is used.)
- If the service is not running or the booking is not found, the chat still works; the Debt window shows why.
- **Service on another computer:** keep it on 127.0.0.1 and use an SSH tunnel
  (`ssh -L 8765:127.0.0.1:8765 user@server`), or start it with `--host 0.0.0.0` and put `RC_API_TOKEN=<long random
  word>` in `rc-bot/.env` and the same word in Settings → RealtyCalendar → Token. It refuses to listen on the
  network without a token of at least 16 characters.
- **Whose debt the AI hears:** in an Avito chat, only the debt of that chat's own booking. A lookup you type for
  another address or date is shown to you only; the AI keeps using the chat's own booking.

API: `POST /api/chats/<id>/debt` with `{}` (Avito address and date) or `{"address": "Ленина 17", "date": "30.11.2026"}`;
`GET /api/realty/status`.

## Owner: apartments and instructions

The **Owner** page (http://127.0.0.1:18090/owner, or "Owner" in the left menu) is where you tell the AI about each
apartment. Write in Russian, as you would tell a new manager.

Every instruction is either **before passport** or **after passport**. "After passport" means the guest's passport
was accepted: the chat's scenario has the fact `passport_present` (set by the passport-accepted arrows of the
scheme, e.g. after the operator presses the "passport passed" step).

- **General instructions**: two boxes for every guest, whatever the apartment: **before passport** (e.g.
  «Обращайся на «вы». Животные запрещены») and **after passport** (e.g. «Ключи при выезде вернуть в сейф»).
- **+ Add** an apartment: name, address, and two groups:
  - **Before passport** (the AI may tell these to anyone who writes about the apartment, even before booking): how to
    get there, parking, house rules, notes for the AI.
  - **After passport** (told only once the passport is accepted): check-in instructions, Wi-Fi, secret codes (door,
    lockbox, key safe, intercom), notes for the AI after the passport. Before that, the AI says the guest gets them
    after sending the passport, and calls you only if the guest insists or something is wrong.
- **Private notes** are for you only: they are never sent to the AI or to guests.
- **Avito item ids**: the number at the end of the listing link (`.../studiya_25m_4123456789` → `4123456789`). You
  can paste the whole link. With it, every Avito chat about that listing gets this apartment.
- **Other names and addresses**: extra words to recognise the apartment from a listing's address.
- **Active**: untick it for an apartment you don't rent now; the AI then ignores it.
- **Preview what the AI sees** shows the exact texts the AI gets for that apartment's guests, before and after the
  passport.
- Older `apartments.json` files are read as they are ("notes for the AI" become the before-passport notes) and saved
  in the new form with the next change.

Which apartment a chat is about:
1. the one chosen in the chat: the **🏠 pill** at the top of a chat opens a list; "Automatic" goes back to 2 and 3;
2. else the apartment with the chat's Avito item id;
3. else the apartment whose address (or other name) fits the Avito listing's address: the same street words and
   exactly the same house (17, 17а, 17к2, 17с1 and 17/1 are different houses; the city, "ул.", "д." and the flat
   number don't matter). A chat without a listing uses the address of its RealtyCalendar Debt lookup instead.
   If two apartments fit equally well, none is used: add the Avito item id, or choose by hand.

The AI is told the general instructions and the apartment's details, and told to use them when the guest asks and not
to invent anything that is not written. A scheme can use them too: add live data fields with the ids `apartment`,
`apartment_address`, `directions`, `parking`, `rules`, `before_notes` (always filled) or `checkin`, `wifi`, `codes`,
`after_notes` (filled only after the passport, also in the step that accepts it), and write `{wifi}` in a bot text.

**Owner password** (bottom of the Owner page): with it, the Owner page asks for it once per browser tab, and nobody
without it can read or change the apartments. Operators can still choose a chat's apartment (they see only names).
After 5 wrong passwords in a row, every further wrong one locks the Owner page for a minute.
The apartments are kept in `data/apartments.json`. If the file can't be saved (an antivirus or OneDrive holds it),
the page says so: save again a moment later. A broken apartment in the file is skipped and shown on the Owner page.

API: `GET/POST /api/apartments`, `PUT/DELETE /api/apartments/<id>`,
`GET /api/apartments/<id>/preview`, `GET /api/apartments/names`, `PUT /api/apartments/general` with
`{"general"?, "general_after"?}`, `POST /api/chats/<id>/apartment` with
`{"apartment_id": "<id>"}` or `{"apartment_id": null}`. With a password, send the header `X-Owner-Password`.

## Connecting messengers

| Messenger | How |
|---|---|
| Telegram | Create a bot with @BotFather, paste the token in Settings, tick "Receive". Guests write to your bot. Works without a public address. |
| WhatsApp | WhatsApp Cloud API (Meta): access token, phone number ID, and a verify token of your choice. In Meta's app settings, set the webhook to `https://<your public address>/webhook/whatsapp`. Your computer must be reachable from the internet (for example through a tunnel such as cloudflared or ngrok). |
| Booking.com, Airbnb, Instagram, VK, Ostrovok, Sutochno, website | Your integration (n8n, Make, a script) posts `{"chat_id", "name", "text", "image"?}` to `/webhook/<channel>` (for example `/webhook/booking`). Replies are posted as `{"channel", "chat_id", "text"}` to the reply address in Settings. Set a secret to require the `X-Inbox-Secret` header. |

## Files

- `.env`: Avito keys. `config.json`: other settings and tokens, written by the Settings window. Don't share either.
- `data/inbox.db`: chats, messages and notifications (SQLite). `data/media/`: photos from guests.
  `data/apartments.json`: your apartments and instructions (Owner page).
- `inbox/`: the server (`server.py`), the AI and takeover logic (`engine.py`), messengers (`connectors.py`), the page (`ui/`).
- `inbox/realty.py`: the RealtyCalendar debt (talks to `rc_debt.py --serve`).
- `inbox/reviews.py`: the owner review of passport and receipt photos (`ui/review.js` is its window).
- Tests: `python -m unittest discover tests`

Requests sent by other websites open in your browser are refused (the page's own requests and webhooks without an
Origin header still work). On 127.0.0.1 the app answers only to the names 127.0.0.1 and localhost (webhooks at
`/webhook/...` to any name, for tunnels); add other names in the `INBOX_ALLOWED_HOSTS` environment variable. There is no login. Keep it on 127.0.0.1, or protect it with a password before opening it to the internet for webhooks.
The manager can send text only; sending photos to guests is not supported yet.
