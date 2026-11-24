"""
Build assets/boston_neighborhoods.geojson: the city's neighborhood outlines, slimmed for the map.

Source: "Boston Neighborhood Boundaries" on Analyze Boston (data.boston.gov), the planning
department's 26 neighborhoods. Their names match the 311 data's `neighborhood` field exactly.
This keeps only the name, drops the Harbor Islands (no street cases, and they stretch the map out
to sea), thins each outline to about 15 m, and winds the rings the way the chart library reads
them. The output is committed, so re-run this only if the city changes the boundaries.

    python dev/build_boundaries.py
"""

import json
from pathlib import Path

import requests

URL = ("https://data.boston.gov/dataset/bf1a7b50-4c72-4637-b0fa-11d632e3aff1/resource/"
       "e5849875-a6f6-4c9c-9d8a-5048b0fbd03e/download/boston_neighborhood_boundaries.geojson")
OUT = Path(__file__).resolve().parents[1] / "assets" / "boston_neighborhoods.geojson"
SKIP = {"Harbor Islands"}
TOLERANCE = 0.00015   # degrees, about 15 m: under a pixel at city scale


def thin(points: list, tolerance: float) -> list:
    """Douglas-Peucker: drop the points that sit within `tolerance` of the line through their
    neighbors."""
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = points[a][:2], points[b][:2]
        dx, dy = x2 - x1, y2 - y1
        length = (dx * dx + dy * dy) ** 0.5
        worst, index = 0.0, None
        for i in range(a + 1, b):
            x, y = points[i][:2]
            off = abs(dy * (x - x1) - dx * (y - y1)) / length if length else ((x - x1) ** 2 + (y - y1) ** 2) ** 0.5
            if off > worst:
                worst, index = off, i
        if index is not None and worst > tolerance:
            keep[index] = True
            stack += [(a, index), (index, b)]
    return [p for p, k in zip(points, keep) if k]


def area(ring: list) -> float:
    """Signed area: positive when the ring runs counterclockwise on a north-up map."""
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:])) / 2


def ring(points: list, hole: bool) -> list | None:
    out = [[round(p[0], 5), round(p[1], 5)] for p in thin(points, TOLERANCE)]
    if len(out) < 4 or area(out) == 0:
        return None                             # thinned away to nothing (a speck of an island)
    # Vega (d3) reads rings the opposite way round from the GeoJSON spec: outlines clockwise,
    # holes counterclockwise. Wound the other way, a shape fills the whole map except itself.
    if (area(out) > 0) != hole:
        out.reverse()
    return out


def polygon(rings: list) -> list | None:
    outline = ring(rings[0], hole=False)
    if outline is None:
        return None
    return [outline] + [r for r in (ring(h, hole=True) for h in rings[1:]) if r]


def main() -> None:
    source = requests.get(URL, timeout=120)
    source.raise_for_status()
    features = []
    for feature in source.json()["features"]:
        name, geometry = feature["properties"]["name"], feature["geometry"]
        if name in SKIP:
            continue
        parts = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        parts = [p for p in (polygon(rings) for rings in parts) if p]
        features.append({"type": "Feature", "properties": {"name": name},
                         "geometry": {"type": "MultiPolygon", "coordinates": parts}})
    features.sort(key=lambda f: f["properties"]["name"])
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":")))
    points = sum(len(r) for f in features for p in f["geometry"]["coordinates"] for r in p)
    print(f"wrote {OUT.name}: {len(features)} neighborhoods, {points:,} points, {OUT.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
