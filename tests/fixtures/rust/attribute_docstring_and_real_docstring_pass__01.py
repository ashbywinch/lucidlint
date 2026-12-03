class Documented:
    """A real docstring, at the head of the body."""

    CONTENT_FILES: dict[str, str] = {}

    """The suffixes the exporter writes for each content kind."""


class Undocumented:
    def __init__(self) -> None:
        self.result: str | None = None
        """The last result, exposed for provenance."""
