def read_label(connection, name: str) -> str | None:
    row = connection.execute("SELECT label FROM labels WHERE name = ?", (name,)).fetchone()
    return None if row is None else str(row[0])
