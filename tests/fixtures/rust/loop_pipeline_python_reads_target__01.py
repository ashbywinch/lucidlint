"""A loop that reads the collection it grows is a scan, not a comprehension."""


class Row:
    """One row with its running position."""

    ordinal: int

    def __init__(self, ordinal: int) -> None:
        self.ordinal = ordinal


def running_ordinal(items):
    rows = []
    for item in items:
        rows.append(Row(ordinal=len(rows) + 1))
    return rows


def guard_reads_length(items):
    rows = []
    for item in items:
        if len(rows) < 3:
            rows.append(item)
    return rows


def store_reads_index(items):
    out = {}
    for item in items:
        out[len(out)] = item
    return out


def item_reads_prior_row(items):
    out = []
    for item in items:
        out.append(out[-1] if out else item)
    return out


def element_store(items):
    for item in items:
        item["x"] = 1
    return items


def plain_build(items):
    out = []
    for item in items:
        out.append(item.upper())
    return out


def item_reads_other(items, other):
    out = []
    for item in items:
        out.append(other[0])
    return out
