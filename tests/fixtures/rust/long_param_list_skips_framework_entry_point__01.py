"""A framework-bound signature: the registrar builds the call, no code does."""


def command(name):
    """Stands in for typer.Typer.command: registers the function, calls it never."""

    def register(fn):
        return fn

    return register


@command("mine-apply")
def mine_apply(directory, url=None, dry_run=False, model="Russian", words_deck="words", backup_dir="backups"):
    """Six parameters, every one a CLI option; the framework binds each by name."""
    return directory or url or dry_run or model or words_deck or backup_dir
