-- A route starts and ends on the road nearest the pin that the vehicle fits. Some of those roads cannot be left: a
-- road drawn in the map with no join to any other, a compound's internal roads, or a pocket enclosed by gated-layout
-- roads that vans, trucks and buses may not enter. A pin beside one got "no path" after three searches (26 of 280
-- sample results on Hyderabad). This records, per vehicle, which edges belong to the connected network, so the route
-- lookup can take the nearest road the vehicle can actually leave.
--
-- reach_mask uses the same bit per vehicle as static_mask. The default is 127 (every vehicle), so a database where the
-- record has not been built yet behaves exactly as before.
ALTER TABLE net.edge_dim ADD COLUMN IF NOT EXISTS reach_mask SMALLINT NOT NULL DEFAULT 127;

-- Whether the record is current. mask_version moves whenever who-fits is written; computed_version is the value the
-- record was built from. Two counters, not a flag: a rebuild takes about half a minute, and a correction accepted
-- while it runs must leave the record stale without waiting for the rebuild to finish.
CREATE TABLE IF NOT EXISTS net.reach_state (
  one              BOOLEAN PRIMARY KEY DEFAULT true CHECK (one),
  mask_version     BIGINT NOT NULL DEFAULT 1,
  computed_version BIGINT NOT NULL DEFAULT 0,
  computed_at      TIMESTAMPTZ,
  dirty            BOOLEAN GENERATED ALWAYS AS (computed_version <> mask_version) STORED
);
INSERT INTO net.reach_state (one) VALUES (true) ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION net.mark_reach_stale() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE net.reach_state SET mask_version = mask_version + 1;
  RETURN NULL;
END $$;

-- Writing reach_mask itself does not fire this: only who-fits (static_mask) and rows coming or going.
DROP TRIGGER IF EXISTS reach_stale_mask ON net.edge_dim;
CREATE TRIGGER reach_stale_mask AFTER UPDATE OF static_mask ON net.edge_dim FOR EACH STATEMENT EXECUTE FUNCTION net.mark_reach_stale();
DROP TRIGGER IF EXISTS reach_stale_rows ON net.edge_dim;
CREATE TRIGGER reach_stale_rows AFTER INSERT OR DELETE ON net.edge_dim FOR EACH STATEMENT EXECUTE FUNCTION net.mark_reach_stale();
DROP TRIGGER IF EXISTS reach_stale_truncate ON net.edge_dim;
CREATE TRIGGER reach_stale_truncate AFTER TRUNCATE ON net.edge_dim FOR EACH STATEMENT EXECUTE FUNCTION net.mark_reach_stale();

-- The rule, on any graph in pgRouting's edge form (id, source, target, cost, reverse_cost; a negative cost is a
-- direction that cannot be driven): the nodes of every part a vehicle can drive around in and get back out of.
-- GUARD SNAP-REACH: the largest part always counts; any other part counts from min_part nodes (a second city must not be dropped)
CREATE OR REPLACE FUNCTION net.reach_parts(edges_sql TEXT, min_part INT DEFAULT 1000) RETURNS TABLE (node BIGINT)
LANGUAGE sql AS $$
  WITH c AS (SELECT s.node, s.component FROM pgr_strongComponents(edges_sql) s),
       n AS (SELECT component, count(*) AS nodes FROM c GROUP BY component)
  SELECT c.node FROM c JOIN n USING (component)
  WHERE n.nodes >= min_part OR n.nodes = (SELECT max(nodes) FROM n)
$$;

-- Rebuild reach_mask for every vehicle from who-fits (static_mask) and the one-way flags. Returns the number of edges
-- whose record changed. Live closures, gates and water are not part of it: the record says what is connected on a
-- normal day. About half a minute on a city of half a million edges, so it runs at import and from the worker, never
-- inside a request.
CREATE OR REPLACE FUNCTION net.recompute_reach(min_part INT DEFAULT 1000) RETURNS INT LANGUAGE plpgsql AS $$
DECLARE
  p RECORD;
  v BIGINT;
  changed INT;
BEGIN
  SELECT mask_version INTO v FROM net.reach_state;

  CREATE TEMP TABLE IF NOT EXISTS reach_ok (profile_id INT NOT NULL, node BIGINT NOT NULL) ON COMMIT DROP;
  TRUNCATE reach_ok;
  FOR p IN SELECT profile_id FROM net.vehicle_profile ORDER BY profile_id LOOP
    INSERT INTO reach_ok (profile_id, node)
    SELECT p.profile_id, r.node
    FROM net.reach_parts(format(
      'SELECT e.edge_id AS id, e.src AS source, e.dst AS target, 1::float8 AS cost,
              (CASE WHEN e.oneway THEN -1 ELSE 1 END)::float8 AS reverse_cost
       FROM net.edge e JOIN net.edge_dim d USING (edge_id) WHERE (d.static_mask & %s) > 0', 1 << p.profile_id), min_part) r;
  END LOOP;
  ANALYZE reach_ok;

  -- an edge is in a vehicle's network when the vehicle fits it and both its ends are
  WITH m AS (
    SELECT e.edge_id, bit_or(1 << a.profile_id)::smallint AS mask
    FROM net.edge e
    JOIN net.edge_dim d USING (edge_id)
    JOIN reach_ok a ON a.node = e.src
    JOIN reach_ok b ON b.node = e.dst AND b.profile_id = a.profile_id
    WHERE (d.static_mask & (1 << a.profile_id)) > 0
    GROUP BY e.edge_id
  )
  UPDATE net.edge_dim d SET reach_mask = COALESCE(m.mask, 0)
  FROM net.edge_dim o LEFT JOIN m USING (edge_id)
  WHERE o.edge_id = d.edge_id AND d.reach_mask <> COALESCE(m.mask, 0);
  GET DIAGNOSTICS changed = ROW_COUNT;

  UPDATE net.reach_state SET computed_version = v, computed_at = now();
  RETURN changed;
END $$;

-- Build the record on a database that already holds a network. A fresh import builds it at the end of
-- import/build_network.sql.
DO $$
BEGIN
  IF to_regclass('net.edge') IS NOT NULL AND EXISTS (SELECT 1 FROM net.edge LIMIT 1) THEN
    PERFORM net.recompute_reach();
  END IF;
END $$;
