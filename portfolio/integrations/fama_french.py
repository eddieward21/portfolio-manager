"""Read daily US 2x3 five-factor returns from the Kenneth French Data Library."""
import csv
import io
import math
from datetime import datetime
from zipfile import ZipFile

import requests

URL = ("https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
       "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip")
HEADER = ["", "Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF"]


def fetch_factors(start, end):
    response = requests.get(URL, timeout=(5, 30))
    response.raise_for_status()
    with ZipFile(io.BytesIO(response.content)) as archive:
        member, = [f for f in archive.infolist() if f.filename.lower().endswith(".csv")]
        if member.file_size > 16_000_000:
            raise ValueError("Unexpected factor file size")
        lines = archive.read(member).decode("utf-8-sig").splitlines()
    rows = csv.reader(lines)
    if not any([field.strip() for field in row] == HEADER for row in rows):
        raise ValueError("Daily FF5 header missing")
    result = {}
    for row in rows:
        if not row or row[0].strip().lower().startswith("copyright"):
            break
        day = datetime.strptime(row[0].strip(), "%Y%m%d").date()
        if start <= day <= end:
            values = tuple(map(float, row[1:]))
            if day in result or len(values) != 6 or any(
                not math.isfinite(v) or v in (-99.99, -999) for v in values
            ):
                raise ValueError(f"Invalid or duplicate factor observation on {day}")
            result[day] = tuple(v / 100 for v in values)
    if not result:
        raise ValueError("No factor observations in requested range")
    return result
