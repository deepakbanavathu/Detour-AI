-- Builds geo.gazetteer and geo.gazetteer_alias from the osm2pgsql flex tables, and links net.edge.road_gaz_id.
-- Re-runnable: replaces gazetteer content (aliases cascade). Run after build_network.sql.
-- Run it with psql --single-transaction (import_osm.sh and `make gazetteer` do): the script empties the index first,
-- so a run that stops half-way must leave the previous index in place, not road names with no aliases.

\timing on
SET work_mem = '512MB';

UPDATE net.edge SET road_gaz_id = NULL WHERE road_gaz_id IS NOT NULL;
-- DELETE, not TRUNCATE ... CASCADE: net.edge references geo.gazetteer, and a cascading truncate would empty the network.
TRUNCATE geo.gazetteer_alias;
DELETE FROM geo.gazetteer;
ALTER TABLE geo.gazetteer ALTER COLUMN gaz_id RESTART;

-- helper: normalize a name the same way the API normalizer does for ASCII names
CREATE OR REPLACE FUNCTION geo.norm_name(t TEXT) RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
  SELECT NULLIF(btrim(regexp_replace(regexp_replace(lower(t), '[^a-z0-9/ \-]+', ' ', 'g'), '\s+', ' ', 'g')), '')
$$;

-- 1. ROAD: named highway ways merged by name within the city ---------------------------------------
WITH named AS (
  SELECT geo.norm_name(tags->>'name') AS nm, tags->>'name' AS canonical, geom
  FROM osm.highway WHERE tags ? 'name'
), merged AS (
  SELECT nm, min(canonical) AS canonical, ST_LineMerge(ST_Collect(geom)) AS geom
  FROM named WHERE nm IS NOT NULL GROUP BY nm
)
INSERT INTO geo.gazetteer (city_id, canonical, feature_class, geom, h3_r8, osm_type, popularity)
SELECT 1, canonical, 'ROAD', geom, h3_lat_lng_to_cell(ST_Centroid(geom), 8), 'w', 0
FROM merged;

-- link edges to their road feature: each named way joins the one ROAD row that carries its normalised name
-- GUARD GAZ-BUILD: one join, never a lookup per way; the per-way scan took about an hour on a full city
UPDATE net.edge e
SET road_gaz_id = w.gaz_id
FROM (
  SELECT h.way_id, g.gaz_id
  FROM osm.highway h
  JOIN geo.gazetteer g ON g.feature_class = 'ROAD' AND geo.norm_name(g.canonical) = geo.norm_name(h.tags->>'name')
  WHERE h.tags ? 'name'
) w
WHERE e.osm_way_id = w.way_id;

-- 2. UNDERPASS / FLYOVER / BRIDGE: named ways with tunnel / bridge tags, one feature per name ---------
WITH named AS (
  SELECT geo.norm_name(tags->>'name') AS nm, tags->>'name' AS canonical, geom,
         CASE WHEN tags->>'tunnel' IN ('yes','building_passage') OR (tags ? 'layer' AND (tags->>'layer') ~ '^-' ) THEN 'UNDERPASS'
              WHEN tags->>'bridge' = 'yes' THEN 'FLYOVER' END AS fc
  FROM osm.highway
  WHERE tags ? 'name' AND (tags->>'tunnel' IN ('yes','building_passage') OR tags->>'bridge' = 'yes'
                          OR (tags ? 'layer' AND (tags->>'layer') ~ '^-'))
)
INSERT INTO geo.gazetteer (city_id, canonical, feature_class, geom, h3_r8, osm_type, popularity)
SELECT 1, min(canonical), fc, ST_LineMerge(ST_Collect(geom)), h3_lat_lng_to_cell(ST_Centroid(ST_Collect(geom)), 8), 'w', 0
FROM named WHERE nm IS NOT NULL AND fc IS NOT NULL GROUP BY nm, fc;

-- 3. JUNCTION / SIGNAL / LANDMARK points --------------------------------------------------------------
INSERT INTO geo.gazetteer (city_id, canonical, feature_class, geom, h3_r8, osm_type, osm_id, popularity)
SELECT 1, name,
       CASE kind WHEN 'JUNCTION' THEN 'JUNCTION' WHEN 'SIGNAL' THEN 'SIGNAL' ELSE 'LANDMARK' END,
       geom, h3_lat_lng_to_cell(geom, 8), 'n', node_id, geo.place_importance(kind, tags)
FROM osm.place_point WHERE kind IN ('JUNCTION','SIGNAL','LANDMARK') AND geo.norm_alias(name) IS NOT NULL;

-- 4. Polygons. Suburbs, boundaries and land-use blocks are AREAs. The outline of a place of interest (POI: a hospital,
--    a campus, a park, a mall, a lake) or of a named building is a LANDMARK: most well-known places are drawn this way.
--    Then the place points that have no polygon of the same name. Importance comes from the map (migration 023).
INSERT INTO geo.gazetteer (city_id, canonical, feature_class, geom, h3_r8, osm_type, osm_id, popularity)
SELECT 1, name, CASE WHEN kind IN ('POI', 'BUILDING') THEN 'LANDMARK' ELSE 'AREA' END,
       ST_Multi(geom), h3_lat_lng_to_cell(ST_Centroid(geom), 8), osm_type::char(1), osm_id,
       geo.place_importance(kind, tags)
FROM osm.place_area
-- GUARD GAZ-BUILD: an area osm2pgsql could not assemble arrives with no geometry; one such row stopped the whole build
WHERE geo.norm_alias(name) IS NOT NULL AND geom IS NOT NULL;

INSERT INTO geo.gazetteer (city_id, canonical, feature_class, geom, h3_r8, osm_type, osm_id, popularity)
SELECT 1, p.name, 'AREA', p.geom, h3_lat_lng_to_cell(p.geom, 8), 'n', p.node_id, geo.place_importance(p.kind, p.tags)
FROM osm.place_point p
WHERE p.kind = 'PLACE' AND geo.norm_alias(p.name) IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM geo.gazetteer g WHERE g.feature_class = 'AREA' AND geo.norm_name(g.canonical) = geo.norm_name(p.name));

-- the planner must know the index was just refilled: with the statistics of the emptied table the alias joins take 30 times longer
ANALYZE geo.gazetteer;

-- 5. Aliases: the name itself, the no-suffix form, alt and old names, and the other names the map carries: Telugu,
--    Hindi, Urdu, Kannada and English names, short, official and local names. Search text is geo.norm_alias
--    (migration 023), which keeps those scripts; a tag holding several names separated by ';' gives one alias each. ---
-- GUARD GAZ-BUILD: each source is joined once; a scan of osm.highway per gazetteer row took over five minutes
INSERT INTO geo.gazetteer_alias (alias, gaz_id, weight)
SELECT DISTINCT ON (a.alias, a.gaz_id) a.alias, a.gaz_id, a.weight
FROM (
  SELECT geo.norm_alias(g.canonical) AS alias, g.gaz_id, 1.0::real AS weight FROM geo.gazetteer g
  UNION ALL
  SELECT geo.norm_alias(regexp_replace(g.canonical, '\s+(road|junction|flyover|underpass|circle|cross roads|x roads|signal|main road)$', '', 'i')), g.gaz_id, 0.9
  FROM geo.gazetteer g
  UNION ALL
  SELECT geo.norm_alias(h.tags->>'alt_name'), g.gaz_id, 0.8
  FROM osm.highway h JOIN geo.gazetteer g ON g.osm_type = 'w' AND g.canonical = h.tags->>'name' WHERE h.tags ? 'alt_name'
  UNION ALL
  SELECT geo.norm_alias(h.tags->>'old_name'), g.gaz_id, 0.7
  FROM osm.highway h JOIN geo.gazetteer g ON g.osm_type = 'w' AND g.canonical = h.tags->>'name' WHERE h.tags ? 'old_name'
  UNION ALL
  SELECT geo.norm_alias(p.tags->>'alt_name'), g.gaz_id, 0.8
  FROM osm.place_point p JOIN geo.gazetteer g ON g.osm_type = 'n' AND g.osm_id = p.node_id WHERE p.tags ? 'alt_name'
  UNION ALL
  -- a road's names in other scripts (the import keeps these three per way)
  SELECT geo.norm_alias(h.tags->>k.key), g.gaz_id, 0.95
  FROM osm.highway h JOIN geo.gazetteer g ON g.osm_type = 'w' AND g.canonical = h.tags->>'name'
  CROSS JOIN (VALUES ('name:te'), ('name:hi'), ('name:kn')) AS k(key)
  WHERE h.tags ? k.key
  UNION ALL
  -- a point's other names
  SELECT geo.norm_alias(v.name), g.gaz_id, k.w
  FROM osm.place_point p JOIN geo.gazetteer g ON g.osm_type = 'n' AND g.osm_id = p.node_id
  CROSS JOIN (VALUES ('name:te', 0.95::real), ('name:hi', 0.95), ('name:ur', 0.95), ('name:kn', 0.95), ('name:en', 0.9),
                     ('short_name', 0.9), ('official_name', 0.8), ('loc_name', 0.8), ('old_name', 0.7)) AS k(key, w)
  CROSS JOIN LATERAL regexp_split_to_table(p.tags->>k.key, '\s*;\s*') AS v(name)
  WHERE p.tags ? k.key
  UNION ALL
  -- an area's or an outline's other names (osm_type is W or R here; roads above are lower-case w)
  SELECT geo.norm_alias(v.name), g.gaz_id, k.w
  FROM osm.place_area p JOIN geo.gazetteer g ON g.osm_type = p.osm_type::char(1) AND g.osm_id = p.osm_id
  CROSS JOIN (VALUES ('name:te', 0.95::real), ('name:hi', 0.95), ('name:ur', 0.95), ('name:kn', 0.95), ('name:en', 0.9),
                     ('short_name', 0.9), ('alt_name', 0.8), ('official_name', 0.8), ('loc_name', 0.8), ('old_name', 0.7)) AS k(key, w)
  CROSS JOIN LATERAL regexp_split_to_table(p.tags->>k.key, '\s*;\s*') AS v(name)
  WHERE p.tags ? k.key
  UNION ALL
  -- a place point that gave way to a polygon of the same name (step 4) has no row of its own: its other names go to
  -- that area, when the area is the one around it (0.02 degrees is about 2 km; two suburbs can share a name)
  SELECT geo.norm_alias(v.name), g.gaz_id, k.w
  FROM osm.place_point p
  JOIN geo.gazetteer g ON g.feature_class = 'AREA' AND g.osm_type <> 'n' AND geo.norm_name(g.canonical) = geo.norm_name(p.name)
                      AND ST_DWithin(g.geom, p.geom, 0.02)
  CROSS JOIN (VALUES ('name:te', 0.95::real), ('name:hi', 0.95), ('name:ur', 0.95), ('name:kn', 0.95), ('name:en', 0.9),
                     ('short_name', 0.9), ('alt_name', 0.8), ('official_name', 0.8), ('loc_name', 0.8), ('old_name', 0.7)) AS k(key, w)
  CROSS JOIN LATERAL regexp_split_to_table(p.tags->>k.key, '\s*;\s*') AS v(name)
  WHERE p.kind = 'PLACE' AND p.tags ? k.key
) a
WHERE a.alias IS NOT NULL AND length(a.alias) >= 3
ORDER BY a.alias, a.gaz_id, a.weight DESC
ON CONFLICT DO NOTHING;

ANALYZE geo.gazetteer; ANALYZE geo.gazetteer_alias;

SELECT feature_class, count(*) FROM geo.gazetteer GROUP BY feature_class ORDER BY 2 DESC;
SELECT 'aliases' AS what, count(*) FROM geo.gazetteer_alias
UNION ALL SELECT 'edges linked to a road feature', count(*) FROM net.edge WHERE road_gaz_id IS NOT NULL;
