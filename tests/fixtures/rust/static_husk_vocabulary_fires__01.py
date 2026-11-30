class PageKinds:
    """The page-category vocabulary and the one routing rule: what a scan
    shows, and how that kind of page is read."""

    CONTENT_KINDS = ("photograph", "printed", "handwriting")
    TEXT_KINDS = ("printed", "handwriting")
    READ_ROUTES = ("none", "direct", "rows", "structured")

    @staticmethod
    def category_of(entry):
        return entry.get("kind", "photograph")

    @staticmethod
    def text_pages(pages, classify):
        return [name for name in pages if classify.get(name) in PageKinds.TEXT_KINDS]
