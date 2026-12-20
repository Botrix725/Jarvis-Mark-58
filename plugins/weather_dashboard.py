"""
Premium visual weather dashboard for Mark LV / JARVIS.

Save as plugins/weather_dashboard.py. Uses Open-Meteo (no API key).
IMPORTANT: Mark LV's current content panel uses QTextEdit.setPlainText().
Apply the small ui.py patch supplied with this plugin to render the HTML dashboard.
"""

import html
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

PLUGIN = {
    "name": "weather_dashboard",
    "description": (
        "Show a premium visual weather dashboard in the Mark LV user panel. "
        "Use for weather reports, current weather, temperature, Celsius, humidity, "
        "wind, rain chance, UV, sunrise, sunset, and forecast requests. "
        "Prefer this over the old weather_report action, which opens a browser. "
        "Use the requested city, or Chennai if no city is specified."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "city": {"type": "STRING", "description": "City or town; defaults to Chennai."},
            "days": {"type": "INTEGER", "description": "Forecast length from 3 to 7 days; defaults to 7."}
        },
        "required": []
    }
}

WMO = {
    0: ("CLEAR SKY", "☀"), 1: ("MAINLY CLEAR", "☀"), 2: ("PARTLY CLOUDY", "◐"),
    3: ("OVERCAST", "☁"), 45: ("FOG", "≋"), 48: ("FOG", "≋"),
    51: ("LIGHT DRIZZLE", "☂"), 53: ("DRIZZLE", "☂"), 55: ("DENSE DRIZZLE", "☂"),
    56: ("FREEZING DRIZZLE", "❄"), 57: ("FREEZING DRIZZLE", "❄"),
    61: ("LIGHT RAIN", "☂"), 63: ("RAIN", "☂"), 65: ("HEAVY RAIN", "☂"),
    66: ("FREEZING RAIN", "❄"), 67: ("HEAVY FREEZING RAIN", "❄"),
    71: ("LIGHT SNOW", "❄"), 73: ("SNOW", "❄"), 75: ("HEAVY SNOW", "❄"),
    77: ("SNOW GRAINS", "❄"), 80: ("RAIN SHOWERS", "☂"), 81: ("RAIN SHOWERS", "☂"),
    82: ("HEAVY SHOWERS", "☂"), 85: ("SNOW SHOWERS", "❄"), 86: ("SNOW SHOWERS", "❄"),
    95: ("THUNDERSTORM", "ϟ"), 96: ("THUNDERSTORM + HAIL", "ϟ"), 99: ("SEVERE STORM", "ϟ")
}

def _get_json(url):
    req = Request(url, headers={"User-Agent": "MarkLV-WeatherDashboard/1.0"})
    with urlopen(req, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))

def _weather(code):
    try:
        return WMO.get(int(code), ("CONDITIONS UNAVAILABLE", "◌"))
    except (TypeError, ValueError):
        return ("CONDITIONS UNAVAILABLE", "◌")

def _time(value):
    try:
        from datetime import datetime
        return datetime.fromisoformat(value).strftime("%I:%M %p").lstrip("0")
    except Exception:
        return "—"

def _day(value):
    try:
        from datetime import date
        return date.fromisoformat(value).strftime("%a").upper(), date.fromisoformat(value).strftime("%d %b")
    except Exception:
        return value, ""

def _num(value, suffix=""):
    return "—" if value is None else f"{value}{suffix}"

def _bar(value, maximum=100):
    try:
        pct = max(0, min(100, round(float(value) / maximum * 100)))
        return f'<div class="bar"><span style="width:{pct}%"></span></div>'
    except (ValueError, TypeError, ZeroDivisionError):
        return '<div class="bar"><span style="width:0%"></span></div>'

def _dashboard(city, days):
    geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?" + urlencode({
        "name": city, "count": 1, "language": "en", "format": "json"
    }))
    results = geo.get("results") or []
    if not results:
        raise ValueError(f"Couldn't find city '{city}'.")
    loc = results[0]
    place = loc.get("name", city)
    region = loc.get("admin1") or loc.get("country") or ""
    location_label = f"{place}, {region}" if region else place

    days = max(3, min(int(days), 7))
    query = urlencode({
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,weather_code,wind_speed_10m,pressure_msl",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max,precipitation_probability_max",
        "timezone": "auto", "forecast_days": days, "temperature_unit": "celsius", "wind_speed_unit": "kmh"
    })
    data = _get_json("https://api.open-meteo.com/v1/forecast?" + query)
    cur, daily, hourly = data["current"], data["daily"], data.get("hourly", {})
    desc, icon = _weather(cur.get("weather_code"))
    esc = lambda x: html.escape(str(x))
    temp = _num(cur.get("temperature_2m"), "°")
    feels = _num(cur.get("apparent_temperature"), "°C")
    humidity = cur.get("relative_humidity_2m")
    wind = _num(cur.get("wind_speed_10m"), " km/h")
    pressure = _num(cur.get("pressure_msl"), " hPa")
    rain_now = _num(cur.get("precipitation"), " mm")
    now = esc(cur.get("time", "Current conditions"))
    sunrise = _time((daily.get("sunrise") or [""])[0])
    sunset = _time((daily.get("sunset") or [""])[0])
    uv = (daily.get("uv_index_max") or [None])[0]

    cards = []
    for i, date in enumerate(daily.get("time", [])[:days]):
        day, date_short = _day(date)
        ddesc, dicon = _weather((daily.get("weather_code") or [None])[i])
        lo = (daily.get("temperature_2m_min") or [None])[i]
        hi = (daily.get("temperature_2m_max") or [None])[i]
        chance = (daily.get("precipitation_probability_max") or [None])[i]
        cards.append(
            '<td class="day"><div class="dayname">' + esc(day) + '</div>'
            '<div class="date">' + esc(date_short) + '</div>'
            '<div class="dayicon">' + esc(dicon) + '</div>'
            '<div class="daydesc">' + esc(ddesc) + '</div>'
            '<div class="temps"><b>' + _num(hi, '°') + '</b> <span>' + _num(lo, '°') + '</span></div>'
            '<div class="rain">💧 ' + _num(chance, '%') + '</div></td>'
        )
    cards_html = "".join(cards)

    # Simple temperature trend across available hourly data, rendered as inline SVG.
    times = hourly.get("time", [])[:12]
    temps = hourly.get("temperature_2m", [])[:12]
    if len(temps) >= 2:
        vals = [float(v) for v in temps]
        lo_v, hi_v = min(vals), max(vals)
        span = max(1, hi_v - lo_v)
        points = " ".join(
            f"{20 + i * (560 / max(1, len(vals)-1)):.1f},{105 - ((v-lo_v)/span)*65:.1f}"
            for i, v in enumerate(vals)
        )
        dots = "".join(
            f'<circle cx="{20 + i * (560 / max(1, len(vals)-1)):.1f}" cy="{105 - ((v-lo_v)/span)*65:.1f}" r="3" fill="#e5fbff"/>'
            for i, v in enumerate(vals)
        )
        labels = "".join(
            f'<text x="{20 + i * (560 / max(1, len(times)-1)):.1f}" y="127" text-anchor="middle">{esc(t.split("T")[-1][:5])}</text>'
            for i, t in enumerate(times)
        )
        chart = f'<svg viewBox="0 0 600 138" class="chart"><defs><linearGradient id="fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#32d8ff" stop-opacity=".35"/><stop offset="100%" stop-color="#32d8ff" stop-opacity="0"/></linearGradient></defs><polygon points="20,120 {points} 580,120" fill="url(#fill)"/><polyline points="{points}" fill="none" stroke="#38d9ff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>{dots}<g fill="#a8c8e6" font-size="10">{labels}</g></svg>'
    else:
        chart = '<div class="muted">Hourly temperature trend unavailable.</div>'

    # QTextEdit supports basic HTML tables, but not modern browser CSS Grid/Flexbox/SVG.
    metric_table = f'''<table width="100%" cellspacing="5" cellpadding="8"><tr>
    <td bgcolor="#0d3155"><font color="#79dfff">HUMIDITY</font><br><font color="#ffffff" size="5"><b>{esc(_num(humidity,'%'))}</b></font></td>
    <td bgcolor="#0d3155"><font color="#79dfff">WIND</font><br><font color="#ffffff" size="5"><b>{esc(wind)}</b></font></td>
    <td bgcolor="#0d3155"><font color="#79dfff">PRESSURE</font><br><font color="#ffffff" size="5"><b>{esc(pressure)}</b></font></td>
    <td bgcolor="#0d3155"><font color="#79dfff">UV MAX</font><br><font color="#ffffff" size="5"><b>{esc(_num(uv))}</b></font></td></tr></table>'''
    forecast_cells = []
    for i, date in enumerate(daily.get("time", [])[:days]):
        day, date_short = _day(date)
        ddesc, dicon = _weather((daily.get("weather_code") or [None])[i])
        lo = (daily.get("temperature_2m_min") or [None])[i]
        hi = (daily.get("temperature_2m_max") or [None])[i]
        chance = (daily.get("precipitation_probability_max") or [None])[i]
        forecast_cells.append(f'''<td bgcolor="#0d3155" align="center"><font color="#eaf7ff"><b>{esc(day)}</b></font><br><font color="#8cb8dc">{esc(date_short)}</font><br><font color="#73e3ff" size="6">{esc(dicon)}</font><br><font color="#9fe8ff">{esc(ddesc)}</font><br><font color="#ffffff"><b>{esc(_num(hi,'°'))}</b></font> <font color="#a9c7e4">{esc(_num(lo,'°'))}</font><br><font color="#67ddff">Rain {esc(_num(chance,'%'))}</font></td>''')
    html_doc = f'''<!DOCTYPE html><html><head><meta charset="utf-8"></head>
    <body bgcolor="#061a32"><table width="100%" cellpadding="10" cellspacing="0" bgcolor="#082343">
    <tr><td bgcolor="#0b2b50"><font color="#53dfff" size="2"><b>J.A.R.V.I.S. / ENVIRONMENTAL SYSTEMS</b></font><br><font color="#ffffff" size="5"><b>WEATHER · {esc(place).upper()}</b></font><br><font color="#a9c7e4">{esc(location_label)} | Local time {now}</font> <font color="#ff727e"><b> ● LIVE</b></font></td></tr>
    <tr><td><table width="100%" cellpadding="8"><tr><td width="25%" align="center"><font color="#73e3ff" size="7">{esc(icon)}</font></td><td><font color="#ffffff" size="7"><b>{esc(temp)}</b></font><font color="#9fe8ff" size="4"> °C</font><br><font color="#54dfff" size="4"><b>{esc(desc)}</b></font><br><font color="#a8c8e6">Feels like {esc(feels)}</font></td></tr></table></td></tr>
    <tr><td>{metric_table}</td></tr>
    <tr><td><font color="#61dfff" size="3"><b>FORECAST · {days} DAYS</b></font><br><br><table width="100%" cellspacing="4" cellpadding="7"><tr>{''.join(forecast_cells)}</tr></table></td></tr>
    <tr><td><table width="100%" cellspacing="5" cellpadding="8"><tr><td bgcolor="#0d3155"><font color="#79dfff">RAIN NOW</font><br><font color="#ffffff" size="4"><b>{esc(rain_now)} mm</b></font></td><td bgcolor="#0d3155"><font color="#79dfff">SUNRISE</font><br><font color="#ffffff" size="4"><b>{esc(sunrise)}</b></font></td><td bgcolor="#0d3155"><font color="#79dfff">SUNSET</font><br><font color="#ffffff" size="4"><b>{esc(sunset)}</b></font></td></tr></table></td></tr>
    <tr><td bgcolor="#071a30"><font color="#789ebd">WEATHER INTELLIGENCE MODULE | DATA: OPEN-METEO | TEMPERATURES IN °C</font></td></tr></table></body></html>'''

    spoken = f"Weather in {location_label}: {desc.lower()}, {temp} Celsius, feels like {feels}, humidity {_num(humidity, '%')}, wind {wind}."
    return html_doc, spoken, location_label

def run(parameters: dict, player=None, session_memory=None) -> str:
    city = str(parameters.get("city") or "Chennai").strip() or "Chennai"
    try:
        days = max(3, min(7, int(parameters.get("days", 7))))
    except (TypeError, ValueError):
        days = 7
    try:
        dashboard_html, spoken, location_label = _dashboard(city, days)
    except Exception as exc:
        msg = f"Sir, I couldn't load the weather dashboard: {exc}"
        if player:
            try:
                player.show_content("WEATHER DASHBOARD", msg)
                player.write_log("JARVIS: " + msg)
            except Exception:
                pass
        return msg
    if player:
        try:
            player.show_content("WEATHER DASHBOARD", dashboard_html)
        except Exception:
            pass
        try:
            player.write_log("JARVIS: " + spoken)
        except Exception:
            pass
    if session_memory:
        try:
            session_memory.set_last_search(query=f"weather in {city}", response=spoken)
        except Exception:
            pass
    return spoken
