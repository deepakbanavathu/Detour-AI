-- net.edge.road_gaz_id references geo.gazetteer, and nothing indexed it. Rebuilding the place index deletes every
-- gazetteer row, and PostgreSQL checks each deleted row against net.edge: without an index that is one scan of the
-- whole road network per row (about 2,700 scans on the first rebuild of a full city, about 20,000 on every later one).
-- Only named roads carry a link, so the index is partial and small.
CREATE INDEX IF NOT EXISTS edge_road_gaz ON net.edge (road_gaz_id) WHERE road_gaz_id IS NOT NULL;
