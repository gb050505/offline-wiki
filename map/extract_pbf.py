"""Extract map regions from the Geofabrik Gulf states file (gcc-states-latest.osm.pbf) into the same JSON shape
the Overpass downloads use, so build_map.py can read either. Much faster and more reliable than asking the
public Overpass servers for large areas.

Writes: ksa-east-osm-gcc.json, riyadh-osm-gcc.json (every street), gulf-roads-osm-gcc.json and
gulf-places-osm-gcc.json (main roads, places and key services for all Gulf states).
Map data (c) OpenStreetMap contributors, ODbL.   Usage:  python extract_pbf.py
"""
import json
import os
import re
import time

import osmium

HERE = os.path.dirname(os.path.abspath(__file__))
PBF = os.path.join(HERE, "gcc-states-latest.osm.pbf")

DETAILED = {  # file prefix: (south, west, north, east)
    "ksa-east": (25.20, 49.30, 27.30, 50.30),
    "riyadh": (24.35, 46.30, 25.10, 47.20),
}
ALL_ROADS = re.compile(r"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|motorway_link|"
                       r"trunk_link|primary_link|secondary_link|service|track)$")
MAIN_ROADS = re.compile(r"^(motorway|trunk|primary|motorway_link|trunk_link)$")
DETAIL_POI = {"amenity": re.compile(r"^(hospital|clinic|doctors|pharmacy|police|fire_station|drinking_water|shelter|fuel)$"),
              "emergency": re.compile(r"^(assembly_point|ambulance_station)$"),
              "healthcare": re.compile(r"^(hospital|clinic|centre)$")}
MAIN_POI = {"amenity": re.compile(r"^(hospital|clinic|police|fire_station|fuel)$"),
            "emergency": re.compile(r"^ambulance_station$"),
            "healthcare": re.compile(r"^(hospital|clinic|centre)$")}
DETAIL_PLACE = re.compile(r"^(city|town|village|suburb|neighbourhood|island)$")
MAIN_PLACE = re.compile(r"^(city|town|village)$")
KEEP_TAGS = ("name", "name:en", "name:ar", "highway", "natural", "amenity", "emergency", "healthcare", "place",
             "phone", "contact:phone", "opening_hours")


def inside(lat, lon, box):
    s, w, n, e = box
    return s <= lat <= n and w <= lon <= e


def matches(tags, rules):
    return any(k in tags and rx.match(tags[k]) for k, rx in rules.items())


class Extract(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.out = {name: [] for name in list(DETAILED) + ["gulf-roads", "gulf-places"]}

    @staticmethod
    def _tags(obj):
        return {k: obj.tags[k] for k in KEEP_TAGS if k in obj.tags}

    def node(self, n):
        if not n.location.valid() or not ("place" in n.tags or "amenity" in n.tags or "emergency" in n.tags
                                          or "healthcare" in n.tags):
            return
        tags, lat, lon = self._tags(n), n.location.lat, n.location.lon
        el = {"type": "node", "id": n.id, "lat": lat, "lon": lon, "tags": tags}
        for name, box in DETAILED.items():
            if inside(lat, lon, box) and (DETAIL_PLACE.match(tags.get("place", "")) or matches(tags, DETAIL_POI)):
                self.out[name].append(el)
        if MAIN_PLACE.match(tags.get("place", "")) or matches(tags, MAIN_POI):
            self.out["gulf-places"].append(el)

    def way(self, w):
        tags = w.tags
        hw, nat = tags.get("highway", ""), tags.get("natural", "")
        is_road = bool(ALL_ROADS.match(hw)) or nat == "coastline"
        is_poi = matches(tags, DETAIL_POI)
        if not (is_road or is_poi):
            return
        try:
            pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            return
        if not pts:
            return
        t = self._tags(w)
        if is_road:
            geom = [{"lat": round(a, 6), "lon": round(b, 6)} for a, b in pts]
            el = {"type": "way", "id": w.id, "tags": t, "geometry": geom}
            for name, box in DETAILED.items():
                if any(inside(a, b, box) for a, b in pts):
                    self.out[name].append(el)
            if MAIN_ROADS.match(hw) or nat == "coastline":
                self.out["gulf-roads"].append(el)
        else:
            lat = sum(a for a, _ in pts) / len(pts)
            lon = sum(b for _, b in pts) / len(pts)
            el = {"type": "way", "id": w.id, "tags": t, "center": {"lat": lat, "lon": lon}}
            for name, box in DETAILED.items():
                if inside(lat, lon, box):
                    self.out[name].append(el)
            if matches(tags, MAIN_POI):
                self.out["gulf-places"].append(el)


def main():
    t = time.time()
    h = Extract()
    h.apply_file(PBF, locations=True, idx="flex_mem")
    for name, elements in h.out.items():
        path = os.path.join(HERE, f"{name}-osm-gcc.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"elements": elements}, f, ensure_ascii=False, separators=(",", ":"))
        print(f"{name}: {len(elements)} elements, {os.path.getsize(path) / 1e6:.1f} MB")
    print(f"done in {time.time() - t:.0f} s")


if __name__ == "__main__":
    main()
