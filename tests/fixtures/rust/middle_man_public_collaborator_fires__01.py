"""Issue #148's boundary: the class has other public work, but the collaborator
is public — callers can reach it, so the forwarding is still a hop."""


class Cache:
    def get(self, batch_id):
        return batch_id


class Batches:
    """Reads through a cache the caller passes and can reach itself."""

    def __init__(self, cache):
        self.cache: Cache = cache

    def get(self, batch_id):
        return self.cache.get(batch_id)

    def require(self, batch_id):
        found = self.get(batch_id)
        if found is None:
            raise KeyError(batch_id)
        return found
