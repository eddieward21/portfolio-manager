"""Read daily 2x3 factor returns from the Kenneth French Data Library."""
import csv
import io
import math
from datetime import datetime
from zipfile import ZipFile

import requests

URL = ("https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
       "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip")
HEADER = ["", "Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF"]


INDUSTRIES = ("manufacturing", "business_equipment", "energy")


def fetch_industries(start, end):
    url = URL.rsplit("/", 1)[0] + "/12_Industry_Portfolios_daily_CSV.zip"
    header = ",NoDur,Durbl,Manuf,Enrgy,Chems,BusEq,Telcm,Utils,Shops,Hlth,Money,Other".split(",")
    rows = fetch_factors(start, end, url=url, header=header, section="Average Value Weighted Returns -- Daily")
    columns = [header.index(code) - 1 for code in ("Manuf", "BusEq", "Enrgy")]
    return {day: tuple(row[i] for i in columns) for day, row in rows.items()}


def fetch_japan(start, end):
    url = URL.rsplit("/", 1)[0] + "/Japan_5_Factors_Daily_CSV.zip"
    return {day: row[0] for day, row in fetch_factors(start, end, url=url).items()}


def fetch_momentum(start, end):
    url = URL.rsplit("/", 1)[0] + "/F-F_Momentum_Factor_daily_CSV.zip"
    return fetch_factors(start, end, url=url, header=["", "Mom"])


def fetch_factors(start, end, *, url=URL, header=HEADER, section=None):
    response = requests.get(url, timeout=(5, 30))
    response.raise_for_status()
    with ZipFile(io.BytesIO(response.content)) as archive:
        member, = [f for f in archive.infolist() if f.filename.lower().endswith(".csv")]
        if member.file_size > 16_000_000:
            raise ValueError("Unexpected factor file size")
        lines = archive.read(member).decode("utf-8-sig").splitlines()
    rows = csv.reader(lines)
    if section and not any(row and row[0].strip() == section for row in rows):
        raise ValueError("Missing value-weighted industry returns")
    if not any([field.strip() for field in row] == header for row in rows):
        raise ValueError("Daily factor header missing")
    result = {}
    for row in rows:
        if not row or row[0].strip().lower().startswith("copyright"):
            break
        day = datetime.strptime(row[0].strip(), "%Y%m%d").date()
        if start <= day <= end:
            values = tuple(map(float, row[1:]))
            if day in result or len(values) != len(header) - 1 or any(
                not math.isfinite(v) or v in (-99.99, -999) for v in values
            ):
                raise ValueError(f"Invalid or duplicate factor observation on {day}")
            result[day] = tuple(v / 100 for v in values)
    if not result:
        raise ValueError("No factor observations in requested range")
    return result
