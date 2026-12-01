def read_count(connection, key: str) -> int | None:
    row = connection.execute("SELECT count FROM counters WHERE name = ?", (key,)).fetchone()
    return None if row is None else int(row[0])
