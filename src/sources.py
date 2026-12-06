"""Data sources. Each client picks one in clients/<client>/source.json.

  {"type": "csv"}                        -> data/<client>/<period>.csv (default)
  {"type": "powerbi", ...}               -> runs a DAX query against the Power BI
                                            dataset behind your reports

Power BI uses the REST API `executeQueries`, so it reads the SAME semantic model
your reports use (same measures, same filters). Requirements:
  * the dataset is in a workspace you can access with Build permission
  * your tenant allows "Dataset Execute Queries REST API"
  * an access token in env POWERBI_TOKEN, or the Azure CLI logged in (`az login`)
    (this code never asks for or stores passwords)
Limits: 100k rows / 1M values per query. Return pre-aggregated rows from DAX.
"""
import csv
import json
import os
import subprocess
import urllib.request
from pathlib import Path

WANTED = ("region", "product", "revenue", "units")


def load_rows(root, client, period):
    cfg_path = Path(root) / "clients" / client / "source.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {"type": "csv"}
    if cfg["type"] == "powerbi":
        rows = powerbi_rows(cfg, period)
        if rows is not None:
            snap = Path(root) / "clients" / client / "history" / period
            snap.mkdir(parents=True, exist_ok=True)  # audit trail of exactly what was pulled
            with (snap / "source_snapshot.csv").open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=WANTED)
                w.writeheader()
                w.writerows(rows)
        return rows
    p = Path(root) / "data" / client / f"{period}.csv"
    if not p.exists():
        return None
    with p.open() as f:
        return list(csv.DictReader(f))


def get_token():
    tok = os.getenv("POWERBI_TOKEN")
    if tok:
        return tok
    try:
        out = subprocess.run(
            ["az", "account", "get-access-token", "--resource",
             "https://analysis.windows.net/powerbi/api", "--query", "accessToken", "-o", "tsv"],
            capture_output=True, text=True, timeout=60)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    raise SystemExit("No Power BI token. Run `az login`, or set POWERBI_TOKEN "
                     "(az account get-access-token --resource https://analysis.windows.net/powerbi/api).")


def powerbi_rows(cfg, period):
    y, m = period.split("-")
    dax = (cfg["dax"].replace("@PERIOD", period).replace("@YEAR", str(int(y))).replace("@MONTH", str(int(m))))
    ds, ws = cfg["dataset_id"], cfg.get("workspace_id")
    base = "https://api.powerbi.com/v1.0/myorg"
    url = f"{base}/groups/{ws}/datasets/{ds}/executeQueries" if ws else f"{base}/datasets/{ds}/executeQueries"
    body = {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {get_token()}", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.load(r)
    return parse_response(data, cfg["columns"])


def parse_response(data, colmap):
    """Map Power BI result columns (e.g. 'Sales[Region]', '[Revenue]') to our 4 fields."""
    err = data["results"][0].get("error")
    if err:
        raise SystemExit(f"Power BI query error: {err}")
    raw = data["results"][0]["tables"][0].get("rows", [])
    if not raw:
        return []
    missing = [v for v in colmap.values() if v not in raw[0]]
    if missing:
        raise SystemExit(f"Columns {missing} not in result; got {list(raw[0])}. Fix 'columns' in source.json.")
    return [{k: ("" if r[colmap[k]] is None else r[colmap[k]]) for k in WANTED} for r in raw]
