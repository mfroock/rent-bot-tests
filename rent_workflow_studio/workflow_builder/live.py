"""Live conditions: data known without asking the customer (hour, day of week, number of nights, ...).

scheme["variables"] = [{"id": "nights", "name": "Number of nights", "type": "number", "default": 2},
                       {"id": "weekday", "name": "Day of arrival", "type": "choice", "auto": "weekday",
                        "options": [{"value": "mon", "label": "Monday"}, ...]}]
A guard may have "when": an expression over the variables, for example  nights == 1,  hour >= 23 or hour < 8,
weekday in ["fri", "sat", "sun"].  Such a guard is a live condition: its fact is computed from the data, never typed
by the customer and never set by hand.

Expressions allow: variable names, numbers, "text", lists, == != < <= > >= in, not in, and, or, not, parentheses.
"""
from __future__ import annotations

import ast
import itertools
import re

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
AUTO_KINDS = {"weekday", "hour", "minute", "day", "month"}
_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ExpressionError(ValueError):
    pass


def variables(scheme: dict) -> list[dict]:
    return [v for v in scheme.get("variables") or [] if isinstance(v, dict) and isinstance(v.get("id"), str)]


def option_values(var: dict) -> list:
    return [o["value"] if isinstance(o, dict) else o for o in var.get("options") or []]


def option_label(var: dict, value) -> str:
    for o in var.get("options") or []:
        if isinstance(o, dict) and o.get("value") == value:
            return str(o.get("label") or value)
    return str(value)


def default_value(var: dict):
    if "default" in var and var["default"] is not None:
        return var["default"]
    if var.get("type") == "choice":
        vals = option_values(var)
        return vals[0] if vals else ""
    return "" if var.get("type") == "text" else 0


def default_data(scheme: dict, given: dict | None = None) -> dict:
    data = {v["id"]: default_value(v) for v in variables(scheme)}
    for k, val in (given or {}).items():
        if k in data and isinstance(val, (int, float, str)) and not isinstance(val, bool):
            data[k] = val
    return data


def parse(expr: str) -> ast.AST:
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"cannot read the expression: {exc.msg}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.Compare,
                                 ast.Name, ast.Load, ast.Constant, ast.List, ast.Tuple,
                                 ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)):
            raise ExpressionError(f"'{type(node).__name__}' is not allowed in a condition")
        if isinstance(node, ast.Constant) and (isinstance(node.value, bool) or not isinstance(node.value, (int, float, str))):
            raise ExpressionError("only numbers and text are allowed as values")
    return tree


def names(expr: str) -> set[str]:
    return {n.id for n in ast.walk(parse(expr)) if isinstance(n, ast.Name)}


def constants(expr: str) -> dict[str, set]:
    """Values each variable is compared with: used to pick the values worth testing."""
    out: dict[str, set] = {}
    for node in ast.walk(parse(expr)):
        if not isinstance(node, ast.Compare):
            continue
        parts = [node.left] + list(node.comparators)
        vars_here = [p.id for p in parts if isinstance(p, ast.Name)]
        vals = []
        for p in parts:
            for c in ast.walk(p):
                if isinstance(c, ast.Constant):
                    vals.append(c.value)
        for v in vars_here:
            out.setdefault(v, set()).update(vals)
    return out


def _ev(node, data):
    if isinstance(node, ast.Expression):
        return _ev(node.body, data)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in data:
            raise ExpressionError(f"unknown name '{node.id}'")
        return data[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_ev(e, data) for e in node.elts]
    if isinstance(node, ast.UnaryOp):
        val = _ev(node.operand, data)
        return (not val) if isinstance(node.op, ast.Not) else -val
    if isinstance(node, ast.BoolOp):
        vals = [bool(_ev(v, data)) for v in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.Compare):
        left = _ev(node.left, data)
        for op, comp in zip(node.ops, node.comparators):
            right = _ev(comp, data)
            ok = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
                  ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
                  ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}[type(op)](left, right)
            if not ok:
                return False
            left = right
        return True
    raise ExpressionError("unsupported expression")


def evaluate(expr: str, data: dict) -> bool:
    """True/False. A condition that cannot be computed (wrong type, unknown name) is False."""
    try:
        return bool(_ev(parse(expr), data))
    except (ExpressionError, TypeError):
        return False


def computed_guards(scheme: dict) -> list[dict]:
    return [g for g in scheme.get("guards") or [] if isinstance(g, dict) and isinstance(g.get("when"), str)
            and g["when"].strip()]


def apply(scheme: dict, session: dict) -> None:
    """Fill session["data"] with defaults and recompute the facts of every live condition."""
    session["data"] = default_data(scheme, session.get("data"))
    for g in computed_guards(scheme):
        session.setdefault("facts", {})[g["id"]] = evaluate(g["when"], session["data"])


def describe(scheme: dict, data: dict, facts: dict | None = None) -> str:
    """One line for prompts and reports: 'Number of nights = 1; Day of arrival = Friday'.
    facts (the AI prompts give them): a variable with "private_until": <fact>, e.g. the door codes, is left out until
    that fact is true, so that the AI cannot tell what it does not know."""
    return "; ".join(f"{v.get('name') or v['id']} = {option_label(v, data.get(v['id']))}" for v in variables(scheme)
                     if facts is None or not v.get("private_until") or facts.get(v["private_until"]) is True)


def fill(text: str, scheme: dict, data: dict) -> str:
    """Replace {variable_id} in a bot text with the current value."""
    by_id = {v["id"]: v for v in variables(scheme)}
    for vid, v in by_id.items():                # "optional": true = an empty value leaves no extra space behind
        if v.get("optional") is True and not str(option_label(v, data.get(vid)) or "").strip():
            text = re.sub(r"( ?)\{" + vid + r"\}( ?)", lambda m: " " if m.group(1) and m.group(2) else "", text)
    return re.sub(r"\{([a-z][a-z0-9_]*)\}",
                  lambda m: option_label(by_id[m.group(1)], data.get(m.group(1))) if m.group(1) in by_id else m.group(0), text)


def test_values(scheme: dict) -> dict[str, list]:
    """For every variable, the values worth testing: all options of a choice; for a number, the values its
    conditions compare it with, one below and one above each, and the default. "values" overrides this."""
    compared: dict[str, set] = {}
    for g in computed_guards(scheme):
        try:
            for k, vals in constants(g["when"]).items():
                compared.setdefault(k, set()).update(vals)
        except ExpressionError:
            pass
    out = {}
    for v in variables(scheme):
        if isinstance(v.get("values"), list) and v["values"]:
            out[v["id"]] = list(v["values"])
        elif v.get("type") == "choice":
            out[v["id"]] = option_values(v) or [default_value(v)]
        elif v.get("type") == "text":                  # shown in texts only (e.g. the apartment's door code)
            out[v["id"]] = [default_value(v)]
        else:
            nums = {default_value(v)}
            for c in compared.get(v["id"], ()):
                if isinstance(c, (int, float)) and not isinstance(c, bool):
                    nums.update({c - 1, c, c + 1})
            lo, hi = v.get("min"), v.get("max")
            nums = {n for n in nums if (lo is None or n >= lo) and (hi is None or n <= hi)}
            out[v["id"]] = sorted(nums)
    return out


def combinations(scheme: dict, limit: int = 20000) -> list[dict]:
    vals = test_values(scheme)
    ids = list(vals)
    combos = []
    for combo in itertools.product(*[vals[i] for i in ids]):
        combos.append(dict(zip(ids, combo)))
        if len(combos) >= limit:
            break
    return combos or [{}]


def validate(scheme: dict, guard_ids: set[str], errors: list[str], warnings: list[str]) -> None:
    raw = scheme.get("variables")
    if raw is not None and not isinstance(raw, list):
        errors.append("'variables' must be a list")
        return
    ids: set[str] = set()
    for i, v in enumerate(raw or []):
        if not isinstance(v, dict) or not isinstance(v.get("id"), str) or not _ID.match(v["id"]):
            errors.append(f"variables[{i}]: 'id' must be lowercase snake_case")
            continue
        vid = v["id"]
        if vid in ids:
            errors.append(f"duplicate variable id '{vid}'")
        ids.add(vid)
        if v.get("type") not in ("number", "choice", "text"):
            errors.append(f"variable '{vid}': 'type' must be \"number\", \"choice\" or \"text\"")
        elif v["type"] == "text":
            if "default" in v and not isinstance(v["default"], str):
                errors.append(f"variable '{vid}': the default of a text must be text")
        elif v["type"] == "choice":
            vals = option_values(v)
            if not vals:
                errors.append(f"variable '{vid}': a choice needs 'options'")
            elif "default" in v and v["default"] not in vals:
                errors.append(f"variable '{vid}': the default is not one of the options")
        elif "default" in v and (isinstance(v["default"], bool) or not isinstance(v["default"], (int, float))):
            errors.append(f"variable '{vid}': the default must be a number")
        if v.get("auto") is not None and v["auto"] not in AUTO_KINDS:
            errors.append(f"variable '{vid}': 'auto' must be one of {sorted(AUTO_KINDS)}")
    for g in scheme.get("guards") or []:
        if not isinstance(g, dict) or g.get("when") is None:
            continue
        if not isinstance(g["when"], str):
            errors.append(f"guard '{g.get('id')}': 'when' must be text")
            continue
        if not g["when"].strip():
            continue
        try:
            unknown = names(g["when"]) - ids
        except ExpressionError as exc:
            errors.append(f"guard '{g.get('id')}': condition \"{g['when']}\": {exc}")
            continue
        for n in sorted(unknown):
            errors.append(f"guard '{g.get('id')}': condition uses '{n}', which is not in the live data")
    computed = {g["id"] for g in computed_guards(scheme)}
    for holder, where in [(scheme.get("initial_facts"), "'initial_facts'")] + \
            [(t.get("set_facts"), f"transition '{t.get('id')}'") for t in scheme.get("transitions") or [] if isinstance(t, dict)]:
        for gid in (holder or {}) if isinstance(holder, dict) else ():
            if gid in computed:
                warnings.append(f"{where} sets '{gid}', but it is a live condition computed from the data; the value is ignored")
