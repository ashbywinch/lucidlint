"""Issue #149, the mixed pair: one class annotates its collaborator, the other
does not. The annotation is the only evidence there is, and it does not make
the two fields the same value — the shared read stays `value`."""


class Projection:
    def get(self):
        return None


class Alpha:
    def __init__(self, projection) -> None:
        self.projection = projection
        self.value: int = 0

    def get(self) -> int:
        return self.value

    def doubled(self) -> int:
        return self.value * 2


class Beta:
    def __init__(self, projection: Projection) -> None:
        self.projection = projection
        self.value: int = 0

    def get(self) -> int:
        return self.value

    def doubled(self) -> int:
        return self.value * 2
