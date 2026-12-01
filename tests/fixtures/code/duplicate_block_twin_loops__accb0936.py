def propose(store, people, places, actor):
    written = 0
    with store.change(actor=actor) as change:
        for person in people:
            if change.people.get(person.id) is None:
                change.people.save(person)
                written += 1
        for place in places:
            if change.places.get(place.id) is None:
                change.places.save(place)
                written += 1
    return written
