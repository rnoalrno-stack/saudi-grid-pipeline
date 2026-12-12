"""Central settings for the pipeline. Change values here, not inside the scripts."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
SEED = DATA / "seed"
MANUAL = DATA / "manual"
SQL_DIR = ROOT / "sql"
OUTPUTS = ROOT / "outputs"

DB = dict(
    host=os.getenv("POSTGRES_HOST", "localhost"),
    port=int(os.getenv("POSTGRES_PORT", "5434")),
    dbname=os.getenv("POSTGRES_DB", "saudi_grid"),
    user=os.getenv("POSTGRES_USER", "grid"),
    password=os.getenv("POSTGRES_PASSWORD", "change_me"),
)

# ---------------------------------------------------------------- time window
# Hourly weather (Open-Meteo) for the regional electricity years
HOURLY_START_YEAR = int(os.getenv("HOURLY_START_YEAR", "2005"))
HOURLY_END_YEAR = int(os.getenv("HOURLY_END_YEAR", "2024"))
# Daily weather (NASA POWER) goes further back to overlap the 1995-2009
# national monthly peak-load series
DAILY_START_YEAR = int(os.getenv("DAILY_START_YEAR", "1995"))
DAILY_END_YEAR = int(os.getenv("DAILY_END_YEAR", "2024"))

# Cooling Degree Day base temperatures (deg C)
CDD_BASES = [18.3, 21.0, 24.0]

# ---------------------------------------------------------------- KAPSARC
KAPSARC_BASES = [
    "https://datasource.kapsarc.org/api/explore/v2.1",
    "https://data.kapsarc.org/api/explore/v2.1",
]
KAPSARC_MIRROR = "https://data.opendatasoft.com/api/explore/v2.1"  # ids need "@kapsarc"

KAPSARC_DATASETS = {
    # dataset_id: short description
    "energy-consumption-and-number-of-consumers-by-region":
        "Energy sales (MWh) and number of consumers by region, 2005-2019 (annual)",
    "installed-generation-capacity-peak-load-in-mw-by-region-for-2014":
        "Peak load and installed capacity by operating area, 2004-2019 (annual, GW)",
    "electricity-consumption-indicators-by-region":
        "Consumption per customer by region (annual)",
    "electricity-peak-load":
        "National peak load, 1990-2020 (annual, MW)",
    "peak-load-in-the-kingdom-during-years-1995-2009-g-by-month-mw":
        "National peak load by month, 1995-2009 (MW)",
    "humidity-adjusted-cooling-and-heating-degree-days-in-saudi-arabia-s-regions":
        "KAPSARC humidity-adjusted CDD/HDD by region, 1990-2019 (validation)",
}

# ---------------------------------------------------------------- weather
OPEN_METEO_URL = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_HOURLY = ["temperature_2m", "apparent_temperature",
                     "relative_humidity_2m", "shortwave_radiation"]

NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
NASA_PARAMS = ["T2M", "T2M_MAX", "T2M_MIN", "RH2M", "ALLSKY_SFC_SW_DWN", "CDD18_3"]
# NASA POWER hourly endpoint: one recent year, used to cross-check Open-Meteo hour by hour
NASA_HOURLY_URL = "https://power.larc.nasa.gov/api/temporal/hourly/point"
NASA_HOURLY_PARAMS = ["T2M", "RH2M"]
NASA_HOURLY_YEAR = int(os.getenv("NASA_HOURLY_YEAR", "2024"))
# NASA POWER climatology endpoint: long-term monthly normals (heat anomalies)
NASA_CLIMATOLOGY_URL = "https://power.larc.nasa.gov/api/temporal/climatology/point"
NASA_CLIMATOLOGY_PARAMS = ["T2M", "T2M_MAX", "RH2M", "CDD18_3"]

# ---------------------------------------------------------------- Saudi Open Data
# open.data.gov.sa through the open-ksa package. The portal is often blocked
# outside Saudi Arabia: then the step is skipped, and files a team member
# downloads by hand can be dropped into data/raw/open_data/ instead.
OPEN_DATA_SEARCH = ["electricity", "energy", "Water and Electricity"]
OPEN_DATA_ORG_PATTERN = r"electric|energy|power|كهرباء|طاقة"
OPEN_DATA_MAX_ORGS = 3
OPEN_DATA_MAX_DATASETS = 15

HTTP_TIMEOUT = 120
USER_AGENT = "UQU-DataEngineering-Group3-student-project/1.0"
