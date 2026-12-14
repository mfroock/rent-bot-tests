"""The bot's fixed answers as one text file that a person edits in Notepad, and back into the scheme.

    python -m workflow_builder.answers_file export schemes/zaselenie.json answers.txt
    python -m workflow_builder.answers_file import schemes/zaselenie.json answers.txt      (a copy of the scheme is kept)

In the editor: "Answers file" downloads it, "Load answers" puts the changed texts into the open graph (then Save).

Every different text is in the file once, with the places that use it; changing it changes all of them. The code in the
"=== ... ===" line is made from the old text, so a file still fits after the graph itself was edited; a text that was
changed meanwhile is reported, never guessed.
"""
from __future__ import annotations

import copy
import hashlib
import re
import shutil
import sys
import time
from pathlib import Path

from .stages import BY_NUMBER

PRIVATE = {"codes", "checkin", "wifi", "after_notes"}        # never added to a text that did not have them
END = "=== КОНЕЦ ==="
BLOCK = re.compile(r"^=== ([0-9a-f]{10}) ===[ \t]*\n(.*?)^=== КОНЕЦ ===[ \t]*$", re.M | re.S)
START = re.compile(r"^=== [0-9a-f]{10} ===", re.M)
ANSWER = re.compile(r"^ОТВЕТ:[ \t]*\n", re.M)
PLACE = re.compile(r"\{([a-z][a-z0-9_]*)\}")
HEAD = """ОТВЕТЫ БОТА
Схема: {name}

КАК ПРАВИТЬ
1. Меняйте только текст под строкой «ОТВЕТ:». Остальные строки не трогайте.
2. Слова в скобках, например {{codes}} или {{debt}}, бот заменяет сам. Оставьте их как есть.
   Ответы идут по шагам гостя: от брони до выезда.
3. Один ответ может работать в нескольких местах: правка изменит его везде.
4. Сохраните файл (кодировка UTF-8, как обычно в Блокноте).
5. В редакторе бота нажмите «Load answers», выберите файл, проверьте и нажмите «Save».
"""


def _key(text: str) -> str:
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:10]


def _items(scheme: dict):
    """(the dict that holds the text, its field, where it is used, stage for sorting) of every fixed text."""
    states = {s["id"]: s for s in scheme.get("states") or []}
    events = {e["id"]: e for e in scheme.get("events") or []}
    name = lambda d, i: (d.get(i) or {}).get("name") or i                                             # noqa: E731
    for s in scheme.get("states") or []:
        yield s, "say", f"бот переходит в фазу «{name(states, s['id'])}»", s.get("stage") or 99
    for t in scheme.get("transitions") or []:
        yield (t, "say", f"фаза «{name(states, t.get('from'))}», событие «{name(events, t.get('event'))}»",
               (states.get(t.get("from")) or {}).get("stage") or 99)
    yield scheme, "fallback_message", "бот не понял гостя", 100


def _has_text(holder: dict, field: str) -> bool:
    return isinstance(holder.get(field), str) and bool(holder[field].strip())


def _examples(scheme: dict) -> dict[int, list[str]]:
    """id of a transition -> what the guest writes to get it (the simple phrases of its rule)."""
    events = {e["id"]: e for e in scheme.get("events") or []}
    out = {}
    for t in scheme.get("transitions") or []:
        e = events.get(t.get("event")) or {}
        if e.get("source") == "customer":
            out[id(t)] = ["фото" if m == "[photo]" else m for m in e.get("match") or []
                          if m == "[photo]" or not re.match(r"re:|\[", m)][:4]
    return out


def export(scheme: dict) -> str:
    groups: dict[str, dict] = {}
    examples = _examples(scheme)
    for holder, field, where, stage in _items(scheme):
        if _has_text(holder, field):
            g = groups.setdefault(_key(holder[field]), {"text": holder[field].strip(), "where": [], "stage": stage, "guest": []})
            g["where"].append(where)
            g["stage"] = min(g["stage"], stage)
            g["guest"] += [x for x in examples.get(id(holder), []) if x not in g["guest"]]
    out, step = [HEAD.format(name=scheme.get("name") or "")], None
    for key, g in sorted(groups.items(), key=lambda kv: kv[1]["stage"]):       # stable: the graph's order in a stage
        if min(g["stage"], 99) != step:
            step = min(g["stage"], 99)
            title = f"ШАГ {step}. {BY_NUMBER[step]['name']}" if step in BY_NUMBER else "ОСТАЛЬНОЕ"
            out.append(f"{'#' * 70}\n#  {title}\n{'#' * 70}\n")
        more = f" (и ещё мест: {len(g['where']) - 3})" if len(g["where"]) > 3 else ""
        guest = "Гость пишет, например: " + ", ".join(f"«{x}»" for x in g["guest"][:5]) + "\n" if g["guest"] else ""
        out.append(f"=== {key} ===\nКогда: " + "; ".join(g["where"][:3]) + more + f"\n{guest}ОТВЕТ:\n{g['text']}\n{END}\n")
    return "\n".join(out)


def apply(scheme: dict, text: str) -> tuple[dict, dict]:
    """(a changed copy of the scheme, {"changed": [{"old", "new", "places"}], "problems": [str]}).
    A text with a problem is left as it was."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    if "�" in text:
        raise ValueError("файл сохранён не в UTF-8: в Блокноте выберите «Сохранить как» → кодировка UTF-8")
    blocks = list(BLOCK.finditer(text))
    if not blocks:
        raise ValueError("в файле нет ответов (строк «=== ... ===»): это не файл ответов бота")
    problems = []
    if len(blocks) != len(START.findall(text)):
        problems.append("у какого-то ответа нет строки «=== КОНЕЦ ===»: проверьте файл")
    scheme = copy.deepcopy(scheme)
    known = {v["id"] for v in scheme.get("variables") or [] if v.get("id")}
    places: dict[str, list] = {}
    for holder, field, _, _ in _items(scheme):
        if _has_text(holder, field):
            places.setdefault(_key(holder[field]), []).append((holder, field))
    changed, done = [], set()
    for m in blocks:
        key, body = m.group(1), m.group(2)
        a = ANSWER.search(body)
        if not a or START.search(body):
            problems.append(f"{key}: ответ не читается (нет строки «ОТВЕТ:» или «=== КОНЕЦ ===»), не изменён")
            continue
        new = body[a.end():].strip()
        if _key(new) == key:
            continue                                           # not edited
        short = new[:50].replace("\n", " ")
        if key in done:
            problems.append(f"«{short}»: этот ответ есть в файле дважды, взят первый")
            continue
        if key not in places:
            problems.append(f"«{short}»: такого ответа в этой схеме уже нет, не изменён")
            continue
        if not new:
            problems.append(f"{key}: пустой ответ, оставлен старый")
            continue
        old = places[key][0][0][places[key][0][1]].strip()
        before, after = set(PLACE.findall(old)), set(PLACE.findall(new))
        if after - before - known:
            problems.append(f"«{short}»: неизвестные слова в скобках: {', '.join(sorted(after - before - known))}; не изменён")
            continue
        if (after - before) & PRIVATE:
            problems.append(f"«{short}»: сюда нельзя добавить {', '.join(sorted((after - before) & PRIVATE))} "
                            "(коды только на месте); не изменён")
            continue
        if before - after:
            problems.append(f"«{short}»: изменён, но пропали слова в скобках: {', '.join(sorted(before - after))}")
        done.add(key)
        for holder, field in places[key]:
            holder[field] = new
        changed.append({"old": old, "new": new, "places": len(places[key])})
    return scheme, {"changed": changed, "problems": problems}


def main(argv: list[str]) -> int:
    import json
    from .store import save_scheme
    if len(argv) != 3 or argv[0] not in ("export", "import"):
        print(__doc__)
        return 2
    path, file = Path(argv[1]), Path(argv[2])
    scheme = json.loads(path.read_text(encoding="utf-8"))
    if argv[0] == "export":
        file.write_bytes(b"\xef\xbb\xbf" + export(scheme).replace("\n", "\r\n").encode("utf-8"))       # for Notepad
        print(f"saved {file}")
        return 0
    try:
        scheme, report = apply(scheme, file.read_bytes().decode("utf-8", "replace"))
    except ValueError as exc:
        print(exc)
        return 1
    for p in report["problems"]:
        print("!", p)
    if report["changed"]:
        backup = path.with_name(f"{path.stem}_before_answers_{time.strftime('%Y%m%d-%H%M%S')}.json")
        shutil.copy2(path, backup)
        save_scheme(scheme, path)
        print(f"copy of the old scheme: {backup}")
    print(f"changed: {len(report['changed'])} answer(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
