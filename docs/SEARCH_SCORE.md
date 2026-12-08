# Place search score

Scored on 2026-12-08 against `tests/data/search_queries.csv` by `scripts/search_score.py`.
A query counts as found when a suggestion from the city's own place index lies within the sheet's distance of the expected point.
The outside geocoder the console falls back to is not asked.

| Kind of query | Queries | First suggestion | In the first three | In the first eight |
| --- | --- | --- | --- | --- |
| Whole name | 30 | 30 | 30 | 30 |
| First letters | 15 | 15 | 15 | 15 |
| Other spelling | 15 | 14 | 15 | 15 |
| Short form | 10 | 9 | 10 | 10 |
| Building | 15 | 13 | 15 | 15 |
| Landmark | 10 | 9 | 10 | 10 |
| Local script | 5 | 3 | 3 | 3 |
| All | 100 | 93 | 98 | 98 |

## Not found (2)

| Typed | Should find | What came first instead | Expected point from |
| --- | --- | --- | --- |
| अमीरपेट | Ameerpet | nothing | osm-index |
| हाइटेक सिटी | HITEC City | nothing | osm-index |

## Found, but not first (5)

| Typed | Should find | Position | What came first |
| --- | --- | --- | --- |
| madapur | Madhapur | 2 | Amadapur I (landmark) |
| hcu | University of Hyderabad | 2 | University of Hyderabad (landmark) |
| apollo hospital jubilee hills | Apollo Hospital | 3 | Jubilee Hills (area) |
| university of hyderabad | University of Hyderabad | 2 | University of Hyderabad (landmark) |
| paradise | Paradise | 3 | Paradise (landmark) |
