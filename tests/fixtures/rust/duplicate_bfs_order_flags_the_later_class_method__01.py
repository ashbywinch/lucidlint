def span(grid, row, c0, c1):
    lat_min = max(grid.a, grid.a + row * grid.d)
    lat_max = min(grid.b, grid.a + (row + 1) * grid.d)
    lon_min = max(grid.c, grid.c + c0 * grid.e)
    lon_max = min(grid.d, grid.c + (c1 + 1) * grid.e)
    return Rect(lat_min, lat_max, lon_min, lon_max)

class Grid:
    def cell_rect(self, r, c):
        lat_min = max(self.a, self.a + r * self.d)
        lat_max = min(self.b, self.a + (r + 1) * self.d)
        lon_min = max(self.c, self.c + c * self.e)
        lon_max = min(self.d, self.c + (c + 1) * self.e)
        return Rect(lat_min, lat_max, lon_min, lon_max)
