"""Issue #147: the vocabulary class from the album — constants plus the rules
that read one record, and the one member that calls a service. No state, no
instances: the class is not top-level, it belongs inside the parent whose work
it does."""


class PageKinds:
    """The page-category vocabulary and the one routing rule: what a scan
    shows, and how that kind of page is read."""

    CONTENT_KINDS = ("photograph", "printed", "handwriting")
    TEXT_KINDS = ("printed", "handwriting")
    READ_ROUTES = ("none", "direct", "rows", "structured")

    @staticmethod
    def category_of(entry):
        """The category a classify record states, old spellings included."""
        return entry.get("kind", "photograph")

    @staticmethod
    def read_route(entry):
        """How a page is read, by its category: the one routing rule."""
        kind = PageKinds.category_of(entry)
        if kind == "printed":
            return "direct"
        if kind == "handwriting":
            return "rows"
        return "none"

    @staticmethod
    def classify_page(image, *, urlopen=None):
        """Ask the vision service what the page shows."""
        return urlopen(image)
