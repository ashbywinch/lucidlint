"""Issue #149: two row mappers. They share `connection` and `COLUMNS` because
both map rows, but each returns its own table's record — the one identical
accessor is not enough to call them the same value."""

from typing import ClassVar


class Connection:
    def execute(self, sql, params):
        return None


class PageRow:
    pass


class ReviewRow:
    pass


class PageProjection:
    COLUMNS: ClassVar[tuple[str, ...]] = ("page_id", "sha256")

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def current_revision(self, key: str) -> int | None:
        row = self.connection.execute("SELECT revision FROM pages WHERE page_id = ?", (key,)).fetchone()
        return None if row is None else int(row["revision"])

    def get(self, key: str) -> PageRow | None:
        row = self.connection.execute("SELECT page_id FROM pages WHERE page_id = ?", (key,)).fetchone()
        return PageRow()

    def rows(self, key: str) -> tuple[PageRow, ...]:
        rows = self.connection.execute("SELECT page_id FROM page_rows WHERE page_id = ?", (key,)).fetchall()
        return tuple(PageRow() for row in rows)


class ReviewProjection:
    COLUMNS: ClassVar[tuple[str, ...]] = ("session_id", "status")

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def current_version(self, key: str) -> int | None:
        row = self.connection.execute("SELECT version FROM reviews WHERE session_id = ?", (key,)).fetchone()
        return None if row is None else int(row["version"])

    def get(self, key: str) -> ReviewRow | None:
        row = self.connection.execute("SELECT session_id FROM reviews WHERE session_id = ?", (key,)).fetchone()
        return ReviewRow()

    def rows(self, key: str) -> tuple[ReviewRow, ...]:
        rows = self.connection.execute("SELECT session_id FROM review_rows WHERE session_id = ?", (key,)).fetchall()
        return tuple(ReviewRow() for row in rows)
