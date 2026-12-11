"""The 8 stages a guest goes through, for the owner's "where is this guest now" badge.

A scheme has many phases (states); each state may carry "stage": 1..8 (schema.py). The inbox shows the stage of a
chat's current phase as a coloured badge in the chat list, the editor lets you choose it per phase. Only the number is
stored in the scheme, so a stage can be renamed or recoloured here without touching the scheme files.

Colours: "bg"/"fg" for light pages, "dark_bg"/"dark_fg" for dark mode; every pair has a contrast of at least 4.5:1
(checked in tests/test_stages.py). The label is always written out, the colour only helps to scan the list.
"""
from __future__ import annotations

STAGES = [
    {"n": 1, "name": "Бронь", "bg": "#e3effd", "fg": "#154a8a", "dark_bg": "#16324f", "dark_fg": "#b9d6f8"},
    {"n": 2, "name": "Ждём гостя", "bg": "#dff3ef", "fg": "#0d5c52", "dark_bg": "#123f39", "dark_fg": "#a9e3d8"},
    {"n": 3, "name": "Паспорт", "bg": "#efe7fb", "fg": "#5b2a9c", "dark_bg": "#35204f", "dark_fg": "#d8c4f5"},
    {"n": 4, "name": "Ждём «я на месте»", "bg": "#fdf1d8", "fg": "#704400", "dark_bg": "#4a3410", "dark_fg": "#f6d999"},
    {"n": 5, "name": "Инструкция", "bg": "#dcf2fa", "fg": "#0b5068", "dark_bg": "#10394a", "dark_fg": "#a6def2"},
    {"n": 6, "name": "Оплата / чек", "bg": "#fde6da", "fg": "#8a3210", "dark_bg": "#52261a", "dark_fg": "#f8c4ab"},
    {"n": 7, "name": "Можно заселяться", "bg": "#e2f5e4", "fg": "#1b6628", "dark_bg": "#173d1d", "dark_fg": "#b4e6bb"},
    {"n": 8, "name": "Завершено", "bg": "#eceef1", "fg": "#454d57", "dark_bg": "#2d3138", "dark_fg": "#c9ced6"},
]
BY_NUMBER = {s["n"]: s for s in STAGES}


def is_valid_stage(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and n in BY_NUMBER


def stage_info(n) -> dict | None:
    """{"n", "name"} of a stage number, None for a missing or wrong one."""
    s = BY_NUMBER.get(n) if is_valid_stage(n) else None
    return {"n": s["n"], "name": s["name"]} if s else None
