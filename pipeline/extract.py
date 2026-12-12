"""
EXTRACT stage: call the three APIs and save every response as a JSON file
under data/raw/<source>/. Files that already exist are skipped, so the stage
can be re-run safely after an interruption (and does not waste API quota).
"""
import json
import time

import pandas as pd
import requests

from . import config

SESSION = requests.Session()
SESSION.headers["User-Agent"] = config.USER_AGENT


def _get(url, params=None, retries=4):
    """GET with retry + back-off on 429 / 5xx / network errors."""
    for attempt in range(1, retries + 1):
        try:
            r = SESSION.get(url, params=params, timeout=config.HTTP_TIMEOUT)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            return r.json()
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            if code is not None and 400 <= code < 500 and code != 429:
                raise                                   # client error: retrying won't help
            if attempt == retries:
                raise
            wait = (60 if code == 429 else 10) * attempt   # 429 = rate limit: wait longer
            print(f"    retry {attempt}/{retries - 1} in {wait}s ({exc})")
            time.sleep(wait)


def _save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def cities():
    return pd.read_csv(config.SEED / "cities.csv")


# ------------------------------------------------------------------ KAPSARC
def fetch_kapsarc(force=False):
    out_dir = config.RAW / "kapsarc"
    for ds, desc in config.KAPSARC_DATASETS.items():
        path = out_dir / f"{ds}.json"
        if path.exists() and not force:
            print(f"  [skip] {ds}")
            continue
        print(f"  KAPSARC  {ds}\n           {desc}")
        records, used = None, None
        candidates = [(b, ds) for b in config.KAPSARC_BASES] + [(config.KAPSARC_MIRROR, ds + "@kapsarc")]
        for base, ds_id in candidates:
            try:
                records = _get(f"{base}/catalog/datasets/{ds_id}/exports/json")
                used = base
                break
            except Exception as exc:
                print(f"    failed on {base}: {exc}")
        if records is None:
            print(f"    !! could not download {ds} from any host")
            continue
        _save(path, {"dataset_id": ds, "host": used, "records": records})
        print(f"    saved {len(records)} records")
        # print the column names + distinct region-like values, useful for checking
        if records:
            print("    fields:", list(records[0].keys()))


# ------------------------------------------------------------------ Open-Meteo
def fetch_open_meteo(force=False):
    out_dir = config.RAW / "open_meteo"
    for _, c in cities().iterrows():
        for year in range(config.HOURLY_START_YEAR, config.HOURLY_END_YEAR + 1):
            path = out_dir / f"{c.city_id}_{year}.json"
            if path.exists() and not force:
                continue
            params = {
                "latitude": c.lat, "longitude": c.lon,
                "start_date": f"{year}-01-01", "end_date": f"{year}-12-31",
                "hourly": ",".join(config.OPEN_METEO_HOURLY),
                "timezone": "Asia/Riyadh",
            }
            print(f"  Open-Meteo  {c.city_id} {year}")
            payload = _get(config.OPEN_METEO_URL, params)
            payload["_city_id"], payload["_year"] = c.city_id, year
            _save(path, payload)
            time.sleep(1.0)          # stay far below the free-tier limits


# ------------------------------------------------------------------ NASA POWER
def fetch_nasa_power(force=False):
    out_dir = config.RAW / "nasa_power"
    params_list = list(config.NASA_PARAMS)
    # one request per city per 10-year block
    blocks = []
    y = config.DAILY_START_YEAR
    while y <= config.DAILY_END_YEAR:
        blocks.append((y, min(y + 9, config.DAILY_END_YEAR)))
        y += 10
    for _, c in cities().iterrows():
        for y0, y1 in blocks:
            path = out_dir / f"{c.city_id}_{y0}_{y1}.json"
            if path.exists() and not force:
                continue
            print(f"  NASA POWER  {c.city_id} {y0}-{y1}")
            base = {"community": "SB", "latitude": c.lat, "longitude": c.lon,
                    "start": f"{y0}0101", "end": f"{y1}1231", "format": "JSON"}
            try:
                payload = _get(config.NASA_POWER_URL, {**base, "parameters": ",".join(params_list)})
            except requests.HTTPError as exc:
                # CDD18_3 may not be accepted by the daily endpoint: retry without it
                if "CDD18_3" in params_list:
                    print(f"    {exc} -> retrying without CDD18_3")
                    params_list.remove("CDD18_3")
                    payload = _get(config.NASA_POWER_URL, {**base, "parameters": ",".join(params_list)})
                else:
                    raise
            payload["_city_id"], payload["_years"] = c.city_id, [y0, y1]
            _save(path, payload)
            time.sleep(1.0)


# ------------------------------------------------------------------ NASA POWER hourly
def fetch_nasa_hourly(force=False):
    """One recent year of NASA hourly data per city (UTC), for an hour-by-hour
    cross-check against Open-Meteo."""
    out_dir = config.RAW / "nasa_hourly"
    y = config.NASA_HOURLY_YEAR
    for _, c in cities().iterrows():
        path = out_dir / f"{c.city_id}_{y}.json"
        if path.exists() and not force:
            continue
        print(f"  NASA POWER hourly  {c.city_id} {y}")
        payload = _get(config.NASA_HOURLY_URL, {
            "parameters": ",".join(config.NASA_HOURLY_PARAMS), "community": "SB",
            "latitude": c.lat, "longitude": c.lon,
            "start": f"{y}0101", "end": f"{y}1231",
            "time-standard": "UTC", "format": "JSON"})
        payload["_city_id"] = c.city_id
        _save(path, payload)
        time.sleep(1.0)


# ------------------------------------------------------------------ NASA POWER climatology
def fetch_nasa_climatology(force=False):
    """Long-term monthly normals per city (used to measure heat anomalies)."""
    out_dir = config.RAW / "nasa_climatology"
    params_list = list(config.NASA_CLIMATOLOGY_PARAMS)
    for _, c in cities().iterrows():
        path = out_dir / f"{c.city_id}.json"
        if path.exists() and not force:
            continue
        print(f"  NASA POWER climatology  {c.city_id}")
        base = {"community": "SB", "latitude": c.lat, "longitude": c.lon, "format": "JSON"}
        payload = None
        for extra in ({}, {"start": "2001", "end": "2020"}):
            try:
                payload = _get(config.NASA_CLIMATOLOGY_URL,
                               {**base, **extra, "parameters": ",".join(params_list)})
                break
            except requests.HTTPError as exc:
                print(f"    {exc} -> trying again with other options")
                if "CDD18_3" in params_list:
                    params_list.remove("CDD18_3")
        if payload is None:
            print("    !! climatology not available, skipped")
            continue
        payload["_city_id"] = c.city_id
        _save(path, payload)
        time.sleep(1.0)


# ------------------------------------------------------------------ Saudi Open Data (open-ksa)
def fetch_open_data():
    """Search open.data.gov.sa (through the open-ksa package) for electricity
    publishers and download their CSV/XLSX resources into data/raw/open_data/.
    The portal is usually blocked outside Saudi Arabia: if it cannot be reached
    the step is skipped; a team member in KSA can drop files into that folder."""
    import re
    out_dir = config.RAW / "open_data"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        r = SESSION.get("https://open.data.gov.sa/api/organizations",
                        params={"size": 1, "page": 0},
                        headers={"Accept": "application/json", "Referer": "https://open.data.gov.sa/"},
                        timeout=25)
        r.raise_for_status()
        r.json()
    except Exception as exc:
        print(f"  open.data.gov.sa not reachable from this network ({type(exc).__name__}).")
        print("  Skipped. Files placed by hand in data/raw/open_data/ will still be loaded.")
        return
    import open_ksa as ok
    seen = {}
    for term in config.OPEN_DATA_SEARCH:
        try:
            data = ok.organizations(search=term, size=50) or {}
        except Exception as exc:
            print(f"    search '{term}' failed: {exc}")
            continue
        for org in data.get("content", []):
            if re.search(config.OPEN_DATA_ORG_PATTERN, json.dumps(org, ensure_ascii=False), re.I):
                seen[org.get("publisherID")] = org
    orgs = list(seen.values())[: config.OPEN_DATA_MAX_ORGS]
    print(f"  found {len(orgs)} electricity/energy publishers")
    catalog = []
    for org in orgs:
        res = ok.get_org_resources(org_id=org["publisherID"]) or {}
        name = res.get("organization_name", org.get("slug"))
        ids = res.get("dataset_ids", [])[: config.OPEN_DATA_MAX_DATASETS]
        print(f"   {name}: {len(ids)} datasets")
        for ds in ids:
            try:
                ok.get_dataset_resource(ds, allowed_exts=["csv", "xlsx", "xls"],
                                        output_dir=str(out_dir / org.get("slug", "org")))
                catalog.append({"organization": name, "dataset_id": ds})
            except Exception as exc:
                print(f"     dataset {ds} failed: {exc}")
    _save(out_dir / "_catalog.json", catalog)


def run(force=False):
    print("\n== EXTRACT: KAPSARC")
    fetch_kapsarc(force)
    print("\n== EXTRACT: NASA POWER (daily)")
    fetch_nasa_power(force)
    print("\n== EXTRACT: NASA POWER (hourly, one year)")
    fetch_nasa_hourly(force)
    print("\n== EXTRACT: NASA POWER (climatology normals)")
    fetch_nasa_climatology(force)
    print("\n== EXTRACT: Saudi Open Data portal (open-ksa)")
    fetch_open_data()
    print("\n== EXTRACT: Open-Meteo (hourly) - this is the long one")
    fetch_open_meteo(force)
