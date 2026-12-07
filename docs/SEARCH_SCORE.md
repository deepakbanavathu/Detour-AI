# Place search score

Scored on 2026-12-07 against `tests/data/search_queries.csv` by `scripts/search_score.py`.
A query counts as found when a suggestion from the city's own place index lies within the sheet's distance of the expected point.
The outside geocoder the console falls back to is not asked.

| Kind of query | Queries | First suggestion | In the first three | In the first eight |
| --- | --- | --- | --- | --- |
| Whole name | 30 | 29 | 30 | 30 |
| First letters | 15 | 10 | 15 | 15 |
| Other spelling | 15 | 14 | 15 | 15 |
| Short form | 10 | 8 | 8 | 8 |
| Building | 15 | 11 | 12 | 12 |
| Landmark | 10 | 5 | 6 | 7 |
| Local script | 5 | 0 | 0 | 0 |
| All | 100 | 77 | 86 | 87 |

## Not found (13)

| Typed | Should find | What came first instead | Expected point from |
| --- | --- | --- | --- |
| nims | NIMS | nothing | memory |
| rgia | Rajiv Gandhi International Airport | nothing | memory |
| sarath city mall | Sarath City Capital Mall | nothing | memory |
| osmania university | Osmania University | Osmania University Road (flyover) | memory |
| hyderabad airport | Rajiv Gandhi International Airport | nothing | memory |
| hussain sagar | Hussain Sagar | Hussain Sagar Junction (landmark) | memory |
| biodiversity junction | Biodiversity | nothing | memory |
| kbr park | KBR Park | KBR Park Jn (junction) | memory |
| అమీర్‌పేట | Ameerpet | nothing | osm-index |
| మాదాపూర్ | Madhapur | nothing | osm-index |
| చార్మినార్ | Charminar | nothing | memory |
| अमीरपेट | Ameerpet | nothing | osm-index |
| हाइटेक सिटी | HITEC City | nothing | osm-index |

## Found, but not first (10)

| Typed | Should find | Position | What came first |
| --- | --- | --- | --- |
| kondapur | Kondapur | 2 | Kondapur (area) |
| madha | Madhapur | 2 | Madharam (area) |
| banj | Banjara Hills | 2 | Banjara Nagar (area) |
| begu | Begumpet | 2 | Begumpet (area) |
| panj | Panjagutta | 2 | Panjeshah (area) |
| khai | Khairatabad | 2 | Khaitalpur (area) |
| madapur | Madhapur | 2 | Amadapur I (landmark) |
| apollo hospital jubilee hills | Apollo Hospital | 3 | Jubilee Hills (area) |
| paradise | Paradise | 7 | Paradise (landmark) |
| durgam cheruvu | Durgam Cheruvu | 3 | Durgam Cheruvu (landmark) |
