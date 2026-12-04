from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Person":
        return cls(id=raw["id"], name=raw["name"], meta=raw.get("meta", {}))


def from_row(row: Any) -> Person:
    return Person.from_dict(
        {
            "id": row["person_id"],
            "name": row["name"],
            "meta": {"city": row["city"], "postcode": row["postcode"]},
        }
    )
