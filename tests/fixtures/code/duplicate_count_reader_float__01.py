def read_count_float(connection, name: str) -> float | None:
    row = connection.execute("SELECT count FROM counters WHERE name = ?", (name,)).fetchone()
    return None if row is None else float(row[0])
