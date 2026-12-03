from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    CONTENT_FILES: dict[str, str] = {}

    """An archive item — the sidecar wire format the exporter writes."""


def store(item):
    target = item.name
    """Write the item's row to the archive's store."""
    return target
