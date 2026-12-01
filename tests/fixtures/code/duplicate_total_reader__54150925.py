def read_total(connection, name: str) -> int | None:
    row = connection.execute("SELECT total FROM totals WHERE name = ?", (name,)).fetchone()
    return None if row is None else int(row[0])
