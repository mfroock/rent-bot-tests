"""Export a scheme as a Mermaid state diagram (paste into any Mermaid viewer to look at it)."""
from __future__ import annotations


def _label(text: str) -> str:
    return str(text).replace('"', "'").replace("\n", " ").replace(":", " -")


def to_mermaid(scheme: dict) -> str:
    lines = ["stateDiagram-v2"]
    for st in scheme["states"]:
        lines.append(f'    state "{_label(st.get("name") or st["id"])}" as {st["id"]}')
    lines.append(f'    [*] --> {scheme["initial_state"]}')
    events = {e["id"]: e.get("name") or e["id"] for e in scheme["events"]}
    for tr in scheme["transitions"]:
        label = _label(events.get(tr["event"], tr["event"]))
        if tr.get("guard"):
            label += f' [{tr["guard"]}]'
        if tr.get("actions"):
            label += " / " + ", ".join(tr["actions"])
        lines.append(f'    {tr["from"]} --> {tr["to"]}: {label}')
    for st in scheme["states"]:
        if st.get("terminal"):
            lines.append(f'    {st["id"]} --> [*]')
    for tm in scheme.get("timers", []):
        lines.append(f'    note right of {tm["in_state"]}: timer {tm["after_seconds"]}s -> {tm["event"]}')
    return "\n".join(lines) + "\n"
