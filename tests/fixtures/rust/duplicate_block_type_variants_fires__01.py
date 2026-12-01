class Store:
    def __init__(self, connection):
        self.people = People(connection)
        self.items = Items(connection)
        self.reviews = Reviews(connection)
        self.batches = Batches(connection)
        self.pages = Pages(connection)
        self.documents = Documents(connection)
