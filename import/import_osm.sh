#!/usr/bin/env bash
# Usage (on the host, with osmium + osm2pgsql installed, or inside a tools container):
#   DATABASE_URL=postgresql://detour:detour@127.0.0.1:5432/akrid_detourai ./import/import_osm.sh data/southern-zone-latest.osm.pbf
#
# Get the source file from Geofabrik: https://download.geofabrik.de/asia/india/southern-zone.html
# BBOX is min_lon,min_lat,max_lon,max_lat. Default covers the GHMC area plus a margin.
# SKIP_NETWORK=1 reloads the places and rebuilds the place index without rebuilding the road network (see step 4).
set -euo pipefail

PBF=${1:?path to a .osm.pbf}
BBOX=${BBOX:-78.20,17.20,78.75,17.65}
DATABASE_URL=${DATABASE_URL:?set DATABASE_URL}
WORK=${WORK:-/tmp/detourai}
mkdir -p "$WORK"

echo "== 1/5 extract bbox $BBOX"
osmium extract --bbox "$BBOX" --strategy complete_ways "$PBF" -o "$WORK/city.osm.pbf" --overwrite

echo "== 2/5 keep roads, point features, restrictions, and named outlines of places"
osmium tags-filter "$WORK/city.osm.pbf" \
    w/highway n/barrier n/highway=traffic_signals n/traffic_calming n/highway=crossing r/type=restriction \
    n/name n/place w/place w/landuse w/boundary r/place r/landuse r/boundary=administrative \
    -o "$WORK/roads.osm.pbf" --overwrite
# Places of interest and named buildings drawn as outlines (hospitals, campuses, parks, malls, lakes, stations).
# Two passes, so that only the NAMED ones are loaded: a city has several hundred thousand unnamed buildings.
osmium tags-filter "$WORK/city.osm.pbf" \
    wr/amenity wr/tourism wr/historic wr/shop wr/office wr/building wr/railway wr/public_transport wr/aeroway wr/leisure \
    wr/healthcare wr/natural=water \
    -o "$WORK/outlines-all.osm.pbf" --overwrite
osmium tags-filter "$WORK/outlines-all.osm.pbf" wr/name -o "$WORK/outlines.osm.pbf" --overwrite
osmium merge "$WORK/roads.osm.pbf" "$WORK/outlines.osm.pbf" -o "$WORK/load.osm.pbf" --overwrite

echo "== 3/5 osm2pgsql flex load into schema osm"
osm2pgsql --slim --drop --output=flex --style="$(dirname "$0")/detour.lua" \
    --cache 2000 -d "$DATABASE_URL" "$WORK/load.osm.pbf"

# SKIP_NETWORK=1 reloads the places only. Use it when the map file and the road rules are the ones the network was
# built from: osm.highway then comes back the same, and edge ids, widths and stored route packs stay as they are.
if [ "${SKIP_NETWORK:-0}" = "1" ]; then
    echo "== 4/5 road network left as it is (SKIP_NETWORK=1)"
else
    echo "== 4/5 build net.* from osm.*"
    psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f "$(dirname "$0")/build_network.sql"
fi

echo "== 5/5 build the gazetteer from osm.*"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 --single-transaction -f "$(dirname "$0")/build_gazetteer.sql"

echo "== done"
psql "$DATABASE_URL" -tAc "SELECT 'nodes '||count(*) FROM net.node UNION ALL SELECT 'edges '||count(*) FROM net.edge"
