from __future__ import annotations

DEFAULT_PAGE_SIZE = 20


class Resource:
    def confirm_resources(self) -> int:
        return DEFAULT_PAGE_SIZE

    def draft_resources(self) -> int:
        return DEFAULT_PAGE_SIZE

    def generate_from_chat(self) -> int:
        return DEFAULT_PAGE_SIZE
