"""Airports and border crossings across the Gulf, from the Geofabrik file (gcc-states-latest.osm.pbf).

Writes gulf-extras-osm-gcc.json (Overpass-style JSON) for build_map.py. Only airports with an IATA or ICAO
code or a public/international role are kept, so private airstrips do not crowd the map.
Map data (c) OpenStreetMap contributors, ODbL.   Usage:  python extract_extras.py
"""
import json
import os

import osmium

HERE = os.path.dirname(os.path.abspath(__file__))
PBF = os.path.join(HERE, "gcc-states-latest.osm.pbf")
OUT = os.path.join(HERE, "gulf-extras-osm-gcc.json")
KEEP = ("name", "name:en", "name:ar", "aeroway", "barrier", "iata", "icao")


class Extras(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.elements = []

    def _wanted(self, tags):
        if tags.get("barrier") == "border_control":
            return True
        if tags.get("aeroway") == "aerodrome" and "name" in tags:
            return bool(tags.get("iata") or tags.get("icao") or
                        tags.get("aerodrome:type") in ("international", "public", "regional") or
                        tags.get("aerodrome") in ("international", "public", "regional"))
        return False

    def _add(self, obj, lat, lon):
        tags = {k: obj.tags[k] for k in KEEP if k in obj.tags}
        self.elements.append({"type": "node", "id": obj.id, "lat": lat, "lon": lon, "tags": tags})

    def node(self, n):
        if n.location.valid() and self._wanted(n.tags):
            self._add(n, n.location.lat, n.location.lon)

    def way(self, w):
        if not self._wanted(w.tags):
            return
        try:
            pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            return
        if pts:
            self._add(w, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

    def area(self, a):
        # Big airports (Hamad International) are mapped as multipolygon relations, not single ways.
        if a.from_way() or not self._wanted(a.tags):
            return
        pts = [(n.lat, n.lon) for ring in a.outer_rings() for n in ring if n.location.valid()]
        if pts:
            self._add(a, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


h = Extras()
h.apply_file(PBF, locations=True, idx="flex_mem")
with open(OUT, "w", encoding="utf-8") as f:
    json.dump({"elements": h.elements}, f, ensure_ascii=False)
airports = [e["tags"].get("name:en") or e["tags"].get("name") for e in h.elements if e["tags"].get("aeroway")]
print(f"{len(airports)} airports, {len(h.elements) - len(airports)} border crossings")
print("sample:", [a for a in airports if a and ("Hamad" in a or "Bahrain" in a or "King Fahd" in a or "Khalid" in a)][:6])
