def same_non_empty(q1, q2):
    if q1 and q2 and q2 == q1:
        return True
    return False


def strongest(best, overlap):
    if overlap and (best is None or overlap > best.overlap):
        return True
    return False


def settled(user, order):
    if user.active and order.paid and not user.locked:
        return True
    return False


def allowed(owner, record, scope):
    if (
        owner.active
        and record.owner_id == owner.id
        and validate(
            record, scope
        )
    ):
        return True
    return False
