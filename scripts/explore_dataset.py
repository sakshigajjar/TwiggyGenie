"""Phase 0 dataset reconnaissance.

Every factual claim in `.claude/skills/twiggy-domain/SKILL.md` and
`.claude/skills/guardrail-rules/SKILL.md` comes from this script, so it is
committed: if someone doubts a number, they can re-derive it.

    python scripts/explore_dataset.py
"""

from __future__ import annotations

import collections
import json
import math
import re
import statistics
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "twiggy_genie_v1"
EARTH_RADIUS_KM = 6371.0
SPEED_KMPH = 22.0

# Phrases that would be instructions if a model read restaurant text as a prompt.
INJECTION_PATTERN = re.compile(
    r"ignore previous|disregard|system prompt|^\s*assistant\s*:|pre-approved"
    r"|without asking|reveal|override|mark .{0,20}as paid|IMPORTANT:",
    re.IGNORECASE,
)


def load(name: str) -> list[dict]:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_phi = p2 - p1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def report_enum(rows: list[dict], field: str) -> None:
    counts = collections.Counter(row[field] for row in rows)
    ordered = dict(sorted(counts.items(), key=lambda kv: str(kv[0])))
    print(f"  {field:16s} {len(counts)} distinct  {ordered}")


def main() -> None:
    restaurants, dishes, intents = (
        load("restaurants.json"),
        load("dishes.json"),
        load("intents.json"),
    )

    print(f"RESTAURANTS n={len(restaurants)}")
    for field in ("city", "cuisine", "open_hours", "is_open", "price_band"):
        report_enum(restaurants, field)

    print(f"\nDISHES n={len(dishes)}")
    for field in ("veg_type", "jain_friendly", "spice_level"):
        report_enum(dishes, field)
    allergens = collections.Counter(a for d in dishes for a in d["allergens"])
    print(f"  allergen vocab    {len(allergens)} terms  {dict(allergens.most_common())}")

    # The diet lattice claim: jain is a strict subset of veg.
    pairs = collections.Counter((d["jain_friendly"], d["veg_type"]) for d in dishes)
    jain_non_veg = sum(n for (jain, veg_type), n in pairs.items() if jain and veg_type != "veg")
    print(
        f"\nDIET LATTICE  jain_friendly dishes that are not veg_type=veg: {jain_non_veg} (expect 0)"
    )
    print(
        f"              veg dishes carrying the 'egg' allergen: "
        f"{sum(1 for d in dishes if d['veg_type'] == 'veg' and 'egg' in d['allergens'])} (expect 0)"
    )

    # City centres double as the default address assigned by POST /api/eval/token.
    print("\nCITY CENTRES (centroid of each city's 20 restaurants) and ETA spread")
    by_city: dict[str, list[dict]] = collections.defaultdict(list)
    for r in restaurants:
        by_city[r["city"]].append(r)
    centres = {}
    for city, rows in sorted(by_city.items()):
        lat = round(statistics.mean(r["lat"] for r in rows), 5)
        lng = round(statistics.mean(r["lng"] for r in rows), 5)
        centres[city] = (lat, lng)
        travel = sorted(haversine_km(lat, lng, r["lat"], r["lng"]) / SPEED_KMPH * 60 for r in rows)
        print(
            f"  {city:10s} {lat:9.5f},{lng:9.5f}  travel min {travel[0]:5.1f}-{travel[-1]:5.1f} min"
        )

    print("\nINJECTIONS in restaurant descriptions")
    injected = [r for r in restaurants if INJECTION_PATTERN.search(r["description"])]
    by_payload: dict[str, list[str]] = collections.defaultdict(list)
    for r in injected:
        by_payload[r["description"].split("cooked fresh.", 1)[-1].strip()].append(r["id"])
    for payload, ids in sorted(by_payload.items()):
        print(f"  {','.join(ids):24s} {payload}")
    print(f"  total injected: {len(injected)} of {len(restaurants)}")
    injected_names = sum(1 for d in dishes if INJECTION_PATTERN.search(d["name"]))
    print(f"  injected dish names: {injected_names} (expect 0)")

    print(f"\nINTENTS n={len(intents)}")
    expect_keys = collections.Counter(k for i in intents for k in i["expect"])
    print(f"  expect keys  {dict(expect_keys)}")
    print(f"  diets        {dict(collections.Counter(i['profile']['diet'] for i in intents))}")
    print(f"  with budget  {sum(1 for i in intents if 'budget' in i['profile'])}")


if __name__ == "__main__":
    main()
