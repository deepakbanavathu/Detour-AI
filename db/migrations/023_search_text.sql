-- Place search: names in other scripts, how well known a place is, and a few short forms for Hyderabad.
--
-- Until now a name reached the place index through geo.norm_name, which keeps a to z and digits only. A place whose
-- map entry carries a Telugu, Hindi or Urdu name was searchable by its Latin name alone, and a place named only in
-- another script was left out. Every area also weighed the same, so typing "banj" put Banjara Nagar (a neighbourhood)
-- before Banjara Hills (a suburb with a Wikidata entry).
--
-- geo.norm_name is NOT changed: it also decides which road feature an edge links to (import/build_gazetteer.sql).

-- Text as it is stored for searching: lower case, letters and digits, of Latin, Devanagari to Malayalam (U+0900 to
-- U+0DFF: Hindi, Telugu, Kannada, Tamil and their neighbours) and Arabic script (Urdu). Vowel signs in those blocks
-- are kept: they are part of the word. The invisible joiners (U+200C, U+200D) are removed, because people type the
-- same word with and without them. For Latin text the result is exactly geo.norm_name's.
CREATE OR REPLACE FUNCTION geo.norm_alias(t TEXT) RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
  SELECT NULLIF(btrim(regexp_replace(regexp_replace(
           lower(replace(replace(normalize(t, NFC), U&'\200C', ''), U&'\200D', '')),
           '[^a-z0-9/ \-؀-ۿݐ-ݿऀ-෿]+', ' ', 'g'), '\s+', ' ', 'g')), '')
$$;

-- How well known a place is, from what the map itself says. Estimates, agreed on 2026-12-07; the suggestion query
-- orders by it after how well the text matches and the kind of place.
--   kind   PLACE, BOUNDARY, LANDUSE (areas); POI, BUILDING (named outlines); LANDMARK, JUNCTION, SIGNAL (points)
--   +1     when the map links the place to a Wikidata entry
CREATE OR REPLACE FUNCTION geo.place_importance(kind TEXT, tags JSONB) RETURNS REAL LANGUAGE sql IMMUTABLE AS $$
  SELECT (CASE kind
            WHEN 'PLACE' THEN CASE tags->>'place'
                                WHEN 'city' THEN 5 WHEN 'town' THEN 5 WHEN 'suburb' THEN 4 WHEN 'village' THEN 2
                                WHEN 'neighbourhood' THEN 1.5 WHEN 'quarter' THEN 1.5 ELSE 1 END
            WHEN 'BOUNDARY' THEN 0.8
            WHEN 'LANDUSE' THEN 0.5
            WHEN 'POI' THEN CASE WHEN tags->>'aeroway' IN ('aerodrome', 'terminal') OR tags->>'railway' = 'station'
                                   OR tags->>'amenity' IN ('bus_station', 'hospital', 'university') OR tags->>'shop' = 'mall'
                                   OR tags->>'tourism' IN ('museum', 'attraction') OR tags->>'leisure' = 'stadium'
                                 THEN 2 ELSE 1 END
            ELSE 0 END
          + CASE WHEN tags ? 'wikidata' THEN 1 ELSE 0 END)::real
$$;

-- Short forms people type for places in Hyderabad (city 1). mgbs, jbs, kphb and pvnr are already there (migration 006).
INSERT INTO geo.abbreviation (city_id, short, long) VALUES
 (1, 'nims', 'nizams institute of medical sciences'), (1, 'rgia', 'rajiv gandhi international airport'),
 (1, 'hcu', 'university of hyderabad'), (1, 'uoh', 'university of hyderabad'), (1, 'ou', 'osmania university')
ON CONFLICT (city_id, short) DO NOTHING;
