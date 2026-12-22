#!/usr/bin/env python3
"""Schoolvakanties en feestdagen naar holidays.json, voor de schoolwaarschuwingen in Drivr.

Bron: OpenHolidays API (openholidaysapi.org), gratis en zonder sleutel.
Per land: "all" = dagen waarop alle provincies of deelstaten vrij zijn, "by" = eigen dagen per provincie of deelstaat
(op naam in kleine letters, in alle talen die de bron kent, en op de korte code).

make_holidays.py site/holidays.json
"""
import datetime as dt
import json
import sys
import time
import urllib.request

API = "https://openholidaysapi.org/"
LANDEN = "AD AL AT BE BG CH CZ DE EE ES FR HR HU IE IT LI LT LU LV MC MT NL PL PT RO RS SE SI SK".split()

BELGIE = {
    "BE-NL": ["vlaanderen", "vlaams gewest", "flanders", "flemish region", "flandre", "région flamande", "flandern", "flämische region", "vlg"],
    "BE-FR": ["wallonië", "waals gewest", "wallonia", "walloon region", "wallonie", "région wallonne", "wallonien", "wallonische region", "wal"],
}


def get(path):
    for poging in range(4):
        try:
            req = urllib.request.Request(API + path, headers={"Accept": "application/json", "User-Agent": "drivr-places"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:
            if poging == 3:
                raise
            print("opnieuw:", path, e, file=sys.stderr)
            time.sleep(5 * (poging + 1))


def leaves(node):
    kids = node.get("children") or []
    return [x for k in kids for x in leaves(k)] if kids else [node["code"]]


def every(node):
    return [node["code"]] + [x for k in node.get("children") or [] for x in every(k)]


def periods(days):
    out = []
    for d in sorted(days):
        if out and (d - out[-1][1]).days == 1:
            out[-1][1] = d
        else:
            out.append([d, d])
    return [[a.isoformat(), b.isoformat()] for a, b in out]


def land(code, start, end):
    q = f"countryIsoCode={code}&validFrom={start}&validTo={end}"
    subs = get(f"Subdivisions?countryIsoCode={code}") or []
    rows = get("SchoolHolidays?" + q) + get("PublicHolidays?" + q)
    groups = {}
    for s in subs:
        for g in s.get("groups") or []:
            groups.setdefault(g["code"], set()).add(s["code"])
    # Eén dag vrij in een provincie: de provincie zelf staat genoemd, of het grootste deel van de gemeenten erin
    per = {s["code"]: set() for s in subs}
    whole = set()
    # Bij "Midden en Noord" samen noemt de bron alleen de gemeenten van één regio. De gemeenten per regio
    # halen we daarom uit de rijen met precies één regio (de zomervakantie).
    gemeenten = {}
    for r in rows:
        g = [x["code"] for x in r.get("groups") or []]
        if len(g) == 1:
            gemeenten.setdefault(g[0], set()).update(x["code"] for x in r.get("subdivisions") or [])
    for r in rows:
        a, b = dt.date.fromisoformat(r["startDate"]), dt.date.fromisoformat(r["endDate"])
        if r.get("temporalScope", "FullDay") != "FullDay" or (b - a).days > 120:
            continue
        # Fout in de bron (gezien: voorjaarsvakantie Zuid tot 21 maart in plaats van 21 februari).
        # Buiten de zomer is geen Nederlandse vakantie langer dan 16 dagen: dan alleen de eerste 9 dagen.
        if code == "NL" and (b - a).days > 16 and a.month not in (6, 7, 8):
            print(f"::warning::NL: {a} t/m {b} is te lang, ingekort", file=sys.stderr)
            b = a + dt.timedelta(8)
        days = {a + dt.timedelta(n) for n in range((b - a).days + 1)}
        named = {x["code"] for x in r.get("subdivisions") or []}
        gr = {x["code"] for x in r.get("groups") or []}
        if len(gr) > 1:
            for g in gr:
                named |= gemeenten.get(g, set())
        if r.get("nationwide") or (not named and not gr):
            whole |= days
            continue
        for s in subs:
            c = s["code"]
            lv = leaves(s)
            if lv != [c] and any(x in named for x in lv):
                # Provincie verdeeld over regio's: alleen vrij als het grootste deel van de gemeenten vrij is
                free = sum(x in named for x in lv) * 2 > len(lv)
            else:
                free = c in named or any(c in groups.get(g, ()) for g in gr)
            if free:
                per[c] |= days
    for c in per:
        per[c] |= whole
    everywhere = set.intersection(*per.values()) if per else whole
    by = {}
    for s in subs:
        p = periods(per[s["code"]])
        names = {n["text"].lower() for n in s.get("name") or []} | {s["shortName"].lower()}
        for n in names:
            by[n] = p
    # België kent geen provincies in de bron, alleen taalgemeenschappen
    if code == "BE":
        for g, names in BELGIE.items():
            days = set(whole)
            for r in rows:
                if g in {x["code"] for x in r.get("groups") or []}:
                    a, b = dt.date.fromisoformat(r["startDate"]), dt.date.fromisoformat(r["endDate"])
                    days |= {a + dt.timedelta(n) for n in range((b - a).days + 1)}
            for n in names:
                by[n] = periods(days)
    return {"all": periods(everywhere), "by": by}


def main(out):
    today = dt.date.today()
    start, end = today - dt.timedelta(7), today + dt.timedelta(400)
    landen = {}
    for c in LANDEN:
        try:
            r = land(c, start, end)
        except Exception as e:
            print(f"::warning::{c}: geen vakanties ({e})", file=sys.stderr)
            continue
        if r["all"] or any(r["by"].values()):
            landen[c] = r
        time.sleep(0.3)
    if "NL" not in landen:
        sys.exit("Nederland ontbreekt in de vakanties")
    json.dump({"v": 1, "datum": today.isoformat(), "bron": "openholidaysapi.org", "landen": landen},
              open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(len(landen), "landen", sorted(landen))


main(sys.argv[1])
