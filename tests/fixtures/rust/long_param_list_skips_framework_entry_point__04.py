"""A decorated name reached from a production string: the call site is dynamic."""

from functools import cache

DISPATCH = "module.build"


@cache
def build(directory, url, dry_run, model, words_deck, backup_dir):
    return directory, url, dry_run, model, words_deck, backup_dir
