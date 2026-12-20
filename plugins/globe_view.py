"""Open the embedded Earth workspace and look up nearby aircraft on demand."""
from __future__ import annotations

import threading

import requests

from core.geography import coordinate, km_between

PLUGIN = {
    "name": "globe_view",
    "description": (
        "Controls Earth's interactive globe inside Jarvis. Use globe for 'open the globe view', "
        "satellite for 'open the satellite view' (natural-color satellite imagery), close to return "
        "to the Arc Reactor, and aircraft for 'any aircraft flying above me', 'what planes are overhead', "
        "or nearby live flights. For 'above me' leave location fields empty to use an approximate location "
        "from the internet connection. For a named place pass city. Pass coordinates only when supplied."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["globe", "satellite", "close", "aircraft"]},
            "city": {"type": "STRING", "description": "Optional city or place name for an aircraft lookup."},
            "latitude": {"type": "NUMBER", "description": "Optional latitude for an aircraft lookup."},
            "longitude": {"type": "NUMBER", "description": "Optional longitude for an aircraft lookup."},
        },
        "required": ["action"],
    },
}

_RADIUS_NM = 6
_RADIUS_KM = _RADIUS_NM * 1.852
_lookup_lock = threading.Lock()


def _get_json(url):
    response = requests.get(url, timeout=(4, 6), headers={"Accept": "application/json"})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Unexpected location or aircraft feed response.")
    return data


def _flight_location(parameters):
    lat, lon = parameters.get("latitude"), parameters.get("longitude")
    if lat is not None or lon is not None:
        return coordinate(lat, lon), "the selected coordinates"
    city = str(parameters.get("city") or "").strip()
    if city:
        from core.weather_met import place_of

        place = place_of(city[:120])
        return coordinate(place["lat"], place["lon"]), place["name"]
    ip_location = _get_json("https://ipinfo.io/json")
    center = coordinate(*ip_location["loc"].split(","))
    city = ip_location.get("city") or ""
    label = f"{city} (approximate IP location)" if city else "your approximate IP location"
    return center, label


def _nearby_aircraft(center):
    lat, lon = center
    data = _get_json(f"https://api.adsb.lol/v2/point/{lat:.3f}/{lon:.3f}/{_RADIUS_NM}")
    aircraft = data.get("ac")
    if not isinstance(aircraft, list):
        raise ValueError("Unexpected aircraft feed response.")
    results = []
    for item in aircraft:
        try:
            point = coordinate(item.get("lat"), item.get("lon"))
            altitude = float(item.get("alt_baro", item.get("alt_geom")))
            age = float(item.get("seen_pos", 999))
        except (AttributeError, ValueError, TypeError):
            continue
        distance = km_between(center, point)
        if not (0 < altitude < 100_000 and 0 <= age <= 60 and distance <= _RADIUS_KM):
            continue
        call = str(item.get("flight") or "").strip()
        ident = call or item.get("r") or item.get("hex") or "Unidentified"
        model = str(item.get("desc") or item.get("t") or "").strip()
        results.append({"id": str(ident), "model": model, "distance": distance,
                        "altitude": round(altitude), "point": point})
    return sorted(results, key=lambda row: row["distance"])


def _describe(rows, place):
    if not rows:
        return f"No recent airborne aircraft were reported within about 11 kilometers of {place}."
    count = len(rows)
    noun = "aircraft was" if count == 1 else "aircraft were"
    closest = []
    for row in rows[:4]:
        ident = row["id"] + (f" ({row['model']})" if row["model"] else "")
        closest.append(f"{ident} at {row['altitude']:,} feet, {row['distance']:.1f} kilometers away")
    return (f"{count} {noun} reported within about 11 kilometers of {place}. "
            f"{'Closest: ' if count > 4 else ''}" + ". ".join(closest) + ".")


def _lookup(player, parameters):
    center = None
    rows = []
    try:
        try:
            center, place = _flight_location(parameters)
            center = tuple(round(value, 3) for value in center)
        except (requests.RequestException, KeyError, TypeError, ValueError, RuntimeError):
            message = ("I couldn't locate that area. Tell me your city or select a point "
                       "on the globe and choose Flights near center.")
        else:
            try:
                rows = _nearby_aircraft(center)
                message = _describe(rows, place)
            except (requests.RequestException, ValueError):
                message = f"The live aircraft feed was unavailable for {place}. Try again later."
        player.show_globe("flights", {"point": center, "message": message, "aircraft": rows})
        player.write_log("SYS: " + message)
        speak = getattr(player, "request_say", None)
        if callable(speak):
            speak("[SYSTEM] Read the completed aircraft lookup aloud. " + message)
    finally:
        _lookup_lock.release()


def run(parameters, player=None, session_memory=None):
    show = getattr(player, "show_globe", None)
    if not callable(show):
        return "This view needs the Jarvis desktop app."
    params = parameters or {}
    action = params.get("action", "globe")
    try:
        if action == "aircraft":
            if not _lookup_lock.acquire(blocking=False):
                return "I'm already checking nearby aircraft."
            try:
                show("checking", None)
                threading.Thread(target=_lookup, args=(player, dict(params)),
                                 daemon=True, name="nearby-aircraft").start()
            except Exception:
                _lookup_lock.release()
                raise
            if params.get("city") or params.get("latitude") is not None:
                return "Checking live aircraft near that location."
            return "Checking live aircraft near your approximate internet location."
        if action in ("globe", "satellite", "close"):
            show(action, None)
            return {
                "globe": "Opening the globe view inside Jarvis.",
                "satellite": "Opening the satellite view inside Jarvis.",
                "close": "Returning from Earth view to the Arc Reactor.",
            }[action]
        return "Say open globe view, open satellite view, or check aircraft above me."
    except Exception as error:
        return f"Earth view could not complete that action: {error}"

