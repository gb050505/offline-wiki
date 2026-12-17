"""Turn the OpenStreetMap downloads (fetch_map.ps1 for Bahrain and Qatar, extract_pbf.py for Saudi Arabia and
the Gulf) into the compact layers the Map tab draws:
search\\static\\map\\<region>.json plus regions.json, the list the app reads.

Detailed regions (Bahrain, Qatar, Saudi Eastern Province) keep every street. Saudi Arabia nationwide keeps
main roads, places and key services. The app loads each region only when the map shows it.
Map data (c) OpenStreetMap contributors, available under the Open Database Licence (ODbL).
Usage:  python build_map.py
"""
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(os.path.dirname(HERE), "search", "static", "map")

# id, name, source files, bounds [[south, west], [north, east]], detailed?
REGIONS = [
    ("bahrain", "Bahrain", ["bahrain-osm.json"], [[25.50, 50.30], [26.40, 50.90]], True),
    ("qatar", "Qatar", ["qatar-osm.json"], [[24.45, 50.70], [26.25, 51.70]], True),
    ("ksa-east", "Saudi Eastern Province", ["ksa-east-osm-*.json"], [[25.20, 49.30], [27.30, 50.30]], True),
    ("riyadh", "Riyadh", ["riyadh-osm-*.json"], [[24.35, 46.30], [25.10, 47.20]], True),
    # From the Geofabrik Gulf states extract (extract_pbf.py): Saudi Arabia, UAE, Kuwait and Oman as well.
    ("gulf", "Saudi Arabia and the Gulf (main roads and services)",
     ["gulf-roads-osm-*.json", "gulf-places-osm-*.json", "gulf-extras-osm-*.json"],
     [[16.0, 34.0], [32.5, 60.0]], False),
]

ROAD_CLASS = {
    "motorway": "major", "trunk": "major", "primary": "major", "motorway_link": "major", "trunk_link": "major",
    "primary_link": "major", "secondary": "medium", "tertiary": "medium", "secondary_link": "medium",
    "unclassified": "minor", "residential": "minor", "service": "minor", "track": "minor",
}
POI_KIND = [  # (tag, value, kind shown in the app); first match wins
    ("amenity", "hospital", "hospital"), ("healthcare", "hospital", "hospital"),
    ("amenity", "clinic", "clinic"), ("amenity", "doctors", "clinic"), ("healthcare", "clinic", "clinic"),
    ("healthcare", "centre", "clinic"), ("amenity", "pharmacy", "pharmacy"),
    ("emergency", "ambulance_station", "ambulance"), ("amenity", "fire_station", "fire station"),
    ("amenity", "police", "police"), ("amenity", "drinking_water", "drinking water"),
    ("amenity", "shelter", "shelter"), ("emergency", "assembly_point", "assembly point"), ("amenity", "fuel", "fuel"),
    ("aeroway", "aerodrome", "airport"), ("barrier", "border_control", "border crossing"),
]
# Shown everywhere, including inside the detailed areas (they only come from the Gulf-wide file).
GULF_WIDE_KINDS = {"airport", "border crossing"}


def inside(lon, lat, bounds):
    (s, w), (n, e) = bounds
    return s <= lat <= n and w <= lon <= e


def build(region, seen, detailed_areas):
    rid, name, sources, bounds, detailed = region
    digits = 5 if detailed else 4  # about 1 m for streets, about 10 m for national roads

    def r(x):
        return round(x, digits)

    def line(el):
        return [[r(p["lon"]), r(p["lat"])] for p in el.get("geometry", []) if p]

    def center(el):
        if el["type"] == "node":
            return r(el["lon"]), r(el["lat"])
        c = el.get("center")
        if c:
            return r(c["lon"]), r(c["lat"])
        b = el.get("bounds")
        if b:
            return r((b["minlon"] + b["maxlon"]) / 2), r((b["minlat"] + b["maxlat"]) / 2)
        pts = line(el)
        return (pts[0][0], pts[0][1]) if pts else None

    roads = {"major": [], "medium": [], "minor": []}
    coast, pois, places = [], [], []
    seen_ways = set()  # a road crossing a tile edge comes back from both tiles
    for path in [p for src in sources for p in sorted(glob.glob(os.path.join(HERE, src)))]:
        for el in json.load(open(path, encoding="utf-8"))["elements"]:
            if el["type"] == "way":
                if el["id"] in seen_ways:
                    continue
                seen_ways.add(el["id"])
            tags = el.get("tags", {})
            label = tags.get("name:en") or tags.get("name") or ""
            label_ar = tags.get("name:ar", "")
            if el["type"] == "way" and tags.get("highway") in ROAD_CLASS:
                pts = line(el)
                if len(pts) >= 2:
                    cls = ROAD_CLASS[tags["highway"]]
                    roads[cls].append([label if cls != "minor" else "", pts])
                continue
            if el["type"] == "way" and tags.get("natural") == "coastline":
                pts = line(el)
                if len(pts) >= 2:
                    coast.append(pts)
                continue
            c = center(el)
            if not c:
                continue
            kind = next((k for t, v, k in POI_KIND if tags.get(t) == v), None)
            # The national layer leaves detailed areas to their own, richer files.
            if not detailed and kind not in GULF_WIDE_KINDS and any(inside(c[0], c[1], b) for b in detailed_areas):
                continue
            if tags.get("place"):
                if el["type"] == "node":
                    places.append([label, label_ar, tags["place"], c[0], c[1]])
                continue
            if not kind:
                continue
            # The same hospital is often mapped twice (a point and a building outline), and regions overlap at
            # their edges: keep one per name within about 500 m.
            near = seen.setdefault((kind, label.lower()), []) if label else []
            if any(abs(c[0] - x) < 0.005 and abs(c[1] - y) < 0.005 for x, y in near):
                continue
            near.append(c)
            pois.append([kind, label, label_ar, c[0], c[1], tags.get("phone") or tags.get("contact:phone") or "",
                         tags.get("opening_hours", "")])
    out = {"id": rid, "name": name, "bounds": bounds, "detailed": detailed,
           "attribution": "Map data (c) OpenStreetMap contributors, ODbL",
           "roads": roads, "coast": coast, "pois": pois, "places": places}
    path = os.path.join(OUT_DIR, f"{rid}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    size = os.path.getsize(path) / 1e6
    print(f"{name}: roads {', '.join(f'{k} {len(v)}' for k, v in roads.items())}; coastline {len(coast)}; "
          f"places {len(places)}; services {len(pois)}; {size:.1f} MB")
    return {"id": rid, "name": name, "file": f"{rid}.json", "bounds": bounds, "detailed": detailed,
            "mb": round(size, 1), "services": len(pois)}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    seen, index = {}, []
    detailed_areas = [r[3] for r in REGIONS if r[4]]
    for region in REGIONS:
        if any(glob.glob(os.path.join(HERE, s)) for s in region[2]):
            index.append(build(region, seen, detailed_areas))
    with open(os.path.join(OUT_DIR, "regions.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    old = os.path.join(OUT_DIR, "bahrain-old.json")
    if os.path.exists(old):
        os.remove(old)


if __name__ == "__main__":
    main()
