"""Issue #148, the other half: the class IS the forwarding — a private
collaborator it builds itself, and no public work of its own. The facade
exemption does not reach it, so the finding stands."""


class BatchProjection:
    """The private row mapper."""

    def __init__(self, connection):
        self.connection = connection

    def get(self, batch_id):
        return self.connection.get(batch_id)


class Batches:
    """Only forwarding: no other public work, so the class adds a hop."""

    def __init__(self, connection):
        self.projection = BatchProjection(connection)

    def get(self, batch_id):
        return self.projection.get(batch_id)
