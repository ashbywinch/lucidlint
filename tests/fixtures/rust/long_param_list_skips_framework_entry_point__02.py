"""A decorated helper production code calls: the call site is real."""

from functools import cache


@cache
def build(directory, url, dry_run, model, words_deck, backup_dir):
    return directory, url, dry_run, model, words_deck, backup_dir


def render():
    return build("results", "http://localhost", True, "Russian", "words", "backups")
