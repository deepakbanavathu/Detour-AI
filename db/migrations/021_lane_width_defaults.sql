-- A road with no lane tag was given 8 lanes. The import capped the tag with LEAST(<tag or NULL>, 8), and in
-- PostgreSQL LEAST ignores NULL, so a missing tag came out as 8 lanes and a width of 24.5 m. On Hyderabad that was
-- 97.9% of the edges, all recorded as 'LANES_INFER', and the class defaults below were never reached: the rules that
-- depend on width (two-way lanes too narrow to pass, filtering, alleys) could not tell a lane from a highway.
--
-- The rule now lives in the two functions here; import/build_network.sql calls them, and the block at the end puts an
-- existing network right in place (edge ids do not change, so stored route packs and gate cut sets stay valid).

-- GUARD LANE-WIDTH: a missing, zero or unreadable lane tag is NULL, never 8; do not cap with LEAST or GREATEST on a nullable value
CREATE OR REPLACE FUNCTION net.lanes_from_tag(t TEXT) RETURNS SMALLINT LANGUAGE sql IMMUTABLE AS $$
  SELECT (CASE WHEN n IS NULL OR n < 1 THEN NULL WHEN n > 8 THEN 8 ELSE n END)::smallint
  FROM (SELECT NULLIF(left(regexp_replace(COALESCE(t, ''), '[^0-9].*$', ''), 6), '')::int AS n) x
$$;

-- Width of a road nobody measured or tagged, by road class (metres, kerb to kerb). Estimates, the same values the
-- import has always carried; calibrating them for Indian streets is a separate decision.
CREATE OR REPLACE FUNCTION net.class_width(hw TEXT) RETURNS REAL LANGUAGE sql IMMUTABLE AS $$
  SELECT (CASE hw
            WHEN 'motorway' THEN 14.0 WHEN 'trunk' THEN 14.0 WHEN 'primary' THEN 10.5 WHEN 'secondary' THEN 9.0
            WHEN 'tertiary' THEN 7.0 WHEN 'unclassified' THEN 5.0 WHEN 'residential' THEN 5.5
            WHEN 'living_street' THEN 3.5 WHEN 'service' THEN 3.0 ELSE 5.0 END)::real
$$;

-- Put an existing network right. Needs the osm.highway table the import leaves behind; without it there is nothing
-- to read the tags from, and the next import applies the rule instead.
DO $$
BEGIN
  IF to_regclass('osm.highway') IS NULL OR to_regclass('net.edge') IS NULL THEN
    RAISE NOTICE 'no imported network here: lane and width defaults apply at the next import';
    RETURN;
  END IF;

  UPDATE net.edge e SET lanes = net.lanes_from_tag(t.tags->>'lanes')
  FROM osm.highway t
  WHERE t.way_id = e.osm_way_id AND e.lanes IS DISTINCT FROM net.lanes_from_tag(t.tags->>'lanes');

  -- Only a width the import inferred is recomputed. A width from an OSM tag, a survey, telemetry or an accepted
  -- rider correction stays as it is. The flags and the who-fits mask follow the lanes and the width on every edge.
  UPDATE net.edge_dim d
  SET width_m = n.width_m, width_src = n.width_src,
      median = COALESCE(e.lanes >= 4 AND e.oneway, false),
      filterable = (COALESCE(e.lanes, 1) >= 2 AND n.width_m >= 6.5 AND COALESCE(t.tags->>'motorcycle', 'yes') <> 'no'),
      alley = n.width_m < 2.5,
      static_mask = net.static_mask(e.oneway, n.width_m, o.clearance_m, o.max_gvw_t, o.layout_private) & o.access_mask
  FROM net.edge e
  JOIN net.edge_dim o ON o.edge_id = e.edge_id
  JOIN osm.highway t ON t.way_id = e.osm_way_id
  CROSS JOIN LATERAL (
    SELECT CASE WHEN o.width_src IN ('LANES_INFER', 'CLASS_DEFAULT')
                THEN COALESCE(e.lanes * 3.0 + 0.5, net.class_width(e.highway))::real ELSE o.width_m END AS width_m,
           CASE WHEN o.width_src NOT IN ('LANES_INFER', 'CLASS_DEFAULT') THEN o.width_src
                WHEN e.lanes IS NOT NULL THEN 'LANES_INFER' ELSE 'CLASS_DEFAULT' END AS width_src
  ) n
  WHERE d.edge_id = e.edge_id;

  IF to_regproc('net.apply_corrections') IS NOT NULL THEN
    PERFORM net.apply_corrections();
  END IF;
END $$;

ANALYZE net.edge;
ANALYZE net.edge_dim;
