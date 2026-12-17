"""Build the offline road network for directions from the Geofabrik Gulf file (gcc-states-latest.osm.pbf).

Every street in the detailed areas (Bahrain, Qatar, Riyadh, Saudi Eastern Province) plus main roads across
the Gulf (motorway to secondary), joined at the real OpenStreetMap junctions, so a route can run from a
Manama side street over the causeway to a Riyadh address. One-way streets and roundabouts are kept.

Writes search\\static\\..\\routing.npz (next to the search app) and routing_names.json.
Map data (c) OpenStreetMap contributors, ODbL.   Usage:  python build_routing.py
"""
import json
import math
import os
import time

import numpy as np
import osmium

HERE = os.path.dirname(os.path.abspath(__file__))
PBF = os.path.join(HERE, "gcc-states-latest.osm.pbf")
OUT = os.path.join(os.path.dirname(HERE), "search", "routing.npz")
NAMES = os.path.join(os.path.dirname(HERE), "search", "routing_names.json")

DETAILED = [(25.50, 50.30, 26.40, 50.90), (24.45, 50.70, 26.25, 51.70),   # Bahrain, Qatar
            (24.35, 46.30, 25.10, 47.20), (25.20, 49.30, 27.30, 50.30)]   # Riyadh, Eastern Province
# Typical driving speeds (km/h) when the road has no usable maxspeed.
SPEED = {"motorway": 110, "trunk": 90, "primary": 70, "secondary": 55, "tertiary": 45, "motorway_link": 60,
         "trunk_link": 50, "primary_link": 45, "secondary_link": 40, "tertiary_link": 35, "unclassified": 35,
         "residential": 25, "living_street": 15, "service": 15, "track": 20}
NATIONAL = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link",
            "secondary_link"}
CLASS_ID = {k: i for i, k in enumerate(SPEED)}


def in_detailed(lat, lon):
    return any(s <= lat <= n and w <= lon <= e for s, w, n, e in DETAILED)


def metres(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12_742_000 * math.asin(math.sqrt(a))


class Roads(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.ways = []  # (class, oneway, speed, name, [node ids], [(lat, lon)])

    def way(self, w):
        hw = w.tags.get("highway", "")
        if hw not in SPEED or w.tags.get("access") in ("private", "no") or w.tags.get("area") == "yes":
            return
        try:
            nodes = [(nd.ref, nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            return
        if len(nodes) < 2:
            return
        if hw not in NATIONAL and not any(in_detailed(lat, lon) for _, lat, lon in nodes):
            return
        ow = w.tags.get("oneway", "")
        oneway = 1 if ow in ("yes", "1", "true") or w.tags.get("junction") in ("roundabout", "circular") \
            or hw in ("motorway",) and ow != "no" else -1 if ow == "-1" else 0
        speed = SPEED[hw]
        try:
            ms = float(w.tags.get("maxspeed", "").split()[0])
            if 10 <= ms <= 140:
                speed = min(ms * 0.9, speed * 1.3)  # drive a little under the limit
        except (ValueError, IndexError):
            pass
        name = w.tags.get("name:en") or w.tags.get("name") or w.tags.get("ref") or ""
        if w.tags.get("junction") in ("roundabout", "circular"):
            name = "roundabout"
        self.ways.append((CLASS_ID[hw], oneway, speed, name, [n[0] for n in nodes], [(n[1], n[2]) for n in nodes]))


def main():
    t = time.time()
    h = Roads()
    h.apply_file(PBF, locations=True, idx="flex_mem")
    print(f"read {len(h.ways)} roads in {time.time() - t:.0f} s")

    # Junctions: nodes used by more than one road, plus road ends. Only these become graph vertices.
    use = {}
    for *_, ids, _ in h.ways:
        for i, n in enumerate(ids):
            use[n] = use.get(n, 0) + (2 if i in (0, len(ids) - 1) else 1)
    vid, vlat, vlon = {}, [], []

    def vertex(n, lat, lon):
        if n not in vid:
            vid[n] = len(vlat)
            vlat.append(lat)
            vlon.append(lon)
        return vid[n]

    names, name_id = [], {}
    eu, ev, elen, etime, eflags, ename, eclass, geo_start, geo = [], [], [], [], [], [], [], [], []
    for cls, oneway, speed, name, ids, pts in h.ways:
        nid = name_id.setdefault(name, len(names))
        if nid == len(names):
            names.append(name)
        start = 0
        for i in range(1, len(ids)):
            if use[ids[i]] < 2 and i != len(ids) - 1:
                continue
            seg = pts[start:i + 1]
            length = sum(metres(*seg[k], *seg[k + 1]) for k in range(len(seg) - 1))
            eu.append(vertex(ids[start], *pts[start]))
            ev.append(vertex(ids[i], *pts[i]))
            elen.append(length)
            etime.append(length / (speed / 3.6))
            eflags.append(oneway)
            ename.append(nid)
            eclass.append(cls)
            geo_start.append(len(geo))
            geo.extend(seg)
            start = i
    geo_start.append(len(geo))
    g = np.asarray(geo, dtype=np.float32)
    np.savez_compressed(
        OUT, vlat=np.asarray(vlat, np.float32), vlon=np.asarray(vlon, np.float32),
        eu=np.asarray(eu, np.int32), ev=np.asarray(ev, np.int32), elen=np.asarray(elen, np.float32),
        etime=np.asarray(etime, np.float32), eflags=np.asarray(eflags, np.int8), ename=np.asarray(ename, np.int32),
        eclass=np.asarray(eclass, np.int8), geo_start=np.asarray(geo_start, np.int64), geo_lat=g[:, 0], geo_lon=g[:, 1])
    with open(NAMES, "w", encoding="utf-8") as f:
        json.dump({"names": names, "classes": list(SPEED)}, f, ensure_ascii=False)
    print(f"{len(vlat)} junctions, {len(eu)} road segments, {len(geo)} points; "
          f"{os.path.getsize(OUT) / 1e6:.0f} MB; {time.time() - t:.0f} s total")


if __name__ == "__main__":
    main()
