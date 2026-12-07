"""Save and load scheme files (UTF-8 JSON)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .schema import ValidationResult, validate


class SchemeError(Exception):
    def __init__(self, message: str, result: ValidationResult | None = None):
        super().__init__(message)
        self.result = result


def save_scheme(scheme: dict, path: str | os.PathLike, *, allow_invalid: bool = False) -> Path:
    """Validate and write the scheme atomically. Refuses an invalid scheme unless allow_invalid."""
    result = validate(scheme)
    if not result.ok and not allow_invalid:
        raise SchemeError("refusing to save an invalid scheme:\n- " + "\n- ".join(result.errors), result)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(scheme, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return target


def load_scheme(path: str | os.PathLike) -> dict:
    """Read a scheme file and validate it. Raises SchemeError if it cannot be used."""
    try:
        with open(path, encoding="utf-8") as fh:
            scheme = json.load(fh)
    except json.JSONDecodeError as exc:
        raise SchemeError(f"{path} is not valid JSON: {exc}") from exc
    result = validate(scheme)
    if not result.ok:
        raise SchemeError(f"{path} is not a valid scheme:\n- " + "\n- ".join(result.errors), result)
    return scheme
