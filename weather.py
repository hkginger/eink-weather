#!/usr/bin/env python3

import csv
import io
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
IMAGE_FILE = BASE_DIR / "weather.png"
ICONS_DIR = BASE_DIR / "icons"
WARNING_ICON_DIR = ICONS_DIR / "warning"
WEATHER_ICON_FONT = ICONS_DIR / "weathericons-regular-webfont.ttf"
WEATHER_ICON_FONT_URL = "https://raw.githubusercontent.com/erikflowers/weather-icons/master/font/weathericons-regular-webfont.ttf"

WIDTH, HEIGHT = 800, 480
HK_TZ = ZoneInfo("Asia/Hong_Kong")
LATITUDE, LONGITUDE = 22.2880, 114.2130                                                       
TIMEOUT_SECONDS = 20

HKO_BASE = "https://data.weather.gov.hk/weatherAPI/opendata"
HKO_NOWCAST_CSV_URL = "https://data.weather.gov.hk/weatherAPI/hko_data/F3/Gridded_rainfall_nowcast.csv"
ARWF_STATION_CODE = "SEK"  # Shau Kei Wan; nearest ARWF station to Quarry Bay
ARWF_URL = f"https://maps.weather.gov.hk/ocf/dat/{ARWF_STATION_CODE}.xml"
SRS_URL = "https://data.weather.gov.hk/weatherAPI/opendata/opendata.php"

FONT_CJK_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]
FONT_LATIN_CANDIDATES = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
FONT_BOLD_CANDIDATES = [
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

FONT_CJK_BOLD_CANDIDATES = [
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 8),
]

WMO_TEXT = {
    0: "天晴", 1: "大致天晴", 2: "部分時間多雲", 3: "密雲",
    45: "有霧", 48: "有霧", 51: "微雨", 53: "毛毛雨", 55: "密毛毛雨",
    56: "凍毛毛雨", 57: "凍毛毛雨", 61: "微雨", 63: "中雨", 65: "大雨",
    66: "凍雨", 67: "凍雨", 71: "微雪", 73: "中雪", 75: "大雪",
    77: "雪粒", 80: "驟雨", 81: "驟雨", 82: "大驟雨",
    85: "陣雪", 86: "大陣雪", 95: "雷暴", 96: "雷暴", 97: "強雷暴", 99: "強雷暴",
}

def fetch_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Local-HK-Weather-Eink/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))

def fetch_hko(data_type):
    query = urllib.parse.urlencode({"dataType": data_type, "lang": "tc"})
    return fetch_json(f"{HKO_BASE}/weather.php?{query}")

def safe_float(value):
    try:
        return float(value) if value not in (None, "", "M", "N/A", "////") else None
    except (TypeError, ValueError):
        return None

def _array_value(obj, key, index, default=None):
    values = obj.get(key, []) if isinstance(obj, dict) else []
    return values[index] if isinstance(values, list) and index < len(values) else default

def make_hourly_24h(arwf_data, now=None):
    """Build the next 24 hourly temperature records from HKO ARWF only."""
    now = now or datetime.now(HK_TZ)
    start_time = now.replace(minute=0, second=0, microsecond=0)

    arwf_by_time = {}
    for item in (arwf_data or {}).get("HourlyWeatherForecast", []):
        stamp = str(item.get("ForecastHour", ""))
        try:
            dt = datetime.strptime(stamp, "%Y%m%d%H").replace(tzinfo=HK_TZ)
        except ValueError:
            continue
        arwf_by_time[dt] = item

    result = []
    for offset in range(24):
        dt = start_time + timedelta(hours=offset)
        arwf = arwf_by_time.get(dt, {})
        result.append({
            "time": dt.isoformat(),
            "label": dt.strftime("%H:%M"),
            "temperature_c": safe_float(arwf.get("ForecastTemperature")),
            "humidity_percent": safe_float(arwf.get("ForecastRelativeHumidity")),
            "wind_direction_degrees": safe_float(arwf.get("ForecastWindDirection")),
            "wind_speed_kmh": safe_float(arwf.get("ForecastWindSpeed")),
            "weather_icon": safe_float(arwf.get("ForecastWeather")),
            "temperature_source": "HKO ARWF" if arwf.get("ForecastTemperature") not in (None, "M", "") else None,
        })
    return result

def fetch_arwf():
    """Fetch the HKO ARWF station feed (JSON payload served with .xml suffix)."""
    request = urllib.request.Request(ARWF_URL, headers={"User-Agent": "Local-HK-Weather-Eink/1.0", "Accept": "application/json,*/*"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("HourlyWeatherForecast"), list):
        raise ValueError("ARWF station response has an unexpected structure")
    return payload

def fetch_srs(year):
    """Fetch HKO sunrise, solar transit and sunset times for Quarry Bay."""
    params = {"dataType": "SRS", "station": "QUB", "year": str(year), "rformat": "json"}
    url = f"{SRS_URL}?{urllib.parse.urlencode(params)}"
    return fetch_json(url)

def _normalise_srs_rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        fields = payload.get("fields")
        rows = payload.get("data")
        if isinstance(fields, list) and isinstance(rows, list):
            names = [str(name) for name in fields]
            return [dict(zip(names, row)) for row in rows if isinstance(row, (list, tuple))]
        for key in ("data", "srs", "SRS", "records"):
            if isinstance(payload.get(key), list):
                return payload[key]
        if all(isinstance(v, (str, int, float, type(None))) for v in payload.values()):
            return [payload]
    return []

def make_srs_events(payload, now=None):
    """Return next sunrise/sunset events and retain solar-transit data separately."""
    now = now or datetime.now(HK_TZ)
    rows = _normalise_srs_rows(payload)
    result_rows, events = [], []
    for row in rows:
        if not isinstance(row, dict):
            continue
        lowered = {str(k).strip().lower().replace(" ", "").replace("_", ""): v for k, v in row.items()}
        date_value = next((lowered[k] for k in ("date", "forecastdate", "yyyy-mm-dd") if k in lowered), None)
        if date_value is None:
            continue
        date_text = str(date_value).replace("-", "")[:8]
        try:
            date_obj = datetime.strptime(date_text, "%Y%m%d").date()
        except ValueError:
            continue
        def pick(*names):
            return next((lowered[n.lower().replace(" ", "").replace("_", "")] for n in names
                         if n.lower().replace(" ", "").replace("_", "") in lowered), None)
        sunrise = pick("sunrise", "sunrisetime")
        transit = pick("suntransit", "suntransittime", "solarnoon", "transit")
        sunset = pick("sunset", "sunsettime")
        row_out = {"date": date_obj.isoformat(), "sunrise": sunrise, "sun_transit": transit, "sunset": sunset}
        result_rows.append(row_out)
        for value, label, event_type in ((sunrise, "日出", "sunrise"), (sunset, "日落", "sunset")):
            if value in (None, "", "M", "N/A"):
                continue
            try:
                time_text = str(value).strip()
                if "T" in time_text:
                    event_dt = datetime.fromisoformat(time_text).replace(tzinfo=HK_TZ)
                else:
                    event_dt = datetime.combine(date_obj, datetime.strptime(time_text[:5], "%H:%M").time(), HK_TZ)
            except ValueError:
                continue
            if event_dt > now:
                events.append({"type": event_type, "label": label, "time": event_dt.strftime("%H:%M"), "datetime": event_dt.isoformat(timespec="minutes")})
    events.sort(key=lambda x: x["datetime"])
    return result_rows, events[:2]

def fetch_hko_nowcast_csv():
    request = urllib.request.Request(
        HKO_NOWCAST_CSV_URL,
        headers={"User-Agent": "Local-HK-Weather-Eink/1.0", "Accept": "text/csv,*/*"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8-sig")

DISTRICT_POINTS = [
    ("中西區", 22.282, 114.158), ("灣仔區", 22.279, 114.182),
    ("東區", 22.285, 114.212), ("南區", 22.248, 114.173),
    ("油尖旺區", 22.302, 114.174), ("深水埗區", 22.331, 114.162),
    ("九龍城區", 22.328, 114.191), ("黃大仙區", 22.342, 114.194),
    ("觀塘區", 22.313, 114.222), ("葵青區", 22.358, 114.106),
    ("荃灣區", 22.371, 114.113), ("屯門區", 22.391, 113.972),
    ("元朗區", 22.445, 114.022), ("北區", 22.502, 114.128),
    ("大埔區", 22.450, 114.164), ("沙田區", 22.382, 114.189),
    ("西貢區", 22.315, 114.265), ("離島區", 22.289, 113.943),
]

def _parse_nowcast_datetime(value):
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M").replace(tzinfo=HK_TZ)
    except ValueError:
        return _parse_hko_time(value)

def _distance_squared(lat1, lon1, lat2, lon2):
    # Local equirectangular distance is sufficient for nearest grid matching in Hong Kong.
    mean_lat = math.radians((lat1 + lat2) / 2.0)
    dx = (lon1 - lon2) * math.cos(mean_lat)
    dy = lat1 - lat2
    return dx * dx + dy * dy

def _hong_kong_average_nowcast(csv_text, now=None):
    """Nearest-grid rainfall for 18 representative district points; missing data stays null."""
    reader = csv.DictReader(io.StringIO(csv_text))
    required = {"Updated Date and Time (in Hong Kong Time)", "Ending Date and Time (in Hong Kong Time)",
                "Latitude (degree)", "Longitude (degree)", "Half-hourly Nowcast Accumulated Rainfall (mm)"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        raise ValueError("Unexpected HKO nowcast CSV columns: " + str(reader.fieldnames))
    now = now or datetime.now(HK_TZ)
    rows, latest_update = [], None
    for row in reader:
        updated = _parse_nowcast_datetime(row.get("Updated Date and Time (in Hong Kong Time)"))
        ending = _parse_nowcast_datetime(row.get("Ending Date and Time (in Hong Kong Time)"))
        lat, lon = safe_float(row.get("Latitude (degree)")), safe_float(row.get("Longitude (degree)"))
        amount = safe_float(row.get("Half-hourly Nowcast Accumulated Rainfall (mm)"))
        if None in (updated, ending, lat, lon, amount) or ending <= now:
            continue
        rows.append((updated, ending, lat, lon, amount))
        if latest_update is None or updated > latest_update:
            latest_update = updated
    if latest_update is None:
        raise ValueError("No valid future HKO rainfall grid data")
    rows = [r for r in rows if r[0] == latest_update]
    by_ending = {}
    for row in rows:
        by_ending.setdefault(row[1], []).append(row)
    periods = []
    for ending, grid_rows in sorted(by_ending.items()):
        districts = []
        for name, lat, lon in DISTRICT_POINTS:
            nearest = min(grid_rows, key=lambda r: _distance_squared(lat, lon, r[2], r[3])) if grid_rows else None
            # A grid cell farther than roughly 3 km is not accepted as a local match.
            if nearest and _distance_squared(lat, lon, nearest[2], nearest[3]) > (0.03 ** 2):
                nearest = None
            districts.append({"district": name, "rainfall_mm": round(nearest[4], 3) if nearest else None,
                              "grid_latitude": nearest[2] if nearest else None,
                              "grid_longitude": nearest[3] if nearest else None})
        missing = [d["district"] for d in districts if d["rainfall_mm"] is None]
        avg = None if missing else round(sum(d["rainfall_mm"] for d in districts) / 18.0, 1)
        periods.append({"ending_time": ending.isoformat(), "label": ending.strftime("%H:%M"),
                        "districts": districts, "missing_districts": missing,
                        "average_rainfall_mm": avg})
    if len(periods) < 4:
        raise ValueError(f"HKO nowcast returned only {len(periods)} future half-hour periods; four required")
    periods = periods[:4]
    period_times = [_parse_hko_time(item["ending_time"]) for item in periods]
    if any(period_times[i + 1] - period_times[i] != timedelta(minutes=30) for i in range(3)):
        raise ValueError("HKO nowcast periods are not four consecutive 30-minute intervals")
    return periods, latest_update

def make_district_rainfall_summary(half_hour_periods):
    """Calculate each district's next 1h/2h rainfall and 18-district means."""
    result = {"rain_next_1h_mm": None, "rain_next_2h_mm": None,
              "districts": [], "missing_districts": []}
    if len(half_hour_periods or []) < 4:
        result["status"] = "unavailable: four half-hour periods required"
        return result
    by_name = {name: [] for name, _, _ in DISTRICT_POINTS}
    for period in half_hour_periods[:4]:
        mapping = {x["district"]: x.get("rainfall_mm") for x in period.get("districts", [])}
        for name in by_name:
            by_name[name].append(mapping.get(name))
    all_missing = set()
    for name, values in by_name.items():
        first_two = values[:2]
        all_four = values[:4]
        one_hour = round(sum(first_two), 1) if all(v is not None for v in first_two) else None
        two_hour = round(sum(all_four), 1) if all(v is not None for v in all_four) else None
        if one_hour is None or two_hour is None:
            all_missing.add(name)
        result["districts"].append({"district": name, "rain_next_1h_mm": one_hour, "rain_next_2h_mm": two_hour})
    one_values = [d["rain_next_1h_mm"] for d in result["districts"]]
    two_values = [d["rain_next_2h_mm"] for d in result["districts"]]
    missing_1h = [d["district"] for d in result["districts"] if d["rain_next_1h_mm"] is None]
    missing_2h = [d["district"] for d in result["districts"] if d["rain_next_2h_mm"] is None]
    result["rain_next_1h_mm"] = round(sum(one_values) / 18.0, 1) if not missing_1h else None
    result["rain_next_2h_mm"] = round(sum(two_values) / 18.0, 1) if not missing_2h else None
    result["missing_districts_1h"] = missing_1h
    result["missing_districts_2h"] = missing_2h
    result["status"] = "ok" if not missing_1h and not missing_2h else "partial: one or more district values missing"
    return result

def make_hourly_nowcast_bars(summary):
    """Provide the two HKO cumulative forecast horizons as chart overlays."""
    bars = []
    for key, label, index in (("rain_next_1h_mm", "1H", 1), ("rain_next_2h_mm", "2H", 3)):
        amount = summary.get(key)
        if amount is not None:
            period = summary.get("_periods", [])[index] if summary.get("_periods") else {}
            bars.append({"time": period.get("ending_time"), "label": label, "rainfall_mm": amount, "horizon": label})
    return bars

def _parse_hko_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=HK_TZ)
        return parsed.astimezone(HK_TZ)
    except (TypeError, ValueError):
        return None

def _hko_current_values(rhrread):
    """Prefer Quarry Bay observations; otherwise use HKO's city reference observation."""
    temp = humidity = None
    temperature_data = rhrread.get("temperature", {}).get("data", [])
    for item in temperature_data:
        place = str(item.get("place", ""))
        if "鰂魚涌" in place or "Quarry Bay" in place or place.upper() == "QUB":
            temp = safe_float(item.get("value"))
            break
    if temp is None:
        for item in temperature_data:
            if item.get("place") == "香港天文台":
                temp = safe_float(item.get("value"))
                break
    humidity_data = rhrread.get("humidity", {})
    humidity_items = humidity_data.get("data", []) if isinstance(humidity_data, dict) else []
    for item in humidity_items:
        place = str(item.get("place", ""))
        if "鰂魚涌" in place or "Quarry Bay" in place or place.upper() == "QUB":
            humidity = safe_float(item.get("value"))
            break
    if humidity is None:
        for item in humidity_items:
            if item.get("place") == "香港天文台":
                humidity = safe_float(item.get("value"))
                break
    icon_values = rhrread.get("icon", [])
    icon_id = icon_values[0] if isinstance(icon_values, list) and icon_values else None
    try:
        icon_id = int(icon_id) if icon_id is not None else None
    except (TypeError, ValueError):
        icon_id = None
    return temp, humidity, icon_id

PSR_BAR = {"低": 0, "中低": 25, "中": 50, "中高": 75, "高": 100,
           "Low": 0, "Medium Low": 25, "Medium": 50, "Medium High": 75, "High": 100}

def _hko_nine_day_cards(fnd, today):
    """Create the next seven complete daily forecast cards from HKO fnd only."""
    records = fnd.get("weatherForecast", []) if isinstance(fnd, dict) else []
    cards = []
    for item in records:
        date_text = str(item.get("forecastDate", ""))
        try:
            date_obj = datetime.strptime(date_text, "%Y%m%d").date()
        except ValueError:
            continue
        if date_obj <= today.date():
            continue
        psr = str(item.get("PSR", "")).strip()
        icon_id = item.get("ForecastIcon")
        cards.append({
            "date": date_obj.isoformat(), "week": item.get("week"),
            "weather_text": item.get("forecastWeather", "天氣"),
            "hko_icon": icon_id, "weather_code": None,
            "temperature_max_c": safe_float((item.get("forecastMaxtemp") or {}).get("value")),
            "temperature_min_c": safe_float((item.get("forecastMintemp") or {}).get("value")),
            "psr": psr, "psr_bar_percent": PSR_BAR.get(psr, PSR_BAR.get(psr.title())),
            "precipitation_probability_max_percent": PSR_BAR.get(psr, PSR_BAR.get(psr.title())),
            "forecast_wind": item.get("forecastWind"),
            "max_rh_percent": safe_float((item.get("forecastMaxrh") or {}).get("value")),
            "min_rh_percent": safe_float((item.get("forecastMinrh") or {}).get("value")),
            "forecast_source": "HKO",
        })
        if len(cards) == 7:
            break
    return cards

def merge_arwf_daily_rain_probability(cards, arwf_daily):
    """Use ARWF daily station rain probability instead of HKO qualitative PSR."""
    probability_scale = {"<10%": 5, "20%": 20, "40%": 40, "60%": 60, "80%": 80, ">90%": 95}
    by_date = {str(item.get("ForecastDate", "")): item for item in (arwf_daily or []) if isinstance(item, dict)}
    for card in cards:
        date_key = str(card.get("date", "")).replace("-", "")
        record = by_date.get(date_key)
        if not record:
            card["arwf_precipitation_probability"] = None
            card["precipitation_probability_max_percent"] = None
            continue
        category = record.get("ForecastChanceOfRain")
        card["arwf_precipitation_probability"] = category
        card["precipitation_probability_max_percent"] = probability_scale.get(str(category).strip())
        card["precipitation_probability_source"] = "HKO ARWF"
    return cards

def build_weather_data():
    now = datetime.now(HK_TZ)
    print("Downloading Hong Kong Observatory primary data...")
    hko = {}
    for data_type in ["rhrread", "flw", "fnd", "warnsum", "warningInfo", "swt"]:
        try:
            hko[data_type] = fetch_hko(data_type)
            print(f"  HKO {data_type}: OK")
        except Exception as exc:
            print(f"  HKO {data_type}: FAILED ({exc})")
            hko[data_type] = {}

    try:
        half_hour_periods, nowcast_update = _hong_kong_average_nowcast(fetch_hko_nowcast_csv(), now)
        rain_summary = make_district_rainfall_summary(half_hour_periods)
        rain_summary["_periods"] = half_hour_periods
        nowcast_bars = make_hourly_nowcast_bars(rain_summary)
        nowcast_status = rain_summary["status"]
        print(f"  HKO 18-district rainfall nowcast: OK ({len(half_hour_periods)} half-hour periods)")
    except Exception as exc:
        half_hour_periods, nowcast_update = [], None
        rain_summary = {"rain_next_1h_mm": None, "rain_next_2h_mm": None,
                        "districts": [], "missing_districts_1h": [], "missing_districts_2h": [],
                        "status": f"unavailable: {exc}"}
        nowcast_bars, nowcast_status = [], rain_summary["status"]
        print(f"  HKO 18-district rainfall nowcast: FAILED ({exc})")

    arwf_data, arwf_error = {}, None
    try:
        arwf_data = fetch_arwf()
        print(f"  HKO ARWF station {ARWF_STATION_CODE}: OK")
    except Exception as exc:
        arwf_error = str(exc)
        print(f"  HKO ARWF: FAILED ({exc})")

    srs_data, sun_rows, sun_events, srs_error = {}, [], [], None
    try:
        srs_data = fetch_srs(now.year)
        sun_rows, sun_events = make_srs_events(srs_data, now)
        if not sun_rows:
            raise ValueError("SRS returned no parseable records")
        print("  HKO SRS: OK")
    except Exception as exc:
        srs_error = str(exc)
        print(f"  HKO SRS: FAILED ({exc})")

    hourly = make_hourly_24h(arwf_data, now)
    cards = _hko_nine_day_cards(hko.get("fnd", {}), now)
    arwf_daily = arwf_data.get("DailyForecast", []) if isinstance(arwf_data, dict) else []
    cards = merge_arwf_daily_rain_probability(cards, arwf_daily)
    hko_current = hko.get("rhrread", {}) or {}
    hko_temp, hko_humidity, hko_icon = _hko_current_values(hko_current)
    primary_ok = bool(hko_current or hko.get("flw") or hko.get("fnd"))
    if not primary_ok:
        raise RuntimeError("HKO primary weather endpoints all failed; no new output written")

    arwf_hourly_icons = []
    for item in (arwf_data.get("HourlyWeatherForecast", []) if isinstance(arwf_data, dict) else []):
        icon_value = item.get("ForecastWeather")
        if icon_value not in (None, "M", ""):
            try:
                icon_value = int(icon_value)
            except (TypeError, ValueError):
                pass
        arwf_hourly_icons.append({"time": item.get("ForecastHour"), "weather_icon": icon_value})

    return {
        "schema_version": 4,
        "last_updated": now.isoformat(timespec="seconds"),
        "update_interval_seconds": 1800,
        "location_scope": "Quarry Bay (QUB), Hong Kong",
        "coordinates": {"latitude": LATITUDE, "longitude": LONGITUDE},
        "data_sources": {
            "primary": "Hong Kong Observatory Open Data",
            "arwf": f"HKO ARWF station forecast ({ARWF_STATION_CODE})",
            "srs": "HKO SRS (QUB)",
            "rainfall_nowcast": HKO_NOWCAST_CSV_URL,
        },
        "source_status": {
            "hko_primary": "ok" if primary_ok else "unavailable",
            "hko_nowcast": nowcast_status,
            "arwf": "ok" if arwf_data else f"unavailable: {arwf_error}",
            "srs": "ok" if sun_rows else f"unavailable: {srs_error}",
        },
        "current_conditions": {
            "temperature_c": hko_temp, "humidity_percent": hko_humidity,
            "temperature_source": "HKO rhrread" if hko_temp is not None else "unavailable from HKO data",
            "humidity_source": "HKO rhrread" if hko_humidity is not None else "unavailable from HKO data",
            "hko_icon": hko_icon,
        },
        "current_weather": hko_current,
        "local_forecast": hko.get("flw", {}) or {},
        "nine_day_forecast": hko.get("fnd", {}) or {},
        "forecast_7day": cards,
        "arwf": {
            "station_code": ARWF_STATION_CODE,
            "station_name": "Shau Kei Wan (nearest ARWF station used for Quarry Bay)",
            "location_note": "ARWF does not provide a confirmed QUB station feed in the current station list; SEK is used as the nearby station.",
            "last_modified": arwf_data.get("LastModified") if arwf_data else None,
            "model_time": arwf_data.get("ModelTime") if arwf_data else None,
            "hourly_forecast": arwf_data.get("HourlyWeatherForecast", []) if arwf_data else [],
            "hourly_weather_icons": arwf_hourly_icons,
            "daily_forecast": arwf_daily,
        },
        "sunrise_sunset": {
            "source": "HKO SRS (QUB)", "station": "QUB", "year": now.year,
            "daily_times": sun_rows, "events": sun_events,
            "next_event": sun_events[0] if sun_events else None,
            "following_event": sun_events[1] if len(sun_events) > 1 else None,
        },
        "hourly_24h": hourly,
        "hko_rainfall_nowcast": {
            "status": nowcast_status,
            "region": "18 Hong Kong districts (representative coordinates)",
            "updated_time": nowcast_update.isoformat() if nowcast_update else None,
            "aggregation_method": "Nearest HKO grid cell to each district representative coordinate; district rainfall is the sum of consecutive half-hour accumulations; territory value is arithmetic mean of all 18 districts.",
            "half_hour_periods": half_hour_periods,
            "rain_next_1h_mm": rain_summary.get("rain_next_1h_mm"),
            "rain_next_2h_mm": rain_summary.get("rain_next_2h_mm"),
            "district_averages": rain_summary.get("districts", []),
            "missing_districts_1h": rain_summary.get("missing_districts_1h", []),
            "missing_districts_2h": rain_summary.get("missing_districts_2h", []),
            "periods": nowcast_bars,
            "bar_scale_mm_to_percent": 1,
        },
        "weather_warnings_summary": hko.get("warnsum", {}),
        "weather_warnings_details": hko.get("warningInfo", {}),
        "special_weather_tips": hko.get("swt", {}),
    }

def find_font(candidates):
    for path in candidates:
        if Path(path).exists():
            return path
    return None

FONT_CJK_PATH = find_font(FONT_CJK_CANDIDATES)
FONT_LATIN_PATH = find_font(FONT_LATIN_CANDIDATES)
FONT_BOLD_PATH = find_font(FONT_BOLD_CANDIDATES)
FONT_CJK_BOLD = next(
    ((path, index) for path, index in FONT_CJK_BOLD_CANDIDATES if Path(path).exists()),
    None,
)

def font(size, bold=False, chinese=False):
    if chinese and bold and FONT_CJK_BOLD:
        try:
            path, index = FONT_CJK_BOLD
            return ImageFont.truetype(path, size, index=index)
        except Exception:
            pass
    path = FONT_CJK_PATH if chinese else (FONT_BOLD_PATH if bold else FONT_LATIN_PATH)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()

def text(draw, xy, value, size=12, fill=0, bold=False, chinese=False, anchor=None):
    draw.text(xy, str(value if value is not None else "-"),
              font=font(size, bold, chinese), fill=fill, anchor=anchor)

def wrap_text(draw, value, fnt, max_width):
    lines, current = [], ""
    for char in str(value or "-").replace("\n", " "):
        trial = current + char
        if current and draw.textbbox((0, 0), trial, font=fnt)[2] > max_width:
            lines.append(current)
            current = char
        else:
            current = trial
    if current:
        lines.append(current)
    return lines

def direction_text(degrees):
    if degrees is None:
        return "-"
    dirs = ["北", "東北", "東", "東南", "南", "西南", "西", "西北"]
    return dirs[int((float(degrees) + 22.5) // 45) % 8]

def ensure_weather_icon_font():
    """Download the original Weather Icons font into Weather/icons/ if absent."""
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    if WEATHER_ICON_FONT.exists() and WEATHER_ICON_FONT.stat().st_size > 10000:
        return
    print("Downloading Weather Icons font into icons/ ...")
    request = urllib.request.Request(
        WEATHER_ICON_FONT_URL,
        headers={"User-Agent": "Local-HK-Weather-Eink/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        font_bytes = response.read()
    if len(font_bytes) < 10000:
        raise RuntimeError("Weather Icons font download was incomplete")
    WEATHER_ICON_FONT.write_bytes(font_bytes)
    print(f"Weather Icons font saved: {WEATHER_ICON_FONT}")

WEATHER_GLYPHS = {
    "clear_day": 0xF00D, "clear_night": 0xF02E,
    "partly_day": 0xF002, "partly_night": 0xF086,
    "cloudy": 0xF013, "fog": 0xF014,
    "drizzle": 0xF01C, "rain": 0xF019,
    "showers": 0xF01A, "snow": 0xF01B,
    "sleet": 0xF0B5, "thunder": 0xF01E,
}

def weather_glyph(code, is_day=True):
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 3
    if code == 0:
        key = "clear_day" if is_day else "clear_night"
    elif code in (1, 2):
        key = "partly_day" if is_day else "partly_night"
    elif code == 3:
        key = "cloudy"
    elif code in (45, 48):
        key = "fog"
    elif code in (51, 53, 55, 56, 57):
        key = "drizzle" if code in (51, 53, 55) else "sleet"
    elif code in (61, 63, 65, 66, 67):
        key = "rain" if code in (61, 63, 65) else "sleet"
    elif code in (71, 73, 75, 77, 85, 86):
        key = "snow"
    elif code in (80, 81, 82):
        key = "showers"
    elif code in (95, 96, 97, 99):
        key = "thunder"
    else:
        key = "cloudy"
    return WEATHER_GLYPHS[key]

HKO_SF_SYMBOLS = {
    50: "sun.max",
    51: "cloud.sun",
    52: "cloud.sun",
    53: "cloud.sun.rain",
    54: "cloud.sun.rain",
    60: "cloud",
    61: "smoke",
    62: "cloud.drizzle",
    63: "cloud.rain",
    64: "cloud.heavyrain",
    65: "cloud.bolt.rain",
    70: "moon.stars",
    71: "moon.stars",
    72: "moon.stars",
    73: "moon",
    74: "moon.stars",
    75: "moon.stars",
    76: "cloud.moon",
    77: "cloud.moon",
    80: "wind",
    81: "humidity",
    82: "humidity",
    83: "cloud.fog",
    84: "cloud.fog",
    85: "sun.haze",
    90: "thermometer.sun",
    91: "thermometer.medium",
    92: "thermometer.low",
    93: "thermometer.snowflake",
}

def _find_icon_png(names):
    """Find a PNG icon in icons/ or its exported SF Symbols subfolders."""
    folders = (ICONS_DIR / "weather", ICONS_DIR / "Hierarchical", ICONS_DIR / "Multicolor", ICONS_DIR)
    variants = []
    for name in names:
        stem = Path(name).stem
        variants.extend((f"{stem}.png", f"{stem}@2x.png", f"{stem}@3x.png"))
    for folder in folders:
        for name in variants:
            path = folder / name
            if path.is_file():
                return path
    return None


def _render_png_icon(names, size):
    """Load a local PNG, preserve its transparency, and composite on white."""
    path = _find_icon_png(names)
    if path is None:
        return None
    try:
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
            rgba.thumbnail((size, size), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (255, 255, 255, 255))
        canvas.alpha_composite(rgba, ((size-rgba.width)//2, (size-rgba.height)//2))
        return canvas.convert("L")
    except Exception as exc:
        print(f"  PNG icon {path.name}: unable to render ({exc}); using font fallback.")
        return None


def _hko_icon_to_wmo(code):
    """Map HKO icon numbers to Weather Icons codes for the font-only fallback."""
    try:
        number = int(code)
    except (TypeError, ValueError):
        return 3
    mapping = {
        50: 0, 51: 1, 52: 2, 53: 2, 54: 3,
        60: 3, 61: 3, 62: 61, 63: 63, 64: 65, 65: 95,
        70: 0, 71: 1, 72: 2, 73: 2, 74: 3,
        75: 3, 76: 61, 77: 63, 80: 3, 81: 3,
        82: 3, 83: 45, 84: 45, 85: 3,
        90: 0, 91: 0, 92: 3, 93: 3,
    }
    return mapping.get(number, 3)

def draw_weather_icon(draw, code, cx, cy, size=48, is_day=True):
    """Draw the exported HKO/SF Symbol PNG; use font fallback if missing."""
    try:
        number = int(code)
    except (TypeError, ValueError):
        number = None
    names = []
    if number is not None:
        names.extend((str(number), f"icon_{number}", f"hko_{number}"))
        symbol = HKO_SF_SYMBOLS.get(number)
        if symbol:
            names.append(symbol)
    icon = _render_png_icon(names, size) if names else None
    if icon is not None:
        draw._image.paste(icon, (int(cx-size//2), int(cy-size//2)))
        return
    glyph = weather_glyph(_hko_icon_to_wmo(code), is_day)
    icon_font = ImageFont.truetype(str(WEATHER_ICON_FONT), size)
    draw.text((cx, cy), chr(glyph), font=icon_font, fill=0, anchor="mm")


def draw_weather_glyph(draw, glyph, cx, cy, size=12, fill=85, anchor="mm"):
    """Draw the matching exported SF Symbol PNG, or use the weather-font glyph."""
    sf_names = {
        0xF055: "thermometer.medium",
        0xF084: "umbrella.fill",
        0xF051: "sunrise.fill",
        0xF052: "sunset.fill",
    }
    symbol = sf_names.get(glyph)
    icon = _render_png_icon([symbol], size) if symbol else None
    if icon is not None:
        if anchor == "mm":
            x, y = int(cx-size//2), int(cy-size//2)
        elif anchor == "rm":
            x, y = int(cx-size), int(cy-size//2)
        elif anchor == "lm":
            x, y = int(cx), int(cy-size//2)
        else:
            x, y = int(cx-size//2), int(cy-size//2)
        draw._image.paste(icon, (x, y))
        return
    icon_font = ImageFont.truetype(str(WEATHER_ICON_FONT), size)
    draw.text((cx, cy), chr(glyph), font=icon_font, fill=fill, anchor=anchor)

def draw_24h(draw, hourly, box, nowcast_bars=None, current_temperature=None):
    """Draw HKO ARWF temperature with area shading and HKO rainfall bars."""
    x0, y0, x1, y1 = box
    if not hourly:
        text(draw, ((x0+x1)//2, (y0+y1)//2), "暫時未能取得逐小時預報", 12, 85, False, True, "mm")
        return

    hourly = list(hourly[:24])
    now = datetime.now(HK_TZ)
    chart_data = [{"time": now.isoformat(timespec="minutes"), "label": "NOW",
                   "temperature_c": safe_float(current_temperature), "is_now": True}] + hourly
    temperatures = [safe_float(item.get("temperature_c")) for item in chart_data]
    temperatures = [value for value in temperatures if value is not None]
    if not temperatures:
        text(draw, ((x0+x1)//2, (y0+y1)//2), "暫時未能取得逐小時氣溫", 12, 85, False, True, "mm")
        return

    low, high = min(temperatures), max(temperatures)
    span = max(1.0, high-low)
    left, right = x0+44, x1-44
    top, bottom = y0+12, y1-20
    plot_height = max(14, bottom-top)
    plot_width = max(1, right-left)
    count = len(chart_data)

    # Left axis is temperature (°C); right axis is HKO rainfall (mm), fixed 0-100.
    text(draw, (x0+18, top), f"{high:.0f}°", 12, 0, True, False, "mm")
    text(draw, (x0+18, bottom), f"{low:.0f}°", 12, 0, True, False, "mm")
    text(draw, (x1, top), "100", 12, 85, False, False, "rm")
    text(draw, (x1, bottom), "0", 12, 85, False, False, "rm")
    mid_y = (top+bottom)//2
    draw_weather_glyph(draw, 0xF055, x0+18, mid_y, size=16, fill=85, anchor="mm")
    draw_weather_glyph(draw, 0xF084, x1, mid_y, size=14, fill=85, anchor="rm")

    def x_for_hour(index):
        return int(round(left + ((index+0.5)/count)*plot_width))

    def y_for_temp(value):
        return int(round(bottom - ((float(value)-low)/span)*plot_height))

    temp_points=[]
    for index, item in enumerate(chart_data):
        value=safe_float(item.get("temperature_c"))
        if value is not None:
            temp_points.append((x_for_hour(index), y_for_temp(value)))

    # Restore the light-grey shaded area below the temperature line.
    if len(temp_points) > 1:
        area_points = [temp_points[0], *temp_points[1:], (temp_points[-1][0], bottom), (temp_points[0][0], bottom)]
        draw.polygon(area_points, fill=235)
        draw.line(temp_points, fill=200, width=2)
    elif temp_points:
        px, py = temp_points[0]
        draw.ellipse((px-1, py-1, px+1, py+1), fill=200)

    # HKO 18-district accumulated rainfall: omit each bar below 1.0 mm.
    for period in (nowcast_bars or [])[:2]:
        amount = safe_float(period.get("rainfall_mm"))
        if amount is None or amount < 1.0:
            continue
        horizon = str(period.get("horizon") or period.get("label") or "")
        hour_index = 2 if horizon == "1H" else 3 if horizon == "2H" else None
        if hour_index is None:
            try:
                first_dt = datetime.fromisoformat(hourly[0]["time"])
                period_dt = datetime.fromisoformat(period["time"])
                if first_dt.tzinfo is None: first_dt = first_dt.replace(tzinfo=HK_TZ)
                if period_dt.tzinfo is None: period_dt = period_dt.replace(tzinfo=HK_TZ)
                hour_index = 1 + int(round((period_dt-first_dt).total_seconds()/3600))
            except (KeyError, TypeError, ValueError, IndexError):
                continue
        if not 1 <= hour_index < count:
            continue
        cx = x_for_hour(hour_index)
        bar_h = max(1, int(round((min(100.0, amount)/100.0)*plot_height)))
        draw.rectangle((cx-4, bottom-bar_h, cx+4, bottom), fill=85)

    # NOW is the actual current time; first forecast point includes the current hour.
    text(draw, (x_for_hour(0), y1-2), "NOW", 12, 85, True, False, "mm")
    try:
        first_time = datetime.fromisoformat(hourly[0]["time"])
        if first_time.tzinfo is None:
            first_time = first_time.replace(tzinfo=HK_TZ)
    except (KeyError, TypeError, ValueError, IndexError):
        first_time = now.replace(minute=0, second=0, microsecond=0)

    # With the current hour included, 9:32 PM is followed by 11 PM, 1 AM, 3 AM...
    for data_index in range(3, count, 2):
        forecast_offset = data_index - 1
        tick_time = first_time + timedelta(hours=forecast_offset)
        hour_12 = tick_time.hour % 12 or 12
        suffix = "AM" if tick_time.hour < 12 else "PM"
        text(draw, (x_for_hour(data_index), y1-2), f"{hour_12} {suffix}", 12, 85, False, False, "mm")

def warning_lines(data):
    result = []
    summary = data.get("weather_warnings_summary", {})
    details = data.get("weather_warnings_details", {})
    for source in (summary, details):
        if isinstance(source, dict):
            for key, value in source.items():
                if isinstance(value, dict):
                    name = value.get("name") or value.get("code") or key
                    action = value.get("actionCode") or value.get("issueTime") or ""
                    result.append(f"{name} {action}".strip())
                elif isinstance(value, str) and value.strip():
                    result.append(value.strip())
        elif isinstance(source, list):
            result.extend(str(x) for x in source if x)
    return list(dict.fromkeys(result))

HKO_WARNING_ICON_BASE_URL = "https://www.hko.gov.hk/tc/wxinfo/dailywx/images/"

HKO_WARNING_META = {

    "WTMW": {"file": "tsunami-warn.gif", "label": "海嘯", "priority": 1300},

    "TC10": {"file": "tc10.gif", "label": "十號", "priority": 1200},
    "TC9": {"file": "tc9.gif", "label": "九號", "priority": 1190},
    "TC8NE": {"file": "tc8ne.gif", "label": "八號東北", "priority": 1180},
    "TC8NW": {"file": "tc8d.gif", "label": "八號西北", "priority": 1180},
    "TC8SE": {"file": "tc8b.gif", "label": "八號東南", "priority": 1180},
    "TC8SW": {"file": "tc8c.gif", "label": "八號西南", "priority": 1180},
    "TC3": {"file": "tc3.gif", "label": "三號", "priority": 1170},
    "TC1": {"file": "tc1.gif", "label": "一號", "priority": 1160},

    "WRAINB": {"file": "rainb.gif", "label": "黑雨", "priority": 1100},
    "WRAINR": {"file": "rainr.gif", "label": "紅雨", "priority": 1090},
    "WRAINA": {"file": "raina.gif", "label": "黃雨", "priority": 1080},

    "WTS": {"file": "ts.gif", "label": "雷暴", "priority": 1000},
    "WMSGNL": {"file": "sms.gif", "label": "季候風", "priority": 900},
    "WHOT": {"file": "vhot.gif", "label": "酷熱", "priority": 800},
    "WCOLD": {"file": "cold.gif", "label": "寒冷", "priority": 790},
    "WFIRER": {"file": "firer.gif", "label": "紅色火警", "priority": 700},
    "WFIREY": {"file": "firey.gif", "label": "黃色火警", "priority": 690},

    "WL": {"file": "landslip.gif", "label": "山泥", "priority": 600},
    "WFNTSA": {"file": "ntfl.gif", "label": "新界北水浸", "priority": 590},
    "WFROST": {"file": "frost.gif", "label": "霜凍", "priority": 870},

    "WTCPRE8": {"file": None, "label": "八號預告", "priority": 1150},
}

ACTIVE_WARNING_ACTIONS = {"ISSUE", "REISSUE", "EXTEND", "UPDATE"}

# HKO warning display order, following the order in the HKO warning list.
# Any newly introduced warning code not listed here is displayed after known types.
HKO_WARNING_ORDER = {
    "TC1": 10,
    "TC3": 20,
    "TC8NE": 30,
    "TC8NW": 30,
    "TC8SE": 30,
    "TC8SW": 30,
    "TC9": 40,
    "TC10": 50,
    "WTCPRE8": 55,
    "WRAINA": 60,
    "WRAINR": 70,
    "WRAINB": 80,
    "WTS": 90,
    "WFNTSA": 100,
    "WL": 110,
    "WMSGNL": 120,
    "WFROST": 130,
    "WFIREY": 140,
    "WFIRER": 150,
    "WCOLD": 160,
    "WHOT": 170,
    "WTMW": 180,
}

def _normalise_warning_code(category, record):
    """Resolve HKO warning codes; retain unknown types for text display."""
    category = str(category or "").strip().upper()
    code = str(record.get("code") or category or "").strip().upper()
    type_text = str(record.get("type") or "").strip().lower()

    if code == "CANCEL":
        return None

    if category == "WRAIN" or code == "WRAIN":
        if code in ("WRAINA", "WRAINR", "WRAINB"):
            return code
        if "black" in type_text or "黑" in type_text:
            return "WRAINB"
        if "red" in type_text or "紅" in type_text:
            return "WRAINR"
        if "amber" in type_text or "黃" in type_text:
            return "WRAINA"
        return code or category

    if category == "WFIRE" or code == "WFIRE":
        if code in ("WFIREY", "WFIRER"):
            return code
        if "red" in type_text or "紅" in type_text:
            return "WFIRER"
        if "yellow" in type_text or "黃" in type_text:
            return "WFIREY"
        return code or category

    if category == "WTCSGNL" and code == "WTCSGNL":
        if "10" in type_text:
            return "TC10"
        if "9" in type_text:
            return "TC9"
        if "8" in type_text:
            return "TC8NE"
        if "3" in type_text:
            return "TC3"
        if "1" in type_text:
            return "TC1"
        return code

    if code in HKO_WARNING_META:
        return code
    if category in HKO_WARNING_META:
        return category

    # Do not discard a new HKO warning just because it has no mapped icon.
    if code and code != "CANCEL":
        return code
    if category and category != "CANCEL":
        return category
    return None


def get_active_hko_warnings(summary, details=None, now=None):
    """Return active HKO warnings, including unknown types as text badges."""
    if not isinstance(summary, dict):
        return []

    now = now or datetime.now(HK_TZ)
    active = []
    seen = set()

    for category, record in summary.items():
        if not isinstance(record, dict):
            continue

        category = str(category).strip().upper()
        action = str(record.get("actionCode") or "").strip().upper()
        if action == "CANCEL":
            continue
        if action and action not in ACTIVE_WARNING_ACTIONS:
            continue

        expiry = _parse_hko_time(record.get("expireTime"))
        if expiry is not None and expiry <= now:
            continue

        code = _normalise_warning_code(category, record)
        if not code or code in seen:
            continue

        meta = HKO_WARNING_META.get(code, {})
        label = (
            meta.get("label")
            or record.get("name")
            or record.get("type")
            or code
        )

        seen.add(code)
        active.append({
            "code": code,
            "label": label,
            "filename": meta.get("file"),
            "priority": HKO_WARNING_ORDER.get(code, 999),
            "name": record.get("name") or label,
        })

    detail_records = []
    if isinstance(details, dict):
        detail_records = details.get("details", []) or details.get("details1", []) or []
    elif isinstance(details, list):
        detail_records = details

    if isinstance(detail_records, list):
        for record in detail_records:
            if not isinstance(record, dict):
                continue
            category = str(record.get("warningStatementCode") or "").strip().upper()
            if (
                category != "WTCPRE8"
                or category in seen
                or any(code.startswith("TC") for code in seen)
            ):
                continue

            meta = HKO_WARNING_META.get(category)
            if not meta:
                continue

            seen.add(category)
            active.append({
                "code": category,
                "label": meta["label"],
                "filename": meta.get("file"),
                "priority": HKO_WARNING_ORDER.get(category, 999),
                "name": "八號熱帶氣旋預告",
            })

    active.sort(key=lambda item: item["priority"])
    return active

def _download_hko_warning_icon(filename):
    """Download one official HKO GIF once; failures use a text fallback."""
    if not filename:
        return None
    WARNING_ICON_DIR.mkdir(parents=True, exist_ok=True)
    path = WARNING_ICON_DIR / filename
    if path.exists() and path.stat().st_size > 80:
        return path

    url = HKO_WARNING_ICON_BASE_URL + filename
    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Local-HK-Weather-Eink/1.0", "Accept": "image/gif,*/*"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = response.read()
        if len(payload) < 80 or not payload.startswith((b"GIF87a", b"GIF89a")):
            raise ValueError("HKO icon response is not a valid GIF")
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)
        print(f"  HKO warning icon cached: {filename}")
        return path
    except Exception as exc:
        print(f"  HKO warning icon unavailable ({filename}): {exc}")
        return None

def _make_hko_warning_icon(filename, size=36):
    """Load an official HKO GIF and prepare it for the grayscale e-paper."""
    path = _download_hko_warning_icon(filename)
    if path is None:
        return None
    try:
        with Image.open(path) as source:
            source.seek(0)
            rgba = source.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        white.alpha_composite(rgba)
        gray = white.convert("L")
        gray.thumbnail((size, size), Image.Resampling.LANCZOS)
        canvas = Image.new("L", (size, size), 255)
        px = (size - gray.width) // 2
        py = (size - gray.height) // 2
        canvas.paste(gray, (px, py))
        return canvas
    except Exception as exc:
        print(f"  HKO warning icon could not be decoded ({filename}): {exc}")
        return None

def draw_hko_warning_strip(image, draw, summary, details, box, max_icons=4, icon_size=30):
    """Draw HKO warnings in official order; show an overflow count if needed."""
    x0, y0, x1, y1 = box
    warnings = get_active_hko_warnings(summary, details)
    if not warnings:
        return 0

    gap = 6
    available_width = max(0, x1 - x0)
    # Keep one small slot available for +N whenever warnings do not all fit.
    fit_all = (len(warnings) * (icon_size + gap) - gap) <= available_width
    if fit_all:
        visible = warnings
    else:
        slots_with_overflow = max(1, (available_width + gap) // (icon_size + gap))
        visible = warnings[:max(0, slots_with_overflow - 1)]

    icon_y = y0 + max(0, (y1 - y0 - icon_size) // 2)
    cursor_left = x0

    for warning in visible:
        left = cursor_left
        icon = _make_hko_warning_icon(warning.get("filename"), icon_size)
        if icon is not None:
            image.paste(icon, (left, icon_y))
        else:
            draw.rounded_rectangle(
                (left, icon_y + 3, left + icon_size, icon_y + icon_size - 3),
                radius=3, outline=100, fill=255, width=1,
            )
            fallback = str(warning.get("label", "警告"))
            fallback_font = font(8, bold=True, chinese=True)
            draw.text(
                (left + icon_size // 2, icon_y + icon_size // 2),
                fallback, font=fallback_font, fill=0, anchor="mm",
            )
        cursor_left += icon_size + gap

    hidden_count = len(warnings) - len(visible)
    if hidden_count > 0:
        badge_text = f"+{hidden_count}"
        badge_width = min(30, max(24, icon_size + 2))
        badge_left = min(cursor_left, x1 - badge_width)
        draw.rounded_rectangle(
            (badge_left, icon_y + 3, badge_left + badge_width, icon_y + icon_size - 3),
            radius=3, outline=100, fill=255, width=1,
        )
        badge_font = font(9, bold=True)
        draw.text(
            (badge_left + badge_width // 2, icon_y + icon_size // 2),
            badge_text, font=badge_font, fill=0, anchor="mm",
        )

    return len(warnings)

def draw_dashboard(data, output_path):
    ensure_weather_icon_font()
    image = Image.new("L", (WIDTH, HEIGHT), 255)
    draw = ImageDraw.Draw(image)
    draw._image = image
    hourly = data.get("hourly_24h", [])
    days = data.get("forecast_7day", [])
    hko_current = data.get("current_weather", {})
    conditions = data.get("current_conditions", {})
    temp = conditions.get("temperature_c")
    humidity = conditions.get("humidity_percent")
    code = conditions.get("hko_icon")
    update = data.get("last_updated", "")
    try:
        update_text = datetime.fromisoformat(update).astimezone(HK_TZ).strftime("%H:%M")
    except Exception:
        update_text = "--:--"

    today = datetime.now(HK_TZ)
    date_label = f"{today.day} {today.strftime('%B, %A')}"
    text(draw, (WIDTH // 2, 22), date_label, 24, 0, True, False, "mm")

    active_warning_count = 0

    icon_left, icon_right = 24, 190
    temp_left, temp_right = 190, 376
    icon_cx = (icon_left + icon_right) // 2
    icon_cy = 124
    draw_weather_icon(draw, code, icon_cx, icon_cy, size=116,
                      is_day=(6 <= today.hour < 18))

    temp_value = f"{temp:.0f}" if temp is not None else "--"
    temperature_font = font(80, bold=True)
    unit_font = font(36, bold=True)
    number_box = draw.textbbox((0, 0), temp_value, font=temperature_font, anchor="lt")
    unit_box = draw.textbbox((0, 0), "°C", font=unit_font, anchor="lt")
    number_width = number_box[2] - number_box[0]
    number_height = number_box[3] - number_box[1]
    unit_width = unit_box[2] - unit_box[0]
    combined_width = number_width + 4 + unit_width
    temperature_x = (temp_left + temp_right - combined_width) // 2
    temperature_draw_x = temperature_x - 8                                          
    temperature_y = 68
    draw.text((temperature_draw_x, temperature_y), temp_value,
              font=temperature_font, fill=0, anchor="lt")
    draw.text((temperature_draw_x + number_width + 4, temperature_y), "°C",
              font=unit_font, fill=0, anchor="lt")

    humidity_value = f"{humidity:.0f} %" if humidity is not None else "--%"
    humidity_font = font(28, bold=False)
    humidity_y = 148
    draw.text((temperature_x, humidity_y), humidity_value,
              font=humidity_font, fill=0, anchor="lt")

    # Weather warning icons are placed on the row immediately below humidity.
    active_warning_count = draw_hko_warning_strip(
        image, draw, data.get("weather_warnings_summary", {}),
        data.get("weather_warnings_details", {}),
        (temperature_x, 181, temp_right, 207), max_icons=6, icon_size=24,
    )

    sun_data = data.get("sunrise_sunset", {}) or {}
    sun_events = sun_data.get("events", [])
    if not sun_events:
        sun_events = [item for item in (sun_data.get("next_event"), sun_data.get("following_event")) if item]
    sunrise_y = 218
    event_x = temperature_x
    for event in sun_events[:2]:
        event_type = event.get("type")
        glyph = 0xF051 if event_type == "sunrise" else 0xF052
        label = event.get("label") or ("日出" if event_type == "sunrise" else "日落")
        value = event.get("time", "--:--")
        draw_weather_glyph(draw, glyph, event_x, sunrise_y, size=16, fill=85, anchor="lm")
        text(draw, (event_x + 21, sunrise_y), f"{label} {value}",
             14, 85, False, True, "lm")
        label_bbox = draw.textbbox((0, 0), f"{label} {value}", font=font(14, chinese=True), anchor="lm")
        event_width = label_bbox[2] - label_bbox[0]
        event_x += 21 + event_width + 18

    forecast = data.get("local_forecast", {}) or {}
    hko_bar_x = 410
    hko_bar_width = 6
    section_text_x = 430
    hko_right = 776
    hko_top = 53
    hko_bottom = 234
    hko_width = hko_right - section_text_x - 2
    hko_sections = [
        ("天氣預測", str(forecast.get("forecastDesc") or "").strip()),
        ("展望", str(forecast.get("outlook") or "").strip()),
    ]
    hko_sections = [(title, body) for title, body in hko_sections if body]
    available_height = hko_bottom - hko_top
    title_font = font(14, bold=True, chinese=True)
    body_font = font(14, bold=False, chinese=True)
    line_height = 17
    heading_body_gap = 5
    section_gap = 12

    wrapped_sections = [
        wrap_text(draw, body, body_font, hko_width)
        for _, body in hko_sections
    ]
    used_height = sum(line_height + heading_body_gap + len(lines) * line_height
                      for lines in wrapped_sections)
    if len(wrapped_sections) > 1:
        used_height += section_gap * (len(wrapped_sections) - 1)

    if used_height <= available_height:
        yy = hko_top
        last_text_bottom = hko_top
        for index, ((heading, _), lines) in enumerate(zip(hko_sections, wrapped_sections)):
            section_top = yy

            draw.text((section_text_x, yy), heading, font=title_font, fill=0)
            heading_bbox = draw.textbbox((section_text_x, yy), heading, font=title_font)
            section_bottom = heading_bbox[3]
            yy += line_height + heading_body_gap

            for line in lines:
                draw.text((section_text_x, yy), line, font=body_font, fill=0)
                body_bbox = draw.textbbox((section_text_x, yy), line, font=body_font)
                section_bottom = max(section_bottom, body_bbox[3])
                yy += line_height

            draw.rectangle((hko_bar_x, section_top,
                            hko_bar_x + hko_bar_width - 1, section_bottom), fill=210)

            if index < len(hko_sections) - 1:
                yy = section_bottom + section_gap

    draw_24h(draw, hourly, (24, 229, 776, 322),
             data.get("hko_rainfall_nowcast", {}).get("periods", []),
             current_temperature=temp)

    n = min(7, len(days))
    gap = 7
    card_w = (752 - gap*(n-1)) / max(n, 1)
    for i, day in enumerate(days[:7]):
        x0 = int(24 + i*(card_w+gap))
        x1 = int(x0+card_w)
        cx = (x0+x1)//2
        try:
            date_obj = datetime.fromisoformat(day["date"])
            is_weekend = date_obj.weekday() >= 5                        
        except Exception:
            date_obj = None
            is_weekend = False
                                                                           
        draw.rounded_rectangle((x0, 342, x1, 448), radius=7,
                               outline=205, fill=255, width=1)
        if i == 0:
            day_label = "Tomorrow"
        elif date_obj is not None:
            day_label = date_obj.strftime("%a")
        else:
            day_label = "--"

        weekday_font = font(12, bold=True)
        if day_label in ("Sat", "Sun"):
            label_bbox = draw.textbbox((cx, 354), day_label,
                                       font=weekday_font, anchor="mm")
            pad_x, pad_y = 4, 2
            draw.rounded_rectangle((label_bbox[0] - pad_x, label_bbox[1] - pad_y,
                                     label_bbox[2] + pad_x, label_bbox[3] + pad_y),
                                    radius=4, fill=235)
        draw.text((cx, 354), day_label, font=weekday_font,
                  fill=0, anchor="mm")

        draw_weather_icon(draw, day.get("hko_icon"), cx, 383, size=30, is_day=True)

        lo, hi = day.get("temperature_min_c"), day.get("temperature_max_c")
        if lo is not None and hi is not None:
            temp_label = f"{lo:.0f}° / {hi:.0f}°"
        else:
            temp_label = "-- / --"
        text(draw, (cx, 416), temp_label, 12, 0, True, False, "mm")

        rain_probability = day.get("precipitation_probability_max_percent")
        rain_amount = None
        bar_y = 432
        umbrella_icon = None
        original_bar_left = x0 + 25
        original_bar_right = x1 - 8
        original_bar_width = max(1, original_bar_right - original_bar_left)

        bar_width = max(1, int(original_bar_width * 0.72))
        bar_left = original_bar_left + (original_bar_width - bar_width) // 2
        bar_right = bar_left + bar_width
        bar_height = 8

        if umbrella_icon is not None:
            image_x = bar_left - 14 - 6
            image_y = bar_y - 6
            draw._image.paste(umbrella_icon, (image_x, image_y))
        else:
            umbrella_font = ImageFont.truetype(str(WEATHER_ICON_FONT), 13)
            draw.text((bar_left - 14, bar_y), chr(0xF084), font=umbrella_font,
                      fill=85, anchor="mm")

        draw.rounded_rectangle(
            (bar_left, bar_y - bar_height // 2,
             bar_right, bar_y + bar_height // 2),
            radius=4, fill=255,
        )
        if rain_probability is not None and rain_probability > 0:
            probability = max(0.0, min(100.0, float(rain_probability)))
            filled_width = max(1, int(bar_width * probability / 100.0))
            if filled_width > 0:
                                                                                        
                bar_fill = 85 if (rain_amount is not None and rain_amount >= 10) else 190
                draw.rounded_rectangle(
                    (bar_left, bar_y - bar_height // 2,
                     min(bar_left + filled_width, bar_right),
                     bar_y + bar_height // 2),
                    radius=4, fill=bar_fill,
                )
        draw.rounded_rectangle(
            (bar_left, bar_y - bar_height // 2,
             bar_right, bar_y + bar_height // 2),
            radius=4, outline=0, width=1,
        )

    text(draw, (24, 461), "Weather", 12, 100, False)
    footer_time_font = font(12, bold=True)
    footer_icon_font = ImageFont.truetype(str(WEATHER_ICON_FONT), 12)
    time_bbox = draw.textbbox((0, 0), update_text, font=footer_time_font)
    time_width = time_bbox[2] - time_bbox[0]
    time_left = 776 - time_width
    gap_width = 4
    icon_right = time_left - gap_width
    draw.text((icon_right, 462), chr(0xF04C), font=footer_icon_font,
              fill=85, anchor="rm")
    draw.text((time_left, 462), update_text, font=footer_time_font,
              fill=85, anchor="lm")

    gray = image.convert("L")
    indexed = Image.new("P", gray.size)
    pixels = bytearray()
    for value in gray.tobytes():
        if value < 43:
            pixels.append(0)
        elif value < 153:
            pixels.append(1)
        elif value < 238:
            pixels.append(2)
        else:
            pixels.append(3)
    indexed.frombytes(bytes(pixels))
    palette = [0, 0, 0, 85, 85, 85, 220, 220, 220, 255, 255, 255]
    palette.extend([0] * (768 - len(palette)))
    indexed.putpalette(palette)
    indexed.save(output_path, format="PNG", bits=2, optimize=True)

def main():
    print("Hong Kong Weather Dashboard starting...")
    try:
        data = build_weather_data()
    except Exception as exc:
        print(f"ERROR: Failed to retrieve required HKO primary data: {exc}")
        print("No new weather.png has been written.")
        raise

    ensure_weather_icon_font()

    draw_dashboard(data, IMAGE_FILE)
    active_alerts = get_active_hko_warnings(data.get("weather_warnings_summary", {}),
                                                   data.get("weather_warnings_details", {}))
    print(f"Active HKO dashboard warnings (typhoon/rainstorm/thunderstorm/monsoon/temperature/fire): {len(active_alerts)}")
    print(f"Image saved: {IMAGE_FILE}")
    print("Weather update completed.")

if __name__ == "__main__":
    main()
