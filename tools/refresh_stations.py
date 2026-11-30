#!/usr/bin/env python3
"""Rebuild stations-na.json from live Open Charge Map, then reapply trailer flags.

Open Charge Map requires an API key (the public map site ships a read key).
Pass it as OCM_KEY. This script never writes the key into the dataset.

Trailer flags already verified in the previous stations-na.json are copied
onto the new records by OCM id, merged id, or a close coordinate fallback.
Any verified trailer station that still does not match is kept as-is.
Open supercharge.info trailer stalls in Canada and the US are matched onto
Tesla stations, and sites the new list still does not contain are added.
"""

import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIONS_PATH = os.path.join(ROOT, "stations-na.json")
OCM = "https://api.openchargemap.io/v3"
SCI_URL = "https://supercharge.info/service/supercharge/allSites"
KEY = os.environ.get("OCM_KEY", "").strip()

# Same province tables the in-app refresh uses.
CA_PROV = {
    "quebec": "QC", "québec": "QC", "qc": "QC", "ontario": "ON", "on": "ON",
    "new brunswick": "NB", "new-brunswick": "NB", "nb": "NB",
    "nova scotia": "NS", "ns": "NS", "prince edward island": "PE", "pe": "PE", "pei": "PE",
    "newfoundland and labrador": "NL", "newfoundland": "NL", "nl": "NL",
    "alberta": "AB", "ab": "AB", "british columbia": "BC", "bc": "BC",
    "manitoba": "MB", "mb": "MB", "saskatchewan": "SK", "sk": "SK",
    "northwest territories": "NT", "nt": "NT", "nunavut": "NU", "nu": "NU",
    "yukon": "YT", "yt": "YT",
}
US_PROV = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR",
}
CA_CODES = set(["QC", "ON", "NB", "NS", "PE", "NL", "AB", "BC", "MB", "SK", "NT", "NU", "YT"])
US_CODES = set(["AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR", "GU", "VI", "AS", "MP"])
BAD_STATUS = {100, 150, 200, 210}
PUBLIC_USAGE = {0, 1, 4, 5, 7}
# DC plug families. 27 is NACS on the current OCM reference list.
PLUG_BY_ID = {
    2: "CHAdeMO",
    27: "NACS",
    30: "Tesla",
    32: "CCS",
    33: "CCS",
    1044: "CHAdeMO",
}
PLUG_ORDER = ["NACS", "CCS", "CHAdeMO", "Tesla"]
TRAILER_FIELDS = (
    "trailerFriendly", "trailerFriendlySource", "trailerFriendlyStalls",
    "trailerFriendlySciId", "trailerFriendlySciName", "trailerFriendlyCeName",
    "trailerFriendlyCePin", "trailerFriendlyCePorts", "trailerFriendlyOcmNote",
)


def get_json(url, timeout=120):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ev-trailer-refresh"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - retry then surface
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed {url.split('key=')[0]}… : {last}")


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    x = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, x)))


def norm_prov(raw, country):
    p = (raw or "").strip()
    if not p:
        return None
    codes = CA_CODES if country == "CA" else US_CODES
    if p.upper() in codes:
        return p.upper()
    table = CA_PROV if country == "CA" else US_PROV
    return table.get(p.lower())


def norm_name(value):
    text = "".join(ch.lower() if ch.isalnum() else " " for ch in str(value or ""))
    stop = {"brcc", "the", "a", "an"}
    return " ".join(part for part in text.split() if part not in stop)


def name_similar(a, b):
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if len(na) >= 8 and len(nb) >= 8 and (na in nb or nb in na):
        return True
    ta, tb = set(na.split()), set(nb.split())
    if not ta or not tb:
        return False
    inter = len(ta & tb)
    return inter / len(ta | tb) >= 0.75


def norm_addr(value):
    return " ".join(ch.lower() if ch.isalnum() else " " for ch in str(value or "")).split()


def should_merge(a, b):
    if haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) > 50:
        return False
    na = (a.get("network") or "").strip().lower()
    nb = (b.get("network") or "").strip().lower()
    same_net = (not na) or (not nb) or na == nb or "unknown" in na or "unknown" in nb
    similar = name_similar(a.get("name"), b.get("name"))
    aa, ba = norm_addr(a.get("address")), norm_addr(b.get("address"))
    same_a = bool(aa) and aa == ba
    if not (similar or same_a):
        return False
    if not same_net and not similar:
        return False
    return True


def completeness(station):
    score = len(station.get("address") or "")
    if station.get("city"):
        score += 10
    network = station.get("network") or ""
    if network and "unknown" not in network.lower():
        score += 5
    return score


def dedupe(stations):
    n = len(stations)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def uni(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    cell = 0.0005
    grid = defaultdict(list)
    for i, station in enumerate(stations):
        grid[(math.floor(station["lat"] / cell), math.floor(station["lon"] / cell))].append(i)
    for i, station in enumerate(stations):
        gi, gj = math.floor(station["lat"] / cell), math.floor(station["lon"] / cell)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for j in grid.get((gi + di, gj + dj), ()):
                    if j <= i:
                        continue
                    if should_merge(stations[i], stations[j]):
                        uni(i, j)
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    out = []
    for idxs in groups.values():
        group = [stations[i] for i in idxs]
        group.sort(key=lambda s: (int("".join(ch for ch in str(s["id"]) if ch.isdigit()) or "1000000000000"), str(s["id"])))
        keep = dict(group[0])
        merged = list(keep.get("_mergedIds") or [keep["id"]])
        plugs = list(keep.get("plugs") or [])
        for other in group[1:]:
            keep["kw"] = max(float(keep.get("kw") or 0), float(other.get("kw") or 0))
            keep["ports"] = max(int(keep.get("ports") or 0), int(other.get("ports") or 0))
            if completeness(other) > completeness(keep):
                keep["address"] = other.get("address") or keep.get("address")
                keep["city"] = other.get("city") or keep.get("city")
                keep["name"] = other.get("name") or keep.get("name")
            if (not keep.get("network") or "unknown" in str(keep.get("network")).lower()) and other.get("network"):
                keep["network"] = other["network"]
            for mid in other.get("_mergedIds") or [other["id"]]:
                if mid not in merged:
                    merged.append(mid)
            for plug in other.get("plugs") or []:
                if plug not in plugs:
                    plugs.append(plug)
            if other.get("trailerFriendly"):
                copy_trailer(other, keep)
        keep["_mergedIds"] = merged
        if plugs:
            keep["plugs"] = order_plugs(plugs)
        out.append(keep)
    return out


def order_plugs(plugs):
    seen = []
    for name in PLUG_ORDER:
        if name in plugs and name not in seen:
            seen.append(name)
    for name in plugs:
        if name not in seen:
            seen.append(name)
    return seen


def copy_trailer(src, dest):
    dest["trailerFriendly"] = True
    for field in TRAILER_FIELDS:
        if field == "trailerFriendly":
            continue
        if src.get(field) not in (None, "", []):
            if field == "trailerFriendlySource" and dest.get(field) and not str(dest.get("id", "")).startswith("sci-"):
                # Keep an existing non-empty source unless dest has none.
                dest.setdefault(field, src[field])
            else:
                dest[field] = src[field]
    if not dest.get("trailerFriendlySource") and src.get("trailerFriendlySource"):
        dest["trailerFriendlySource"] = src["trailerFriendlySource"]


def qualifying_connections(poi):
    found = []
    for conn in poi.get("Connections") or []:
        kw = conn.get("PowerKW") or 0
        ctype = conn.get("ConnectionTypeID")
        is_dc = conn.get("CurrentTypeID") == 30 or conn.get("LevelID") == 3 or (ctype in PLUG_BY_ID and kw >= 40)
        if not is_dc or kw < 50:
            continue
        found.append(conn)
    return found


def station_from_poi(poi, country, operators):
    if poi.get("StatusTypeID") in BAD_STATUS:
        return None
    usage = poi.get("UsageTypeID")
    if usage is not None and usage not in PUBLIC_USAGE:
        return None
    address = poi.get("AddressInfo") or {}
    prov = norm_prov(address.get("StateOrProvince"), country)
    if not prov:
        return None
    conns = qualifying_connections(poi)
    if not conns or address.get("Latitude") is None or address.get("Longitude") is None:
        return None
    ports = 0
    max_kw = 0
    plugs = []
    for conn in conns:
        kw = conn.get("PowerKW") or 0
        ports += conn.get("Quantity") or 1
        if kw > max_kw:
            max_kw = kw
        plug = PLUG_BY_ID.get(conn.get("ConnectionTypeID"))
        if plug and plug not in plugs:
            plugs.append(plug)
    op_id = poi.get("OperatorID")
    title = ""
    info = poi.get("OperatorInfo") or {}
    if info.get("Title"):
        title = str(info["Title"]).strip()
    elif op_id is not None:
        title = operators.get(op_id) or operators.get(str(op_id)) or ""
    if not title or str(title).strip().isdigit():
        title = "Unknown"
    if not plugs and "tesla" in title.lower():
        plugs.append("NACS")
    parts = [address.get("AddressLine1"), address.get("Town"), prov, address.get("Postcode")]
    return {
        "id": f"ocm-{poi.get('ID')}",
        "name": address.get("Title") or f"OCM-{poi.get('ID')}",
        "network": title,
        "address": ", ".join(str(p) for p in parts if p),
        "city": address.get("Town") or "",
        "prov": prov,
        "country": country,
        "lat": float(address["Latitude"]),
        "lon": float(address["Longitude"]),
        "kw": float(max_kw),
        "ports": int(ports),
        "plugs": order_plugs(plugs),
        "_mergedIds": [f"ocm-{poi.get('ID')}"],
    }


def fetch_operators():
    data = get_json(f"{OCM}/referencedata/?output=json&key={urllib.parse.quote(KEY)}")
    operators = {}
    for op in data.get("Operators") or []:
        if op.get("ID") is None:
            continue
        title = str(op.get("Title") or "").strip()
        if title and not title.isdigit():
            operators[op["ID"]] = title
    return operators


def fetch_country(country):
    pois = []
    last = 0
    while True:
        query = urllib.parse.urlencode({
            "output": "json",
            "compact": "true",
            "verbose": "false",
            "countrycode": country,
            "levelid": 3,
            "minpowerkw": 50,
            "maxresults": 2000,
            "sortby": "id_asc",
            "greaterthanid": last,
            "key": KEY,
        })
        batch = get_json(f"{OCM}/poi/?{query}")
        if not isinstance(batch, list) or not batch:
            break
        pois.extend(batch)
        new_last = max(int(p.get("ID") or 0) for p in batch)
        print(f"  {country} page {len(batch)} pois, through id {new_last}, total {len(pois)}", flush=True)
        if new_last <= last or len(batch) < 2000:
            break
        last = new_last
        time.sleep(0.25)
    return pois


def shared_token(a, b):
    ta = {t for t in norm_name(a).split() if len(t) >= 4}
    tb = {t for t in norm_name(b).split() if len(t) >= 4}
    return bool(ta & tb)


def network_family(name):
    n = (name or "").lower()
    if "tesla" in n:
        return "tesla"
    if "circuit" in n:
        return "circuit"
    if "flo" in n:
        return "flo"
    return n


def preserve_trailers(fresh, previous):
    verified = [s for s in previous if s.get("trailerFriendly") and not s.get("custom")]
    by_id = {}
    for station in verified:
        ids = set(station.get("_mergedIds") or [])
        ids.add(station.get("id"))
        for sid in ids:
            if sid:
                by_id.setdefault(sid, station)
    used = set()
    matched_id = 0
    for station in fresh:
        ids = set(station.get("_mergedIds") or [])
        ids.add(station.get("id"))
        found = None
        for sid in ids:
            if sid in by_id:
                found = by_id[sid]
                break
        if not found:
            continue
        copy_trailer(found, station)
        used.add(id(found))
        matched_id += 1
    matched_near = 0
    appended = 0
    for station in verified:
        if id(station) in used:
            continue
        best = None
        best_d = 1e18
        for candidate in fresh:
            if candidate.get("trailerFriendly") and candidate.get("trailerFriendlySource") == station.get("trailerFriendlySource") and candidate.get("id") == station.get("id"):
                continue
            dist = haversine_m(station["lat"], station["lon"], candidate["lat"], candidate["lon"])
            family_ok = network_family(station.get("network")) == network_family(candidate.get("network"))
            name_ok = shared_token(station.get("name"), candidate.get("name"))
            limit = 100 if True else 150
            if dist <= 100 or (dist <= 150 and (family_ok or name_ok)):
                if dist < best_d and not candidate.get("_trailerLock"):
                    best_d = dist
                    best = candidate
        if best is not None:
            # Do not steal a flag that already came from a different verified site.
            if not best.get("trailerFriendly"):
                copy_trailer(station, best)
                best["_trailerLock"] = True
                used.add(id(station))
                matched_near += 1
                continue
        fresh.append(json.loads(json.dumps(station)))
        used.add(id(station))
        appended += 1
    for station in fresh:
        station.pop("_trailerLock", None)
    return {
        "verified": len(verified),
        "matched_by_id": matched_id,
        "matched_by_coordinate": matched_near,
        "appended_unmatched": appended,
    }


def sci_plugs(site):
    plugs = site.get("plugs") or {}
    names = []
    if plugs.get("nacs") or plugs.get("tpc"):
        names.append("NACS")
    if plugs.get("ccs1") or plugs.get("ccs2") or plugs.get("ccs"):
        names.append("CCS")
    if plugs.get("chademo"):
        names.append("CHAdeMO")
    return names


def apply_superchargers(stations, sites):
    tesla = [s for s in stations if "tesla" in (s.get("network") or "").lower()]
    matched = 0
    added = 0
    unmatched_ids = []
    for site in sites:
        stalls = site.get("stalls") or {}
        trailer_stalls = stalls.get("trailerFriendly") or 0
        if not trailer_stalls:
            continue
        address = site.get("address") or {}
        country_name = address.get("country") or ""
        if country_name not in ("USA", "Canada"):
            continue
        if site.get("status") != "OPEN":
            continue
        gps = site.get("gps") or {}
        lat, lon = gps.get("latitude"), gps.get("longitude")
        if lat is None or lon is None:
            continue
        best = None
        best_d = 1e18
        loose = None
        loose_d = 1e18
        for station in tesla:
            dist = haversine_m(lat, lon, station["lat"], station["lon"])
            if dist < best_d:
                best_d = dist
                best = station
            if dist <= 150 and shared_token(site.get("name"), station.get("name")) and dist < loose_d:
                loose_d = dist
                loose = station
        chosen = best if best is not None and best_d <= 100 else None
        if chosen is None and loose is not None:
            chosen = loose
        plugs = sci_plugs(site)
        if chosen is None:
            state = address.get("state") or ""
            country = "US" if country_name == "USA" else "CA"
            record = {
                "id": f"sci-{site.get('id')}",
                "name": site.get("name") or f"Supercharger {site.get('id')}",
                "network": "Tesla Supercharger",
                "address": ", ".join(str(p) for p in (address.get("street"), address.get("city"), state, address.get("zip")) if p),
                "city": address.get("city") or "",
                "prov": state,
                "country": country,
                "lat": float(lat),
                "lon": float(lon),
                "kw": float(site.get("powerKilowatt") or 250),
                "ports": int(site.get("stallCount") or trailer_stalls),
                "plugs": order_plugs(plugs or ["NACS"]),
                "trailerFriendly": True,
                "trailerFriendlySource": "supercharge.info",
                "trailerFriendlyStalls": int(trailer_stalls),
                "trailerFriendlySciId": site.get("id"),
                "trailerFriendlySciName": site.get("name"),
                "_mergedIds": [f"sci-{site.get('id')}"],
            }
            stations.append(record)
            tesla.append(record)
            added += 1
            unmatched_ids.append(site.get("id"))
            continue
        chosen["trailerFriendly"] = True
        chosen["trailerFriendlySource"] = chosen.get("trailerFriendlySource") or "supercharge.info"
        if "supercharge" in str(chosen.get("trailerFriendlySource") or "") or "tesla" in (chosen.get("network") or "").lower():
            chosen["trailerFriendlySource"] = "supercharge.info"
            chosen["trailerFriendlyStalls"] = int(trailer_stalls)
            chosen["trailerFriendlySciId"] = site.get("id")
            chosen["trailerFriendlySciName"] = site.get("name")
        chosen["ports"] = max(int(chosen.get("ports") or 0), int(site.get("stallCount") or 0))
        if site.get("powerKilowatt"):
            chosen["kw"] = max(float(chosen.get("kw") or 0), float(site["powerKilowatt"]))
        merged_plugs = list(chosen.get("plugs") or [])
        for plug in plugs:
            if plug not in merged_plugs:
                merged_plugs.append(plug)
        if not merged_plugs:
            merged_plugs = ["NACS"]
        chosen["plugs"] = order_plugs(merged_plugs)
        matched += 1
    return {"open_ca_us_trailer": matched + added, "matched_existing": matched, "added": added, "added_ids": unmatched_ids}


def old_unmatched_superchargers(previous, sites):
    """Sites the April snapshot's 100 m / 150 m rule did not attach."""
    tesla = [s for s in previous if "tesla" in (s.get("network") or "").lower() or s.get("trailerFriendlySciId")]
    unmatched = []
    for site in sites:
        stalls = site.get("stalls") or {}
        if not stalls.get("trailerFriendly"):
            continue
        address = site.get("address") or {}
        if address.get("country") not in ("USA", "Canada") or site.get("status") != "OPEN":
            continue
        gps = site.get("gps") or {}
        lat, lon = gps.get("latitude"), gps.get("longitude")
        if lat is None:
            continue
        hit = False
        for station in tesla:
            dist = haversine_m(lat, lon, station["lat"], station["lon"])
            if dist <= 100 or (dist <= 150 and shared_token(site.get("name"), station.get("name"))):
                hit = True
                break
        if not hit:
            unmatched.append(site.get("id"))
    return unmatched


def main():
    if not KEY:
        raise SystemExit("Set OCM_KEY to an Open Charge Map read key.")
    with open(STATIONS_PATH, encoding="utf-8") as handle:
        previous_doc = json.load(handle)
    previous = previous_doc.get("stations") or []
    print(f"previous stations {len(previous)} trailer {sum(1 for s in previous if s.get('trailerFriendly'))}", flush=True)
    print("fetching operator names", flush=True)
    operators = fetch_operators()
    print(f"operators {len(operators)}", flush=True)
    print("fetching Open Charge Map", flush=True)
    pois = []
    for country in ("CA", "US"):
        pois.extend((p, country) for p in fetch_country(country))
    fresh = []
    for poi, country in pois:
        station = station_from_poi(poi, country, operators)
        if station:
            fresh.append(station)
    print(f"filtered DC stations {len(fresh)}", flush=True)
    fresh = dedupe(fresh)
    print(f"after dedupe {len(fresh)}", flush=True)
    kept = preserve_trailers(fresh, previous)
    print("trailer preserve", kept, flush=True)
    print("fetching supercharge.info", flush=True)
    sites = get_json(SCI_URL, timeout=180)
    before_ids = set(old_unmatched_superchargers(previous, sites))
    print(f"previously unmatched by the old rule {len(before_ids)}", flush=True)
    sci = apply_superchargers(fresh, sites)
    now_matched = []
    still = []
    added = set(sci["added_ids"])
    # A previously unmatched site is resolved when it was added or now sits on a station.
    resolved_on_station = set()
    for station in fresh:
        sid = station.get("trailerFriendlySciId")
        if sid in before_ids:
            resolved_on_station.add(sid)
    for sid in before_ids:
        if sid in added or sid in resolved_on_station:
            now_matched.append(sid)
        else:
            still.append(sid)
    sci_report = {k: v for k, v in sci.items() if k != "added_ids"}
    sci_report["previously_unmatched"] = len(before_ids)
    sci_report["previously_unmatched_now_resolved"] = len(now_matched)
    sci_report["previously_unmatched_still_open"] = still
    print("superchargers", sci_report, flush=True)
    for station in fresh:
        if not station.get("plugs"):
            station.pop("plugs", None)
        network = str(station.get("network") or "")
        if network.isdigit():
            station["network"] = operators.get(int(network), "Unknown")
    fresh.sort(key=lambda s: (s.get("country") or "", s.get("prov") or "", s.get("name") or ""))
    trailer = [s for s in fresh if s.get("trailerFriendly")]
    with_plugs = [s for s in fresh if s.get("plugs")]
    nacs = sum(1 for s in fresh if "NACS" in (s.get("plugs") or []))
    ccs = sum(1 for s in fresh if "CCS" in (s.get("plugs") or []))
    chademo = sum(1 for s in fresh if "CHAdeMO" in (s.get("plugs") or []))
    numeric = sum(1 for s in fresh if str(s.get("network") or "").isdigit())
    now = datetime.now(timezone.utc).isoformat()
    sources = {}
    for station in trailer:
        sources[station.get("trailerFriendlySource") or "unknown"] = sources.get(station.get("trailerFriendlySource") or "unknown", 0) + 1
    doc = {
        "meta": {
            "source": "Open Charge Map live API v3, public DC chargers 50 kW and above",
            "fetched": now[:10],
            "fetched_at": now,
            "filter": "public DC >=50kW in Canada and the United States",
            "deduped": True,
            "ocm_api": "https://api.openchargemap.io/v3/poi/ countrycode CA and US, levelid 3, minpowerkw 50, paged by id",
            "ocm_reference": "operator titles from /v3/referencedata so OperatorID is stored as a network name",
            "ocm_github_mirror": "openchargemap/ocm-export was still commit 8e3bedca (2026-04-22) and was not used",
            "api_key_stored": False,
            "supercharge_info": {
                "url": SCI_URL,
                "open_ca_us_trailer_sites": sci_report["open_ca_us_trailer"],
                "matched_to_stations": sci_report["matched_existing"],
                "added_because_unmatched": sci_report["added"],
                "previously_unmatched_recomputed": sci_report["previously_unmatched"],
                "previously_unmatched_now_resolved": sci_report["previously_unmatched_now_resolved"],
            },
            "trailer_preservation": kept,
            "notes": "Verified trailerFriendly flags from the previous file were copied by OCM id or a close coordinate fallback. Unmatched verified stations were appended. The API key is not stored in this file.",
        },
        "stats": {
            "stations": len(fresh),
            "with_plugs": len(with_plugs),
            "nacs": nacs,
            "ccs": ccs,
            "chademo": chademo,
            "numeric_network_names": numeric,
            "trailerFriendly": {
                "flagged": len(trailer),
                "by_source": sources,
                "by_country": {
                    "CA": sum(1 for s in trailer if s.get("country") == "CA"),
                    "US": sum(1 for s in trailer if s.get("country") == "US"),
                },
            },
            "by_country": {
                "CA": sum(1 for s in fresh if s.get("country") == "CA"),
                "US": sum(1 for s in fresh if s.get("country") == "US"),
            },
        },
        "stations": fresh,
    }
    with open(STATIONS_PATH, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    report_path = os.path.join(ROOT, "tools", "refresh-report.json")
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump({"meta": doc["meta"], "stats": doc["stats"]}, handle, indent=2)
        handle.write("\n")
    print(json.dumps(doc["stats"], indent=2), flush=True)


if __name__ == "__main__":
    main()
