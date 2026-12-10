from dataclasses import dataclass
from typing import Any

from tools import records
from tools.records import Item


@dataclass(frozen=True)
class Person:
    id: str
    name: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Person":
        return cls(id=raw["id"], name=raw["name"])


def from_row(row: Any) -> Person:
    return Person.from_dict({"id": row["person_id"], "name": row["name"]})


def from_sidecar(sidecar: Any) -> Item:
    return Item.from_dict({"id": sidecar["id"], "type": sidecar["type"]})


def from_legacy(sidecar: Any) -> records.Item:
    return records.Item.from_dict({"id": sidecar["id"], "type": sidecar["type"]})
