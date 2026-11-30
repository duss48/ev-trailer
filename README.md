# EV Trailer

A map of public DC fast chargers (50 kW and above) in Canada and the United States, for people towing a trailer.

Open the site at https://duss48.github.io/ev-trailer/. The page loads the station list from `stations-na.json` in this folder.

## Data sources

- **Open Charge Map** is the source of the station list: public DC chargers of 50 kW or more in Canada and the United States. The list in `stations-na.json` was fetched from the live API on 30 Nov 2026 (17,014 stations). The GitHub mirror `openchargemap/ocm-export` was still the 22 Apr 2026 export, so it was not used. The API needs a read key; the key is not stored in this repo. `tools/refresh_stations.py` rebuilds the file when `OCM_KEY` is set.
- **supercharge.info** is the source of the trailer-friendly Supercharger list. On 30 Nov 2026 that feed had 177 open trailer sites in Canada and the US. 63 of those were unmatched to the previous snapshot; all 63 are now on the map (60 added as their own pins, 3 matched to a live Open Charge Map site).
- **Circuit électrique** trailer sites come from the trailer list in the owner's app screenshots. All 194 verified trailer flags from the previous file are still present (186 by the same id, 8 older Circuit électrique pins appended because they are not in Open Charge Map).
- Plug types come from Open Charge Map connection records and from supercharge.info. 17,004 stations have a plug type (5,037 NACS, 12,957 CCS, 7,135 CHAdeMO). Ten stations have no plug record, so the page leaves the plug line off instead of saying unknown. Network names are the operator titles, not numeric operator ids.

## Colour tags and notes

Colour tags and notes are stored only on your device, in this browser. They are not uploaded to this site. Use Export and Import on the page if you want a copy to keep or move to another device.

A charger on the trailer-friendly list starts out green. Yellow is only a tag you set yourself. The first time this version loads, an older yellow tag on a listed trailer-friendly charger is cleared so that charger shows green again. Notes are left as they are.
