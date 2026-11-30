"""The repository façade from issue #148: the collection is the public read seam,
and the row mapper it delegates to is a private collaborator it builds itself."""


class BatchProjection:
    """The private row mapper: rows in, records out."""

    def __init__(self, connection):
        self.connection = connection

    def get(self, batch_id):
        return self.connection.get(batch_id)

    def scans(self, batch_id):
        return ()


class Batches:
    """The batch collection: read through the store, write through a change."""

    def __init__(self, connection, change=None):
        self.projection = BatchProjection(connection)
        self.change = change

    def get(self, batch_id):
        return self.projection.get(batch_id)

    def scans(self, batch_id):
        return self.projection.scans(batch_id)

    def require(self, batch_id):
        found = self.get(batch_id)
        if found is None:
            raise KeyError(batch_id)
        return found
