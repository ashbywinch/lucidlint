"""Issue #149: two collections over different records. The shared fields are
injected collaborators, and each derives its accessors from its own row type —
not the same data in two homes."""

from __future__ import annotations


class BatchState:
    def __init__(self, batch_id: str) -> None:
        self.batch_id = batch_id


class DocumentState:
    def __init__(self, document_id: str) -> None:
        self.document_id = document_id


class Change:
    pass


class BatchProjection:
    def __init__(self, connection) -> None:
        self.connection = connection

    def get(self, batch_id: str) -> BatchState | None:
        return None

    def scans(self, batch_id: str) -> tuple[BatchState, ...]:
        return ()


class DocumentProjection:
    def __init__(self, connection) -> None:
        self.connection = connection

    def get(self, document_id: str) -> DocumentState | None:
        return None

    def pages(self, document_id: str) -> tuple[DocumentState, ...]:
        return ()


class Batches:
    def __init__(self, connection, change: Change | None = None) -> None:
        self.projection = BatchProjection(connection)
        self.change = change

    def get(self, batch_id: str) -> BatchState | None:
        return self.projection.get(batch_id)

    def scans(self, batch_id: str) -> tuple[BatchState, ...]:
        return self.projection.scans(batch_id)


class Documents:
    def __init__(self, connection, change: Change | None = None) -> None:
        self.projection = DocumentProjection(connection)
        self.change = change

    def get(self, document_id: str) -> DocumentState | None:
        return self.projection.get(document_id)

    def pages(self, document_id: str) -> tuple[DocumentState, ...]:
        return self.projection.pages(document_id)
