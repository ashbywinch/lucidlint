import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Person:
    id: str
    name: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Person":
        return cls(id=raw["id"], name=raw["name"])


def from_row(row: sqlite3.Row) -> Person:
    return Person.from_dict(
        {"id": row["person_id"], "name": row["name"], "age": row["age"]}
    )
