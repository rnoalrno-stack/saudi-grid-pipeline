# Manual inputs (GASTAT Electrical Energy Statistics)

GASTAT publishes its yearly "Electrical Energy Statistics" as Excel/PDF with no API.
Download the Excel once from stats.gov.sa and copy the regional tables into
`gastat_regional.csv` (long format, one value per row):

| column       | allowed values / example                                              |
|--------------|-----------------------------------------------------------------------|
| year         | 2024                                                                  |
| region       | admin region (Riyadh, Makkah, ...) or operating area (Central, ...)   |
| region_type  | `admin` or `operating_area`                                           |
| metric       | `energy_sold_mwh`, `consumers`, `peak_load_mw`, `capacity_mw`         |
| value        | number, no thousands separators                                        |
| unit         | MWh / count / MW                                                      |
| source_table | table name/number in the GASTAT file                                  |

GW values must be converted to MW (x1000) and GWh to MWh (x1000) before entering.
The loader skips this file if it has no data rows.
