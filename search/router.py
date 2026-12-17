"""Offline directions over the road network built by map\\build_routing.py (routing.npz).

A* search on travel time (driving: respects one-way streets; walking: any direction at 5 km/h), then the
route is turned into step-by-step directions from road names and the angle of each turn.
No traffic, closures or turn restrictions: drive times are estimates from road type.

Usage for testing:  python router.py 26.2708 50.6336 26.2357 50.5764   (Bahrain airport to Bab Al Bahrain)
"""
import heapq
import json
import math
import os
import sys
import threading
import time

import numpy as np

from common import SEARCH_DIR

NETWORK = os.path.join(SEARCH_DIR, "routing.npz")
NAMES = os.path.join(SEARCH_DIR, "routing_names.json")
WALK_SPEED = 5 / 3.6          # m/s
MAX_DRIVE_SPEED = 130 / 3.6   # m/s, keeps the A* estimate optimistic
SNAP_LIMIT = 3000             # metres: further than this from any road, no route
GRID = 100                    # 0.01 degree buckets for finding the nearest junction


def metres(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12_742_000 * math.asin(math.sqrt(a))


def bearing(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    y = math.sin((lon2 - lon1) * p) * math.cos(lat2 * p)
    x = math.cos(lat1 * p) * math.sin(lat2 * p) - math.sin(lat1 * p) * math.cos(lat2 * p) * math.cos((lon2 - lon1) * p)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class Router:
    def __init__(self):
        t = time.time()
        d = np.load(NETWORK)
        meta = json.load(open(NAMES, encoding="utf-8"))
        self.names, self.classes = meta["names"], meta["classes"]
        self.vlat, self.vlon = d["vlat"].astype(np.float64), d["vlon"].astype(np.float64)
        self.eu, self.ev = d["eu"], d["ev"]
        self.elen, self.etime = d["elen"], d["etime"]
        self.ename, self.eclass, flags = d["ename"], d["eclass"], d["eflags"]
        self.geo_start, self.geo_lat, self.geo_lon = d["geo_start"], d["geo_lat"], d["geo_lon"]
        n = len(self.vlat)
        self.lat_list, self.lon_list = self.vlat.tolist(), self.vlon.tolist()
        # Adjacency for each mode: (start offsets, target vertex, edge id, travelled backwards?).
        self.adj = {}
        for mode in ("drive", "walk"):
            fwd = np.ones(len(self.eu), bool) if mode == "walk" else flags >= 0
            back = np.ones(len(self.eu), bool) if mode == "walk" else flags <= 0
            src = np.concatenate([self.eu[fwd], self.ev[back]])
            dst = np.concatenate([self.ev[fwd], self.eu[back]])
            eid = np.concatenate([np.nonzero(fwd)[0], np.nonzero(back)[0]])
            rev = np.concatenate([np.zeros(fwd.sum(), bool), np.ones(back.sum(), bool)])
            order = np.argsort(src, kind="stable")
            start = np.searchsorted(src[order], np.arange(n + 1))
            self.adj[mode] = (start.tolist(), dst[order].tolist(), eid[order].tolist(), rev[order].tolist())
        self.time_list, self.len_list = self.etime.tolist(), self.elen.tolist()
        # Grid index of junctions for snapping a point to the road network.
        keys = (np.floor(self.vlat * GRID).astype(np.int64) * 100000 + np.floor(self.vlon * GRID).astype(np.int64))
        self.grid_order = np.argsort(keys, kind="stable")
        self.grid_keys = keys[self.grid_order]
        self.load_seconds = time.time() - t

    def nearest(self, lat, lon):
        """Closest junction to a point, looking in growing rings of grid cells."""
        ci, cj = math.floor(lat * GRID), math.floor(lon * GRID)
        best, best_d = None, float("inf")
        for ring in range(0, 30):
            for i in range(ci - ring, ci + ring + 1):
                for j in range(cj - ring, cj + ring + 1):
                    if max(abs(i - ci), abs(j - cj)) != ring:
                        continue
                    key = i * 100000 + j
                    lo, hi = np.searchsorted(self.grid_keys, [key, key + 1])
                    for v in self.grid_order[lo:hi]:
                        d = metres(lat, lon, self.lat_list[v], self.lon_list[v])
                        if d < best_d:
                            best, best_d = int(v), d
            # A junction in ring r is at least (r - 1) cells away, so stop once nothing closer can exist.
            if best is not None and best_d < (ring * 1000):
                break
        return best, best_d

    def search(self, a, b, mode):
        start, to, eid, rev = self.adj[mode]
        speed_cap = MAX_DRIVE_SPEED if mode == "drive" else WALK_SPEED
        glat, glon = self.lat_list[b], self.lon_list[b]
        lat, lon = self.lat_list, self.lon_list
        dist = {a: 0.0}
        prev = {}
        heap = [(metres(lat[a], lon[a], glat, glon) / speed_cap, 0.0, a)]
        done = set()
        while heap:
            _, g, u = heapq.heappop(heap)
            if u in done:
                continue
            if u == b:
                break
            done.add(u)
            for k in range(start[u], start[u + 1]):
                v, e = to[k], eid[k]
                step = self.time_list[e] if mode == "drive" else self.len_list[e] / WALK_SPEED
                ng = g + step
                if ng < dist.get(v, float("inf")):
                    dist[v] = ng
                    prev[v] = (u, e, rev[k])
                    heapq.heappush(heap, (ng + metres(lat[v], lon[v], glat, glon) / speed_cap, ng, v))
        if b not in dist:
            return None, len(done)
        path, v = [], b
        while v != a:
            u, e, r = prev[v]
            path.append((e, r))
            v = u
        path.reverse()
        return path, len(done)

    def edge_points(self, e, rev):
        s, t = self.geo_start[e], self.geo_start[e + 1]
        pts = list(zip(self.geo_lat[s:t].tolist(), self.geo_lon[s:t].tolist()))
        return pts[::-1] if rev else pts

    def road_label(self, e):
        name = self.names[self.ename[e]]
        if name and name != "roundabout":
            return name
        cls = self.classes[self.eclass[e]].replace("_link", "")
        return {"motorway": "the motorway", "trunk": "the highway", "primary": "a main road",
                "secondary": "a main road", "service": "a service road", "track": "a track",
                "residential": "a local street", "living_street": "a local street"}.get(cls, "an unnamed road")

    def directions(self, path, mode):
        """Group the route into stretches along one road, with the turn taken at the start of each."""
        groups = []
        for e, rev in path:
            pts = self.edge_points(e, rev)
            key = self.names[self.ename[e]] or f"_{self.eclass[e]}"
            if groups and groups[-1]["key"] == key:
                g = groups[-1]
                g["pts"].extend(pts[1:])
                g["len"] += self.len_list[e]
            else:
                groups.append({"key": key, "edge": e, "pts": list(pts), "len": self.len_list[e],
                               "roundabout": self.names[self.ename[e]] == "roundabout"})
        # Fold very short pieces (slip lanes, tiny unnamed links) into the stretch before them.
        merged = []
        for g in groups:
            if merged and g["len"] < 40 and not g["roundabout"]:
                merged[-1]["pts"].extend(g["pts"][1:])
                merged[-1]["len"] += g["len"]
            else:
                merged.append(g)
        steps = []
        for i, g in enumerate(merged):
            road = self.road_label(g["edge"])
            dist = g["len"]
            if i == 0:
                p0, p1 = g["pts"][0], g["pts"][min(len(g["pts"]) - 1, 3)]
                compass = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
                heading = compass[int((bearing(*p0, *p1) + 22.5) // 45) % 8]
                text = f"Head {heading} on {road}"
            elif g["roundabout"]:
                nxt = self.road_label(merged[i + 1]["edge"]) if i + 1 < len(merged) else "your destination"
                text = f"At the roundabout, take the exit towards {nxt}"
            else:
                before = merged[i - 1]["pts"]
                a1 = bearing(*before[max(0, len(before) - 3)], *before[-1])
                a2 = bearing(*g["pts"][0], *g["pts"][min(len(g["pts"]) - 1, 2)])
                turn = (a2 - a1 + 540) % 360 - 180
                if abs(turn) < 20:
                    verb = "Continue"
                elif abs(turn) < 50:
                    verb = "Keep right" if turn > 0 else "Keep left"
                elif abs(turn) < 140:
                    verb = "Turn right" if turn > 0 else "Turn left"
                else:
                    verb = "Make a sharp right" if turn > 0 else "Make a sharp left"
                text = f"{verb} onto {road}" if verb != "Continue" else f"Continue on {road}"
            # "Continue" onto a road with the same description adds nothing: extend the previous step instead
            # (common where roads have no names in the map data).
            if steps and text.startswith("Continue") and steps[-1]["road"] == road:
                steps[-1]["distance_m"] += round(dist)
                continue
            steps.append({"text": text, "road": road, "distance_m": round(dist), "at": g["pts"][0]})
        steps.append({"text": "Arrive at your destination", "road": "", "distance_m": 0,
                      "at": merged[-1]["pts"][-1] if merged else None})
        return steps

    def route(self, lat1, lon1, lat2, lon2, mode="drive"):
        t = time.time()
        a, da = self.nearest(lat1, lon1)
        b, db = self.nearest(lat2, lon2)
        if a is None or b is None or da > SNAP_LIMIT or db > SNAP_LIMIT:
            far = "start" if (a is None or da > SNAP_LIMIT) else "destination"
            return {"error": f"The {far} is more than {SNAP_LIMIT // 1000} km from any road in the offline map."}
        if a == b:
            return {"error": "Start and destination are at the same place on the road network."}
        path, explored = self.search(a, b, mode)
        if path is None:
            return {"error": "No route found on the offline roads (it may need a road the map does not include, "
                             "such as a desert track outside the detailed areas)."}
        coords = []
        for e, rev in path:
            pts = self.edge_points(e, rev)
            coords.extend(pts if not coords else pts[1:])
        length = sum(self.len_list[e] for e, _ in path)
        seconds = sum(self.time_list[e] for e, _ in path) if mode == "drive" else length / WALK_SPEED
        # Thin the line for the browser; the full detail is not needed to draw it.
        step = max(1, len(coords) // 4000)
        line = coords[::step] + ([coords[-1]] if coords and (len(coords) - 1) % step else [])
        return {"mode": mode, "distance_m": round(length + da + db), "duration_s": round(seconds + (da + db) / WALK_SPEED),
                "walk_to_road_m": [round(da), round(db)], "line": [[round(x, 5), round(y, 5)] for x, y in line],
                "steps": self.directions(path, mode), "search_ms": round((time.time() - t) * 1000),
                "explored": explored}


_router, _lock = None, threading.Lock()


def get_router():
    global _router
    with _lock:
        if _router is None and os.path.exists(NETWORK):
            _router = Router()
        return _router


if __name__ == "__main__":
    r = get_router()
    print(f"loaded in {r.load_seconds:.1f} s: {len(r.vlat)} junctions")
    a = [float(x) for x in sys.argv[1:5]] if len(sys.argv) >= 5 else [26.2708, 50.6336, 26.2357, 50.5764]
    res = r.route(*a, mode=sys.argv[5] if len(sys.argv) > 5 else "drive")
    if "error" in res:
        print(res["error"])
    else:
        print(f"{res['distance_m'] / 1000:.1f} km, {res['duration_s'] / 60:.0f} min, search {res['search_ms']} ms, "
              f"explored {res['explored']}")
        for s in res["steps"]:
            print(f"  {s['text']} ({s['distance_m']} m)")
