"""Boundaries whose return names no record the module declares."""

from __future__ import annotations

from typing import Any

from pkg.payloads import build_health_payload


def health() -> dict[str, Any]:
    return build_health_payload()


def summary() -> dict[str, Any]:
    return {"rows": 1, "words": 2}
