"""Type-ahead place search: literal matching of what was typed, and the fallback geocoder's answer."""
from app import gazetteer, geocode

BBOX = (78.20, 17.20, 78.75, 17.65)


def setup_module():
    gazetteer.set_abbreviations([(0, "rd", "road")])          # what was typed is normalised first; no database for this file


def test_typed_text_is_literal_inside_the_pattern():
    assert gazetteer.like_escape("100%_road") == "100\\%\\_road"
    assert gazetteer.like_escape("a\\b") == "a\\\\b" and gazetteer.like_escape("madhapur") == "madhapur"


def test_suggest_sql_ranks_the_whole_name_then_name_start_then_word_start_then_anywhere():
    s = gazetteer._SUGGEST_SQL
    # the whole name first: once places differ in importance, "shilparamam" must not lose to a better-known "Shilparamam, Uppal"
    assert s.index("a.alias = %(q)s::text AND a.weight >= 0.95 THEN 0") < s.index("%(prefix)s THEN 1") < s.index("%(word)s THEN 2") < s.index("%(inside)s THEN 3")
    assert "a.alias LIKE %(inside)s OR a.alias %% %(q)s" in s                 # trigram match still catches misspellings


PHOTON = {"features": [
    {"geometry": {"type": "Point", "coordinates": [78.3915, 17.4483]}, "properties": {"name": "Madhapur", "osm_value": "suburb", "city": "Hyderabad"}},
    {"geometry": {"type": "Point", "coordinates": [78.3920, 17.4490]}, "properties": {"name": "madhapur", "osm_value": "neighbourhood"}},          # same name again
    {"geometry": {"type": "Point", "coordinates": [77.5946, 12.9716]}, "properties": {"name": "Madhapur Layout", "osm_value": "suburb"}},         # Bengaluru: outside
    {"geometry": {"type": "Point", "coordinates": [78.40, 17.45]}, "properties": {"osm_value": "primary"}},                                       # no name
    {"geometry": {"type": "Polygon", "coordinates": []}, "properties": {"name": "Madhapur Lake"}},                                                # not a point
    {"geometry": {"type": "Point", "coordinates": [78.3890, 17.4410]}, "properties": {"name": "Madhapur Police Station", "osm_value": "police", "district": "Madhapur"}}]}


def test_geocoder_answer_keeps_named_points_inside_the_city_once_each():
    out = geocode.parse(PHOTON, BBOX)
    assert [o["name"] for o in out] == ["Madhapur", "Madhapur Police Station"]
    assert out[0] == {"gaz_id": None, "name": "Madhapur", "kind": "area", "lat": 17.4483, "lng": 78.3915, "source": "osm-search", "near": "Hyderabad"}
    assert out[1]["kind"] == "police" and out[1]["near"] == "Madhapur"
    assert geocode.parse({}, BBOX) == [] and geocode.parse({"features": [{}]}, BBOX) == []


def test_geocoder_is_skipped_for_short_text_or_when_switched_off(monkeypatch):
    assert geocode.search("mad", BBOX) == []                                    # under four letters: gazetteer only
    monkeypatch.setattr(geocode, "GEOCODER_URL", "")
    assert geocode.search("madhapur", BBOX) == []


# One place is often in the index twice: an area called Ameerpet and a point called Ameerpet a few metres from its middle.
AREA = {"gaz_id": 10, "canonical": "Ameerpet", "feature_class": "AREA", "clat": 17.4375, "clng": 78.4483, "rank": 0, "score": 0.5}
POINT = {"gaz_id": 11, "canonical": "ameerpet", "feature_class": "LANDMARK", "clat": 17.4380, "clng": 78.4480, "rank": 0, "score": 0.7}
ELSEWHERE = {"gaz_id": 12, "canonical": "Ameerpet", "feature_class": "LANDMARK", "clat": 17.5000, "clng": 78.5000, "rank": 0, "score": 0.4}


class TypedRows:
    """Stands in for the database connection: hands back the rows the suggestion query would."""
    def __init__(self, rows, prefix="amee%"):
        self.rows, self.prefix = rows, prefix

    def execute(self, sql, args):
        assert sql is gazetteer._SUGGEST_SQL and args["prefix"] == self.prefix
        return self

    def fetchall(self):
        return [dict(r) for r in self.rows]


def test_a_place_listed_twice_is_suggested_once_as_its_more_specific_entry():
    # suggestion rows carry no geometry text; merging the two entries must not need one
    out = gazetteer.suggest(TypedRows([AREA, POINT, ELSEWHERE]), "amee")
    assert [(r["gaz_id"], r["feature_class"]) for r in out] == [(11, "LANDMARK"), (12, "LANDMARK")]       # the far one is another place
    assert out[0]["canonical"] == "Ameerpet" and (out[0]["clat"], out[0]["clng"]) == (17.4380, 78.4480) and out[0]["score"] == 0.7


def test_merging_two_entries_still_carries_the_geometry_when_the_rows_have_one():
    # the rows resolve() reads do carry it, and the merged entry must point at the more specific geometry
    rows = [dict(AREA, geom_wkt="SRID=4326;POLYGON((0 0,1 0,1 1,0 0))"), dict(POINT, geom_wkt="SRID=4326;POINT(78.448 17.438)")]
    out = gazetteer._collapse(rows)
    assert len(out) == 1 and out[0]["gaz_id"] == 11 and out[0]["geom_wkt"] == "SRID=4326;POINT(78.448 17.438)"


# ---------------------------------------------------------------- text typed in another script

def test_text_typed_in_telugu_hindi_or_urdu_is_kept_whole():
    q = gazetteer.search_text
    assert q("అమీర్‌పేట") == "అమీర్పేట"            # the invisible joiner goes; vowel signs and the rest stay
    assert q("अमीरपेट") == "अमीरपेट"
    assert q("  హైటెక్   City!! ") == "హైటెక్ city"   # mixed scripts: Latin is lowered, punctuation and extra spaces go
    assert q("امیرپیٹ") == "امیرپیٹ"
    assert q("🚧") == ""                              # nothing searchable


def test_latin_text_is_cleaned_as_the_index_stores_names():
    for typed in ("  HITEC   City!! ", "Kachiguda X Roads twds Nampally Rd", "amee", "100%_road"):
        assert gazetteer.search_text(typed) == gazetteer.normalize(typed)    # without punctuation: as normalize() cleans it
    # normalize() keeps . , ; : ( ) for reading posts; geo.norm_alias drops them from every stored name, so typed text must too
    assert gazetteer.search_text("Dr. Reddy's Lab (Main), Gate-2;") == "dr reddy s lab main gate-2"
    assert gazetteer.search_text("Dr. Amb") == "dr amb"


def test_a_name_typed_in_telugu_is_looked_up_not_dropped():
    out = gazetteer.suggest(TypedRows([AREA], prefix="అమీర్పేట%"), "అమీర్‌పేట")
    assert [r["gaz_id"] for r in out] == [10]
