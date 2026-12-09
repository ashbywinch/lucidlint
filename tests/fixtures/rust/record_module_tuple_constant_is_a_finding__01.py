"""A module-level fixed pair is a record; a variadic tuple is a sequence."""

PAIR: tuple[str, str] = ("label", "text")
NAMES: tuple[str, ...] = ("a", "b")
BARE: tuple = ("a", "b")
DECLARED: tuple[str, str]
MAYBE: tuple[str, str] | None = None


def takes_pair(pair: tuple[str, str]) -> tuple[str, str]:
    """The signature arm keeps firing for the same shape."""
    return pair
