# Workflow builder

A local website with three parts: a **blueprint editor** for your state machine, a **chat** where you write as the guest and a rule-based bot answers by that state machine, and an optional **AI supervisor** (Qwen through Ollama) that watches the chat and steps in when the bot goes wrong. The scheme is saved as a **JSON file** that your app can run.

Python 3.10+ (tested on 3.13). The only optional package is `langgraph`. The editor is plain HTML/JS, no libraries, no internet needed.

## Start (Windows)

Double-click `run.bat`. It starts the server and opens http://127.0.0.1:8080/ in your browser.

By hand, in the folder that contains `workflow_builder`:

    $env:OLLAMA_MODEL="qwen3.8:27b"
    $env:VISION_MODEL="qwen3.8:27b"
    python -m workflow_builder serve --port 8080 --out-dir schemes

The model is called through your local Ollama (`http://localhost:11434`; change with `OLLAMA_BASE_URL`). Ollama must be running and the model pulled. The address and model are written in `workflow_builder/llm.py` (`LLMConfig`). Any OpenAI-compatible server works: put its address in `OLLAMA_BASE_URL` and, if needed, a key in `OLLAMA_API_KEY`. The old `QWEN_*` variables are no longer read.

The bot itself needs no model. Ollama is used only when "AI supervisor" is ticked, and for "Change with AI" / "Generate new".

**LangGraph (optional):** `pip install langgraph`. When it is installed, every chat turn runs through a LangGraph graph (badge "LangGraph"); without it the same steps run with the built-in engine.

**Other devices:** the site listens only on this PC. `python -m workflow_builder serve --host 0.0.0.0 --port 8080 --out-dir schemes` opens it to your local network. It has no login, so do not put it on the internet as it is.

## The chat (your bot, your graph)

The middle column is a chat. You write as the guest; the **bot** answers with fixed, automatic messages by the graph on the canvas (saved or not). The bot is deterministic: the same message in the same phase always gives the same result, and it needs no AI.

How the bot handles one guest message:

1. **Rules.** Each customer event has "Guest says" rules: words or phrases (whole words; upper/lower case and ё/е do not matter), `[photo]` (a photo is attached), `[any]` (any message), `re:...` (regular expression). The bot checks the events allowed in the current phase. Exactly one match = that event. A phrase beats `[any]`. No match, or two different events = the bot is stuck.
2. **State machine.** The event moves the chat along its arrow. Guards read the **facts**; an arrow can set facts, and the scheme can give facts that are true at the start.
3. **Automatic messages.** The bot sends the arrow's text ("Bot answers") and the text of the phase it enters ("Bot message when it enters this phase"), exactly as written. An arrow that leads back to the same phase (for example a question answered on the spot) sends only its own text; with no text, the AI answers.
4. **Auto steps.** If an arrow leaving the new phase is marked "Bot takes this step by itself", the bot takes it at once and sends those texts too, and so on until it reaches a phase where it must wait for the guest, a manager or a timer.

If the bot is stuck and the AI is off, it sends the scheme's "Bot message when it does not understand".

Click a phase or an arrow on the graph to edit its texts, rules, auto mark and facts in the Inspector. Auto arrows are labelled "auto:" on the graph.

**Phase.** The top of the chat always shows the phase the bot is in, its number, and the last phases it passed. The same phase glows green on the graph; with "Follow on graph" the graph moves to it after every message.

**AI (Qwen) as extra help.** The "AI" switch in the chat has three positions:

- *off*: only the bot answers.
- *helps when the bot is stuck*: Qwen is called only when something goes wrong: no rule matched the guest's message, the step was refused, or the step has no text. Qwen first looks for the event of your graph that the message really means; if there is one, the scenario continues with the bot's own texts. If nothing fits (a question, small talk), the phase does not change and Qwen writes the answer itself.
- *checks every message*: as above, and Qwen also checks each decision of the bot, so it catches a rule that matched by mistake ("I have NOT arrived yet" caught by the word "arrived"). One extra model call per guest message.

In every position Qwen works from your logic: the graph (current phase, allowed events, what is expected next) and your "Instructions for the AI" in the Process form. It can never change the phase or the facts by itself; only events of your graph do. Bot messages are marked BOT, Qwen's are marked AI and coloured amber, and a small line under each guest message shows what the bot and the AI decided. A photo goes to `VISION_MODEL`.

**Simulate** buttons fire an event directly: use them for things the guest does not do (system decisions, manager, timers ⏱). **Chat view** makes the chat big and hides the Inspector. **Restart** begins again from the first phase.

Your own graph is in `schemes/zaselenie.json` and opens by itself on the first start. See "Your graph" at the end.

## Live conditions

Live conditions are things the bot knows without asking the guest: the hour, the day of the week, the number of nights, anything your app can supply. The guest never types them.

1. **Live data.** In the Process form (right panel, nothing selected) add a field under "Live data": an id, a name, number or choice. A field can fill itself from the clock (hour, weekday, day, month, minute); in your app you pass the values in `session["data"]`.
2. **Live condition.** In the Guards list, the third box of a guard takes an expression over the live data: `nights == 1`, `hour >= 23 or hour < 8`, `weekday in ["fri", "sat", "sun"]`. Allowed: names of live data, numbers, "text", lists, `== != < <= > >=`, `in`, `not in`, `and`, `or`, `not`, brackets. The guard is then true or false by itself, recomputed on every message.
3. **Use it on an arrow** as its guard. With the arrow marked auto, the bot chooses the branch by itself: "1 night → ask for passport and prepayment", "2+ nights → ask for the passport".

What live conditions influence:

- **the bot's path**: guards on arrows;
- **the bot's texts**: write `{nights}` in a text and the value is put in;
- **the AI's prompt**: Qwen is told all the live data and every condition that is true now, with the instruction not to ask the guest for them.

The chat shows the live data in a "Live conditions" box at the top; change a value there to try another variation. The other kind of fact (passport accepted, receipt sent) is set by arrows ("Facts to set").

## Test scenarios

The **Test scenarios** button (or `python -m workflow_builder test schemes/zaselenie.json`) does two things, with no AI:

**1. Every situation.** It starts once for every variation of the live conditions (it tries the values each condition compares with, one below and one above, and every option of a choice), then walks through every phase with every combination of facts, firing every event exactly as the chat would. It reports errors (the chat gets stuck; a phase cannot reach a final phase; an event is refused because none of its guards is true; an arrow or phase that no scenario reaches; auto steps in a circle) and warnings where the bot needs help (a customer event without rules; one message matching two events equally; a guest message with no bot text after it).

**2. Test chats.** It plays the guest in a set of complete chats that together take every arrow at least once. For each customer step it writes a real message from the event's rules (or attaches a photo) and checks that the bot ends in the expected phase. Each chat lists the live conditions it ran with. "Save the full report" gives all chats as a text file.

Click a line of the result to see the place on the graph. When several rules match a message, the most specific wins: the longest phrase, then `[photo]`, then `[any]`.

## Using the chat in your rent app

    from workflow_builder import load_scheme, run_turn, ChatClient, LLMConfig

    scheme = load_scheme("schemes/zaselenie.json")
    out = run_turn(scheme, session, message="я на месте")                       # bot only, no AI
    out = run_turn(scheme, session, message="а парковка есть?", ai="help",      # AI helps when the bot is stuck ("check" = checks every message)
                   client=ChatClient(), vision_client=ChatClient(LLMConfig.from_env(vision=True)))
    out = run_turn(scheme, session, event="payment_confirmed")                  # something your app knows happened
    out = run_turn(scheme, None, message="бронь готова", data={"nights": 1, "weekday": "sat", "hour": 21})   # a new chat with its live data
    session = out["session"]      # store it per guest: state, facts, data, history, path. Update session["data"] when the data changes.
    out["messages"]               # texts to send, in order (empty = nothing to send); out["reply"] is all of them joined
    out["trace"]                  # what happened: rule, ai verdict, from/to, actions for your app, reply_by

With LangGraph (`pip install langgraph`) the same steps run as a graph `prepare → decide → transition → respond`:

    from langgraph.checkpoint.memory import MemorySaver
    from workflow_builder.langgraph_adapter import build_graph, send

    graph = build_graph(scheme, ChatClient(), checkpointer=MemorySaver())
    out = send(graph, "chat-42", message="We arrive at 12", ai="help")   # thread_id keeps state, facts and history

## The editor

- Drag a state to move it. Drag the round handle on its right edge to another state to connect them; drop on empty space to create a new state.
- Double-click empty canvas to add a state. Scroll to zoom, drag background to pan. Click a state or arrow to edit it in the right panel.
- Ctrl+Z / Ctrl+Y undo and redo, Ctrl+S saves, Delete removes the selection. Renaming an id updates every reference.
- **Assistant box:** type "add a refund step after cancellation with a 24 hour timer" and press *Change with AI*. The assistant gets the current scheme and returns the full updated one; invalid answers are sent back to it with the errors (up to 3 times). Undo restores the previous graph. *Generate new* builds a whole scheme from a business description.
- The badge shows live validation. Problems are listed on the right; click one to jump to it.
- Positions are stored in an optional `layout` field. Your app ignores it.

## Scheme file (format 1.0)

    {"schema_version": "1.0", "name": "...", "description": "...", "initial_state": "created",
     "states":      [{"id", "name", "description", "terminal": false, "on_enter": ["action_id"]}],
     "events":      [{"id", "name", "description", "source": "customer|staff|system|timer"}],
     "transitions": [{"id", "from", "event", "to", "guard": "guard_id", "actions": ["action_id"]}],
     "timers":      [{"id", "in_state", "after_seconds", "event"}],
     "actions":     [{"id", "description"}],
     "guards":      [{"id", "description"}],
     "layout":      {"state_id": {"x": 0, "y": 0}}}

Optional fields for the chat bot: `variables` (live data) and `when` on a guard (live condition); `match` on an event (the "Guest says" rules); `say`, `auto` and `set_facts` on a transition; `say` on a state; and top-level `initial_facts`, `fallback_message`, `ai_instructions`.

Rules enforced on save: ids are lowercase snake_case and unique; every reference exists; at least one terminal state; terminal states have no outgoing transitions or timers; no dead ends; no unreachable states; several transitions on the same (state, event) all need guards; a timer's event must have a transition from its state. See `examples/apartment_checkin.json`.

## Templates

Ready-made schemes live in `workflow_builder/templates/*.json` and appear in the editor toolbar ("Template: ...", then *Use template*). Using one opens a copy; the template itself is never changed. To add your own template, drop a valid scheme file into that folder. Included: apartment check-in in English and in Russian, both with rules, bot texts and facts filled in, so the chat works at once.

## Using the file in your business app

    from workflow_builder import load_scheme, StateMachine

    scheme = load_scheme("schemes/apartment_checkin.json")     # raises SchemeError if invalid
    sm = StateMachine(
        scheme,
        guards={"arrival_confirmed": lambda ctx: ctx["arrival_confirmed"]},   # one callable per guard id
        actions={"send_msg_01": lambda ctx: send_template("MSG-01", ctx)},    # optional handlers
        state=saved_state_from_your_db,                                       # omit to start at initial_state
    )
    result = sm.fire("guest_arrived", context)    # -> FireResult(from_state, to_state, transition_id, actions)
    save(sm.state)
    sm.timers()                                    # timers to schedule for the current state

`fire` raises `InvalidTransition` when the event is not allowed in the current state, and `MissingHandler` when a guard has no callable. Guards and actions are ids on purpose: the scheme says *what* happens, your code says *how*. Any other language can read the same JSON.

## CLI

    python -m workflow_builder generate "A small dental clinic ..." -o schemes/dental.json --mermaid dental.md
    python -m workflow_builder validate schemes/dental.json
    python -m workflow_builder mermaid schemes/dental.json

## HTTP API

`GET /schemes`, `GET|PUT /schemes/<name>`, `POST /validate {scheme}`, `POST /generate {prompt, save_as?}`, `POST /modify {scheme, instruction}`, `POST /chat {scheme, session?, message?, image?, event?}`, `GET /health`.

**The server has no authentication.** Keep it on localhost or a trusted network. Requests from other websites open
in your browser are refused, and on 127.0.0.1 it answers only to the names 127.0.0.1 and localhost (add others in
the `WORKFLOW_ALLOWED_HOSTS` environment variable).

**Guest inbox:** `operator_chat` runs this bot for real guests. If you add a live data field with the id `debt`
(number), the inbox fills it with the guest's debt from RealtyCalendar, so texts can say `{debt}` and arrows can
have conditions such as `debt > 0`. In this editor's chat, type a value in the Live conditions box to try it.

## Tests

    python -m unittest discover -s workflow_builder/tests -t .     # from the folder that contains workflow_builder/
    node workflow_builder/tests/model.test.js

## MCP server (connect an AI to a scheme)

    python -m workflow_builder mcp schemes/apartment_checkin.json --store cases.json

Standard library only, speaks MCP over stdio. Tools: `describe_workflow`, `start_case`, `get_state`, `fire_event` (with optional `facts` such as `{"passport_received": true}` for guards), `list_cases`. The AI reports which event happened; the workflow refuses events that are not allowed in the current state. Returned `run_actions` and `timers` are for your app to carry out. Case states are saved in the `--store` file.

Claude Code:  `claude mcp add workflow -- python -m workflow_builder mcp C:\path\schemes\apartment_checkin.json --store C:\path\cases.json`
(run from the folder that contains `workflow_builder`, or use full paths and set the working directory)

Claude Desktop (`claude_desktop_config.json`):

    {"mcpServers": {"workflow": {"command": "python",
      "args": ["-m", "workflow_builder", "mcp", "C:\\path\\schemes\\apartment_checkin.json", "--store", "C:\\path\\cases.json"],
      "cwd": "C:\\path\\folder_that_contains_workflow_builder"}}}

## Your graph, version 2 (26.11.2026)

`schemes/zaselenie.json` is now version 2. It is built from `zaselenie_fixed.json` by `tools/build_scheme_v2.py`,
which lists every change; your original is unchanged in `zaselenie_original_backup.json` (and in git: `git log`).

Test result: 83 of 83 phases and 187 of 187 arrows reached, 65 of 65 test chats end as expected, **0 errors** (the
original had 2 arrows that could never be taken and ~50 steps the bot could not recognise). The 19 warnings left are
on purpose: after a simple question or an unknown debt the bot has no fixed text, so the AI answers.

| Problem in the logic | Fix |
|---|---|
| Automatic checks (passport_reader_passed, check_approved, "auto: ...") were marked as things the guest says, so the bot waited for the guest to type them | they are system steps now (from zaselenie_fixed); steps the bot does by itself are marked auto |
| Two arrows could never be taken (`t_new_d`, `t_fix_43`: receipt fact never set there) | replaced (from zaselenie_fixed) |
| The guest could not cancel during the free cancellation period ("отменить" was not understood) | "отменить / отмена / передумал" → Отменено in the five free-time phases |
| "Оплатил" was not understood in "Нет вопросов — к оплате" and during the 7 minutes to pay | → Бронь оплачена / → "проверяем оплату" (also a receipt photo) |
| After a question the guest was stuck: only a staff step led back | the guest can go on (arrival time, "я на месте", another question, "нет вопросов") |
| Simple and complex questions had no rules | words for simple ones (парковка, Wi-Fi, адрес, полотенца...) and complex ones (скидка, возврат, ранний заезд, продлить, животные, жалоба...) |
| A photo without a caption in "Паспорт и предоплата" could be a passport or a receipt: the bot could not choose | new phase "Что на фото?": the bot asks to send it again with "паспорт" or "чек" |
| ~100 events, 6 conditions nothing used | removed (they filled the Simulate buttons and the lists) |

**New: debt from RealtyCalendar.** Live data `debt` ("-1 = неизвестно"), filled by the guest inbox. In the ten
phases where the guest waits, "сколько доплатить?" is answered on the spot: `debt > 0` → "Ваша доплата по брони:
{debt} ₽.", `debt == 0` → "задолженности нет", unknown → no fixed text, so the AI answers (and calls the manager if
it does not know). The guest stays in the same phase. Try it in the chat: set the debt in "Live conditions".

**Drawing.** Auto-layout puts the phases in columns from left to right; arrows are curves, arrows going back are
dashed arcs, questions answered on the spot are small loops. Arrows into phases many others lead to (Отменено,
Перевод на администратора, "нет 18") are short stubs with a chip "→ Отменено"; the "All lines" button draws them in
full. Hover a phase to see only its arrows. Labels show when you zoom in.

## Your graph, version 1 (`schemes/zaselenie_fixed.json` and the report below)

This is your file `logic_fix_n4.json`, made to run as a bot. Result of the test: 274 situations, all 64 phases reached, all 107 arrows taken, every situation can reach a final phase, 16 of 16 test chats ended as expected. `SCENARIO_TEST_REPORT.txt` has the full result with every chat.

**Live conditions added:** live data "Количество суток", "День недели заезда" (from the clock), "Час сейчас" (from the clock); conditions `stay_one_night` (`nights == 1`), `stay_two_plus` (`nights >= 2`), `arrival_weekend`, `arrival_weekday`. The six arrows after "Время, кол-во суток, день недели" are auto with these guards, so after "я на месте" the bot goes straight to the right request. The hour is known to the bot and the AI, but no arrow of your graph depends on it yet; add a guard such as `hour >= 23 or hour < 8` when you need one.

**Mistakes the test found in the logic, and the fix for each** (change any of them back in the editor):

| Mistake | Fix |
|---|---|
| `payment_confirmed` needed `payment_confirmed_guard`, which nothing ever sets. Payment could never be confirmed; "Оплата после дедлайна получена" was a dead end. | Guard removed from `t51`, `t62`. |
| `both_sent` needed `documents_complete`, which nothing ever sets. | Guard removed from `t_new_j`. |
| No facts were ever set, so every guarded arrow was dead. | Arrows now set `passport_present` (check passed, admin approved), `receipt_present` (receipt sent; cleared when the payment check fails) and `arrival_confirmed`. Start facts: no passport, no receipt, not arrived. |
| No final phase after payment: the questions loop never ended. | New final phase "Заселение завершено"; "Вопросы → нет вопросов → Нет (больше вопросов) → Заселение завершено". |
| "Перевод на администратора" had no cancel exit, and refused `admin_approved_passport` when there was no receipt. | Added `admin_resolved_cancel → Отменено` and `admin_approved_passport [receipt_missing] → Прошёл проверку`. |
| "passport_reader (2+ суток)" refused "passed" when the receipt was already there (1-night bookings that sent the receipt first). | Added `passport_reader_passed [receipt_present] → Инструкция по заселению`. |
| "Приехал / Не приехал" had no way to decide. | "я приехал" sets `arrival_confirmed` and leads to the instruction; any other message gets "we send the instruction when you arrive" and waits again. |
| `manager_cancels` from "1 сутки" could never happen, because the bot leaves that phase at once. | Moved to "Паспорт и предоплата", the phase where the bot waits. |

**Also added (drafts to check):** Russian bot texts on the phases, "Guest says" rules on the events with clear names, auto marks on 30 steps the bot does itself (including "Бронь оплачена → Инструкция без деталей → Ждём гостя"), a fallback message, AI instructions.

**Left for you** (the 9 warnings of the test):

- Questions. The bot cannot tell a basic question from a non-basic one or answer it; these events have no rules and no texts. This is the job of the AI ("helps when the bot is stuck").
- A photo without text in "Паспорт и предоплата" can be a passport or a receipt. The bot asks again; with AI on, the vision model decides. A caption ("паспорт", "чек") works without AI.
- Two things in your logic that work but look odd: with 2+ nights the guest says "я на месте" before the passport and is then asked to write again on arrival; and after a second passport check with a receipt already sent, the bot gives the instruction without the payment check (`t_new_d`).

## Version 7 «500 гостей и ловушки» (28.11.2026)

`test500.bat` plays 500 complete guest chats (every arrow of the graph); 200 of the guests also send traps, messages
that look like a step but are not ("не передумали, всё в силе", "оплатил бы, но...", "буду через 20 минут",
"забронировал на 2 ночи"). Version 7 (`tools/build_scheme_v7.py`, from `schemes/zaselenie_v6.json`): 99.2 % of the
guests with no mistake (version 6: 66.8 %), no trap taken as a step (version 6: 95 of 358). Details and the
numbers on the old tests: `chat_test_reports/test500_20261128/SUMMARY.txt`.
