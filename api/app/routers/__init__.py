"""The HTTP endpoints, one module per API area. ROUTERS is the order they are registered in."""
from . import admin, channels, packs, pages, places, routes, trips, zones

ROUTERS = (pages.router, routes.router, places.router, zones.router, admin.router, packs.router, channels.router, trips.router)
