def read_count(connection, name: str) -> int | None:
    row = connection.execute("SELECT count FROM counters WHERE name = ?", (name,)).fetchone()
    return None if row is None else int(row[0])
