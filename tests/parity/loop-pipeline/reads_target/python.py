def reads_target(items):
    out = []
    for _item in items:
        out.append(len(out) + 1)
    return out
