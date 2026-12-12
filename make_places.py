#!/usr/bin/env python3
"""Maakt Drivr-plaatstegels uit OpenStreetMap: waarschuwingen (flitsers, trajectcontroles, overwegen,
scholen) en minimap-iconen (tankstations, laadpalen, parkeren, wasstraten, eten).

Gebruik:
    python3 make_places.py region parts/nl nl file.pbf [meer.pbf ...]   # tegels van één regio
    python3 make_places.py merge site regions.json parts                # regio's samenvoegen
    python3 make_places.py --selftest

Tegel site/10/{x}/{y}.json (zoom 10, ongeveer 40 x 40 km):
    {"v":1,
     "h":[[soort, lat, lon, richting, limiet], ...]   soort: cam (flitser), red (roodlicht), lev (overweg), sch (school)
                                                       richting in graden of -1 (onbekend), limiet km/u of 0
     "s":[[lat1, lon1, lat2, lon2, limiet], ...]       trajectcontroles (begin, einde)
     "z":[[lat, lon, straal_m], ...]                    gevarenzones (landen waar exacte flitsers niet mogen)
     "p":[[categorie, lat, lon, "naam", vlag], ...]    fuel, ev, park, wash, food; vlag 1 = snelladen, 2 = drive-thru}
Coördinaten als gehele getallen in 1e-5 graad.
Wetgeving: rules.json bepaalt per regio of flitsers erin mogen, als zone, of helemaal niet.
Data: © OpenStreetMap-bijdragers, ODbL.
"""
import hashlib
import json
import math
import os
import re
import sys
from collections import defaultdict

ZOOM = 10
SCALE = 100_000

CARDINAL = {"N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5, "SE": 135, "SSE": 157.5,
            "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5, "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5}


def tile_of(lat, lon, z=ZOOM):
    n = 1 << z
    x = int(math.floor((lon + 180) / 360 * n))
    y = int(math.floor((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n))
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def q(v):
    return round(v * SCALE)


def direction(tags):
    """Rijrichting die de flitser meet, in graden; -1 als onbekend (forward/backward hangt van de weg af)."""
    raw = (tags.get("direction") or tags.get("camera:direction") or "").strip().upper()
    if not raw:
        return -1
    raw = raw.split(";")[0].strip()
    if raw in CARDINAL:
        return CARDINAL[raw]
    try:
        d = float(raw)
        return round(d % 360)
    except ValueError:
        return -1


def speed(raw):
    """km/u uit een maxspeed-waarde, 0 als onbekend."""
    raw = (raw or "").split(";")[0].strip().lower()
    digits = "".join(c for c in raw if c.isdigit() or c == ".")
    try:
        n = float(digits)
    except ValueError:
        return 0
    if not 0 < n < 200:
        return 0
    return round(n * 1.609344) if "mph" in raw else round(n)


def kw(raw):
    """Hoogste vermogen in kW uit iets als '50 kW;22 kW' of '150000 W'."""
    best = 0.0
    for part in (raw or "").split(";"):
        m = re.search(r"([\d.]+)\s*(kw|w)?", part.strip().lower())
        if not m:
            continue
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        if m.group(2) == "w" or v > 1000:
            v /= 1000
        best = max(best, v)
    return best


def poi(tags, area_m2=0.0):
    """Minimap-categorie en vlag, of None."""
    a = tags.get("amenity")
    if a == "fuel":
        return "fuel", 0
    if a == "charging_station":
        fast = any(kw(v) >= 50 for k, v in tags.items() if k.startswith("socket:") and k.endswith(":output"))
        fast = fast or kw(tags.get("charging_station:output", "")) >= 50 or tags.get("fast") == "yes"
        return "ev", 1 if fast else 0
    if a == "parking":
        if tags.get("access") in ("private", "no", "customers") and tags.get("park_ride") not in ("yes", "bus", "train"):
            return None
        kind = tags.get("parking", "")
        try:
            cap = int(tags.get("capacity", "0"))
        except ValueError:
            cap = 0
        if kind in ("multi-storey", "underground") or tags.get("park_ride", "no") != "no" or cap >= 50 or area_m2 >= 2000:
            return "park", 0
        return None
    if a == "car_wash":
        return "wash", 0
    if a == "fast_food":
        return "food", 2 if tags.get("drive_through") == "yes" else 0
    return None


def area_and_center(pts):
    """Oppervlak (m²) en middelpunt van een gesloten lijn."""
    lat0 = sum(p[0] for p in pts) / len(pts)
    lon0 = sum(p[1] for p in pts) / len(pts)
    k = math.cos(math.radians(lat0))
    xy = [((lo - lon0) * 111_320 * k, (la - lat0) * 110_574) for la, lo in pts]
    a = 0.0
    for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1]):
        a += x1 * y2 - x2 * y1
    return abs(a) / 2, (lat0, lon0)


def country(region_id):
    return "us" if region_id.startswith("us-") else region_id


def camera_mode(region_id, rules):
    c = country(region_id)
    if region_id in rules["cameras"] or c in rules["cameras"]:
        return "exact"
    if region_id in rules["zones"] or c in rules["zones"]:
        return "zone"
    return "none"


def fuzz_zone(lat, lon, radius):
    """Gevarenzone: middelpunt vast maar verschoven (tot de halve straal), zodat de flitser niet te vinden is."""
    h = hashlib.sha256(f"{lat:.4f},{lon:.4f}".encode()).digest()
    ang = h[0] / 255 * 2 * math.pi
    dist = (0.2 + 0.3 * h[1] / 255) * radius
    return (lat + math.cos(ang) * dist / 110_574,
            lon + math.sin(ang) * dist / (111_320 * math.cos(math.radians(lat))))


class Collector:
    def __init__(self):
        self.nodes = {}          # id -> (lat, lon) voor leden van relaties
        self.want = set()        # node-id's die we voor relaties nodig hebben
        self.cams = []           # (soort, lat, lon, richting, limiet)
        self.points = []         # (soort, lat, lon) overwegen en scholen
        self.pois = []           # (cat, lat, lon, naam, vlag)
        self.rels = []           # (enforcement, tags, [(rol, type, ref)])
        self.way_first = {}      # way-id -> eerste punt (voor relaties met wegen als begin/einde)
        self.want_ways = set()


def scan(pbfs):
    import osmium

    col = Collector()

    # Ronde 1: relaties (welke leden zijn nodig)
    class Rels(osmium.SimpleHandler):
        def relation(self, r):
            e = r.tags.get("enforcement")
            if e not in ("maxspeed", "average_speed", "traffic_signals", "mindistance"):
                return
            if e == "mindistance":
                return
            members = [(m.role, m.type, m.ref) for m in r.members]
            col.rels.append((e, dict(r.tags), members))
            for role, t, ref in members:
                if t == "n":
                    col.want.add(ref)
                elif t == "w":
                    col.want_ways.add(ref)

    # Ronde 2: knopen en wegen
    class Main(osmium.SimpleHandler):
        def node(self, n):
            if n.id in col.want:
                col.nodes[n.id] = (n.location.lat, n.location.lon)
            t = n.tags
            if not t:
                return
            lat, lon = n.location.lat, n.location.lon
            if t.get("highway") == "speed_camera":
                col.cams.append(("cam", lat, lon, direction(t), speed(t.get("maxspeed"))))
            if t.get("railway") == "level_crossing":
                col.points.append(("lev", lat, lon))
            if t.get("amenity") in ("school", "kindergarten") or t.get("hazard") == "school_zone":
                col.points.append(("sch", lat, lon))
            p = poi({tg.k: tg.v for tg in t}) if t.get("amenity") else None
            if p:
                col.pois.append((p[0], lat, lon, t.get("name") or t.get("brand") or "", p[1]))

        def way(self, w):
            t = w.tags
            need = w.id in col.want_ways
            school = t.get("amenity") in ("school", "kindergarten")
            amen = t.get("amenity") in ("fuel", "charging_station", "parking", "car_wash", "fast_food")
            if not (need or school or amen):
                return
            try:
                pts = [(n.location.lat, n.location.lon) for n in w.nodes if n.location.valid()]
            except osmium.InvalidLocationError:
                return
            if not pts:
                return
            if need:
                col.way_first[w.id] = pts[0]
            if school or amen:
                area, c = area_and_center(pts) if len(pts) >= 3 else (0.0, pts[0])
                if school:
                    col.points.append(("sch", c[0], c[1]))
                p = poi(dict(t), area)
                if p:
                    col.pois.append((p[0], c[0], c[1], t.get("name") or t.get("brand") or "", p[1]))

    for pbf in pbfs:
        Rels().apply_file(pbf)
        Main().apply_file(pbf, locations=True, idx="flex_mem")
    return col


def member_point(col, members, roles):
    for role, t, ref in members:
        if role in roles:
            if t == "n" and ref in col.nodes:
                return col.nodes[ref]
            if t == "w" and ref in col.way_first:
                return col.way_first[ref]
    return None


def meters(a, b):
    k = math.cos(math.radians(a[0]))
    return math.hypot((a[1] - b[1]) * 111_320 * k, (a[0] - b[0]) * 110_574)


def build_region(out, region_id, pbfs, rules):
    col = scan(pbfs)
    mode = camera_mode(region_id, rules)
    tiles = defaultdict(lambda: {"h": set(), "s": set(), "z": set(), "p": set()})

    def put(kind, lat, lon, row):
        tiles[tile_of(lat, lon)][kind].add(json.dumps(row, ensure_ascii=False, separators=(",", ":")))

    cams = list(col.cams)
    sections = []
    for e, tags, members in col.rels:
        lim = speed(tags.get("maxspeed"))
        if e == "average_speed":
            a = member_point(col, members, ("from",))
            b = member_point(col, members, ("to",))
            if a and b and 200 < meters(a, b) < 100_000:
                sections.append((a, b, lim))
        else:
            dev = member_point(col, members, ("device",)) or member_point(col, members, ("from",))
            if dev:
                kind = "red" if e == "traffic_signals" else "cam"
                d = direction(tags)
                # Zelfde flitser als losse knoop: niet dubbel
                if not any(meters(dev, (c[1], c[2])) < 30 for c in cams):
                    cams.append((kind, dev[0], dev[1], d, lim))

    stats = {"flitsers": 0, "trajecten": 0, "zones": 0, "overwegen": 0, "scholen": 0, "poi": 0, "modus": mode}
    if mode == "exact":
        for kind, lat, lon, d, lim in cams:
            put("h", lat, lon, [kind, q(lat), q(lon), d, lim])
            stats["flitsers"] += 1
        for a, b, lim in sections:
            put("s", a[0], a[1], [q(a[0]), q(a[1]), q(b[0]), q(b[1]), lim])
            if tile_of(*b) != tile_of(*a):
                put("s", b[0], b[1], [q(a[0]), q(a[1]), q(b[0]), q(b[1]), lim])
            stats["trajecten"] += 1
    elif mode == "zone":
        r = rules.get("zone_radius_m", 2000)
        seen = []
        for _, lat, lon, _, _ in cams + [("s", a[0], a[1], 0, 0) for a, _, _ in sections]:
            c = fuzz_zone(lat, lon, r)
            if any(meters(c, s) < r for s in seen):
                continue
            seen.append(c)
            put("z", c[0], c[1], [q(c[0]), q(c[1]), r])
            stats["zones"] += 1
    for kind, lat, lon in col.points:
        put("h", lat, lon, [kind, q(lat), q(lon), -1, 0])
        stats["overwegen" if kind == "lev" else "scholen"] += 1
    for cat, lat, lon, name, flag in col.pois:
        put("p", lat, lon, [cat, q(lat), q(lon), name[:40], flag])
        stats["poi"] += 1

    for (x, y), t in tiles.items():
        d = os.path.join(out, str(ZOOM), str(x))
        os.makedirs(d, exist_ok=True)
        write_tile(os.path.join(d, f"{y}.json"), t)
    with open(os.path.join(out, "stats.json"), "w") as f:
        json.dump(stats, f)
    print(region_id, len(tiles), "tegels", stats, flush=True)


def write_tile(path, t):
    parts = ['"v":1']
    for k in ("h", "s", "z", "p"):
        if t[k]:
            parts.append(f'"{k}":[' + ",".join(sorted(t[k])) + "]")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{" + ",".join(parts) + "}")


def read_tile(path):
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    return {k: {json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in j.get(k, [])} for k in ("h", "s", "z", "p")}


def merge(site, regions_path, parts):
    from datetime import date

    cfg = json.load(open(regions_path, encoding="utf-8"))
    users = defaultdict(list)
    stats = {}
    for r in cfg["regions"]:
        root = os.path.join(parts, r["id"], str(ZOOM))
        if not os.path.isdir(root):
            continue
        st = os.path.join(parts, r["id"], "stats.json")
        if os.path.exists(st):
            stats[r["id"]] = json.load(open(st))
        for x in os.listdir(root):
            for fn in os.listdir(os.path.join(root, x)):
                users[f"{ZOOM}/{x}/{fn[:-5]}"].append(r["id"])
    for p, ids in users.items():
        dst = os.path.join(site, p + ".json")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if len(ids) == 1:
            os.replace(os.path.join(parts, ids[0], p + ".json"), dst)
        else:
            t = {"h": set(), "s": set(), "z": set(), "p": set()}
            for i in ids:
                for k, v in read_tile(os.path.join(parts, i, p + ".json")).items():
                    t[k] |= v
            write_tile(dst, t)
    meta = {"v": 1, "zoom": ZOOM, "datum": date.today().isoformat(), "tegels": len(users),
            "regios": stats, "licentie": "© OpenStreetMap-bijdragers, ODbL"}
    with open(os.path.join(site, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: v for k, v in meta.items() if k != "regios"}))


def selftest():
    assert tile_of(52.3731, 4.8922) == (525, 336), tile_of(52.3731, 4.8922)
    assert direction({"direction": "NE"}) == 45
    assert direction({"direction": "270"}) == 270
    assert direction({"direction": "forward"}) == -1
    assert direction({}) == -1
    assert speed("100") == 100 and speed("30 mph") == 48 and speed("") == 0
    assert kw("150 kW") == 150 and kw("22000 W") == 22 and kw("50;11") == 50
    assert poi({"amenity": "fuel"}) == ("fuel", 0)
    assert poi({"amenity": "charging_station", "socket:type2_combo:output": "150 kW"}) == ("ev", 1)
    assert poi({"amenity": "charging_station", "socket:type2:output": "11 kW"}) == ("ev", 0)
    assert poi({"amenity": "parking"}) is None
    assert poi({"amenity": "parking", "parking": "multi-storey"}) == ("park", 0)
    assert poi({"amenity": "parking"}, area_m2=3000) == ("park", 0)
    assert poi({"amenity": "parking", "access": "private", "parking": "underground"}) is None
    assert poi({"amenity": "fast_food", "drive_through": "yes"}) == ("food", 2)
    rules = {"cameras": ["nl", "us"], "zones": ["fr"]}
    assert camera_mode("nl", rules) == "exact" and camera_mode("us-ca", rules) == "exact"
    assert camera_mode("fr", rules) == "zone" and camera_mode("de", rules) == "none"
    c = fuzz_zone(48.0, 2.0, 2000)
    assert 300 < meters(c, (48.0, 2.0)) < 1100, meters(c, (48.0, 2.0))
    a, _ = area_and_center([(52.0, 4.0), (52.0, 4.001), (52.001, 4.001), (52.001, 4.0)])
    assert 7000 < a < 8000, a
    print("selftest ok")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        selftest()
    elif len(sys.argv) >= 5 and sys.argv[1] == "region":
        here = os.path.dirname(os.path.abspath(__file__))
        rules = json.load(open(os.path.join(here, "rules.json"), encoding="utf-8"))
        build_region(sys.argv[2], sys.argv[3], sys.argv[4:], rules)
    elif len(sys.argv) == 5 and sys.argv[1] == "merge":
        merge(*sys.argv[2:5])
    else:
        print(__doc__)
        sys.exit(1)
