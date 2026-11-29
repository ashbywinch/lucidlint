"""The health answer the service publishes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HealthAnswer:
    ok: bool = True
    ai: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "ai": self.ai}


def health() -> dict[str, Any]:
    return HealthAnswer(ai=False).to_dict()
