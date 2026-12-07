"""Trap test: messages that look like a scenario step but are not. Usage: python trap_check.py traps.json out.txt scheme..."""
import json, sys, collections
sys.path.insert(0, '.')
from workflow_builder import chat

traps = json.load(open(sys.argv[1], encoding='utf-8'))
out_path, schemes = sys.argv[2], sys.argv[3:]
L = ["TRAP TEST — сообщения, похожие на шаг сценария, но им не являющиеся",
     "Бот НЕ должен принимать их за этот шаг. Проверено в каждой фазе, где такой шаг возможен.", ""]
summary = []
for path in schemes:
    d = json.load(open(path, encoding='utf-8'))
    S = {s['id']: s for s in d['states']}
    E = {e['id']: e for e in d['events']}
    fails = collections.defaultdict(list)
    checks = 0
    for tr in traps:
        text = tr['text']
        img = text.lower().startswith('[photo]')
        msg = text[7:].strip() if img else text
        bad = set(tr.get('must_not') or []) & set(E)
        for st in d['states']:
            if st.get('terminal'):
                continue
            allowed = {t['event'] for t in d['transitions'] if t['from'] == st['id']}
            if not bad & allowed:
                continue
            se = chat.new_session(d); se['state'] = st['id']
            ev, _ = chat.match_events(d, se, msg, img)
            checks += 1
            if ev in bad:
                fails[(text, tr.get('why', ''))].append(f"{st['name']} → принял за «{E[ev].get('name') or ev}» ({ev})")
    n_bad = sum(len(v) for v in fails.values())
    summary.append(f"{path}: проверок {checks}, бот попался {n_bad} раз(а) на {len(fails)} из {len(traps)} ловушек")
    L += ["=" * 100, f"СХЕМА: {path}", f"Проверок: {checks}.  Ошибок: {n_bad}.  Ловушек, на которые бот попался: "
          f"{len(fails)} из {len(traps)}", "=" * 100]
    for (text, why), where in sorted(fails.items(), key=lambda x: -len(x[1])):
        L.append(f'\n✗ "{text}"   ({why})')
        L += [f"    в фазе {w}" for w in where[:8]] + ([f"    … и ещё {len(where) - 8}"] if len(where) > 8 else [])
    passed = [t['text'] for t in traps if (t['text'], t.get('why', '')) not in fails]
    L += ["", f"Бот не попался ({len(passed)}):"] + [f'  ✓ "{t}"' for t in passed] + [""]
open(out_path, 'w', encoding='utf-8').write("\n".join(summary + [""] + L))
print("\n".join(summary))
