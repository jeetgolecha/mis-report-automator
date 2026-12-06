#!/usr/bin/env python3
"""Generate synthetic sample data for the demo client 'acme' (Aug-Nov 2026)."""
import csv
import random
from pathlib import Path

random.seed(7)
out = Path(__file__).resolve().parent.parent / "data" / "acme"
out.mkdir(parents=True, exist_ok=True)
regions = {"North": 420000, "South": 310000, "East": 380000, "West": 450000, "Central": 190000}
products = {"Standard": 0.65, "Premium": 0.35}
trend = {"2026-06": 0.97, "2026-07": 0.98, "2026-08": 1.00, "2026-09": 1.03, "2026-10": 1.05, "2026-11": 1.04}
for period, t in trend.items():
    with (out / f"{period}.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["region", "product", "revenue", "units"])
        for region, base in regions.items():
            shock = 0.86 if (region == "West" and period == "2026-11") else 1.0  # West dips in Nov
            for prod, share in products.items():
                rev = base * share * t * shock * random.uniform(0.97, 1.03)
                w.writerow([region, prod, round(rev), round(rev / (95 if prod == "Standard" else 160))])
print("wrote", sorted(p.name for p in out.glob("*.csv")))
