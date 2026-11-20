"""Fetch Open-Meteo historical daily weather for every supplier into ``data/archive/weather/<id>.csv``.

Owner: Parth. Daily precipitation, max wind gust (km/h) and max/min temperature at each supplier's
coordinates, from 18 months before the replay window through its end (the prediction features need the
history). Free archive API, no key.

    python scripts/fetch_weather.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dry-run]
"""

import csv
import time

from _fetch_common import check_size, get, session, window_args

from src.data import archive
from src.provenance import load_suppliers

API = "https://archive-api.open-meteo.com/v1/archive"
DAILY = "precipitation_sum,wind_gusts_10m_max,temperature_2m_max,temperature_2m_min"
HISTORY_DAYS = 548  # about 18 months


def _rows(data: dict) -> list[dict]:
    daily = data.get("daily") or {}
    keys = ("precipitation_sum", "wind_gusts_10m_max", "temperature_2m_max", "temperature_2m_min")
    return [
        dict(
            zip(
                archive.WEATHER_COLUMNS, [day, *("" if daily[k][i] is None else daily[k][i] for k in keys)], strict=True
            )
        )
        for i, day in enumerate(daily.get("time") or [])
    ]


def main() -> None:
    args = window_args(__doc__.splitlines()[0], pre_days=HISTORY_DAYS)
    s = session()
    for sup in load_suppliers():
        data = get(s, API, params={"latitude": sup["lat"], "longitude": sup["lon"], "start_date": args.start,
                                   "end_date": args.end, "daily": DAILY, "timezone": "UTC",
                                   "wind_speed_unit": "kmh", "precipitation_unit": "mm"})  # fmt: skip
        rows = _rows(data)
        print(f"{sup['supplier_id']} {sup['city']}: {len(rows)} days")
        if not args.dry_run:
            rel = f"weather/{sup['supplier_id']}.csv"
            path = archive.ARCHIVE_DIR / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=archive.WEATHER_COLUMNS, lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
            archive.update_manifest(rel, API, len(rows), lat=sup["lat"], lon=sup["lon"],
                                    window={"start": args.start, "end": args.end})  # fmt: skip
        time.sleep(1)
    check_size()


if __name__ == "__main__":
    main()
