"""Open the Machine Guard dashboard and read its local telemetry."""
from __future__ import annotations

import json
import math
import threading
import time

import requests

_URL = "http://10.1.60.198"
_TEMPERATURE_LIMIT = 32.0
_POLL_SECONDS = 5
_monitor_lock = threading.Lock()
_telemetry_lock = threading.Lock()
_latest_reading = None
_monitor_stop = None


PLUGIN = {
    "name": "machine_guard",
    "description": (
        "Use for 'activate Machine Guard AI', 'open Machine Guard', or 'Machine Guard status'. "
        "Use activate to open Machine Guard in the center of Jarvis and start alerts above 32 Celsius. "
        "Use temperature for 'what is the machine temperature', or 'what is the temperature' when discussing Machine Guard. "
        "Answer from the returned reading exactly once. Use status for a full report or questions about the motor, vibration, current, calibration, alarm, or recent events. Use close to leave the dashboard and stop to turn off monitoring."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {"action": {"type": "STRING", "enum": ["activate", "temperature", "status", "close", "stop"]}},
    },
}


def _read_status():
    # The ESP32 dashboard is local. A proxy would send this private request elsewhere.
    with requests.Session() as session:
        session.trust_env = False
        with session.get(_URL + "/data", timeout=(3, 4), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError("Unexpected status response")
            raw = bytearray()
            for chunk in response.iter_content(chunk_size=4096):
                raw.extend(chunk)
                if len(raw) > 32768:
                    raise ValueError("Oversized telemetry response")

    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Invalid telemetry response")
    if not isinstance(payload.get("values"), list) or not isinstance(payload.get("status"), str):
        raise ValueError("Machine Guard did not return its status and sensor values")
    return payload


def _read_telemetry(*, max_age=0):
    global _latest_reading
    # The board serves requests serially. Share a recent monitor sample with
    # voice questions and prevent a poll and a question from competing for it.
    with _telemetry_lock:
        if _latest_reading is not None:
            received, payload = _latest_reading
            if time.monotonic() - received < max_age:
                return payload
        try:
            payload = _read_status()
        except (OSError, ValueError, requests.RequestException):
            _latest_reading = None
            raise
        _latest_reading = (time.monotonic(), payload)
        return payload


def _valid_reading(value):
    return type(value) in (int, float) and abs(value) < 1e8 and math.isfinite(value)


def _temperature(payload):
    values = payload["values"]
    value = values[0] if values else None
    if _valid_reading(value) and "temperature" not in (payload.get("simulated") or ()):
        return value
    return None


def _text(value, limit=180):
    return " ".join(value.split())[:limit].rstrip(".") if isinstance(value, str) else ""


def _summarize(payload):
    summary = [f"Machine Guard reports {_text(payload['status'], 100) or 'status unavailable'}."]
    temperature = _temperature(payload)
    summary.append(f"Live temperature {temperature:.2f} degrees Celsius."
                   if temperature is not None else "Live temperature unavailable.")
    motor = _text(payload.get("motor"), 80)
    if motor:
        summary.append(f"Motor status {motor.lower()}.")
    if "alarm" in payload:
        summary.append("Board alarm is active." if payload["alarm"] else "Board alarm is off.")

    simulated = payload.get("simulated") or []
    readings = payload["values"][1:]
    fields = (("vibration_g", "vibration", "g RMS", 4),
              ("current_A", "motor current", "amps", 3),
              ("output_V", "output", "volts", 3))
    for index, (key, label, unit, precision) in enumerate(fields):
        value = readings[index] if index < len(readings) else None
        category = "Simulated" if key in simulated else "Displayed"
        summary.append(f"{category} {label} {value:.{precision}f} {unit}."
                       if _valid_reading(value) else f"{category} {label} unavailable.")
    for key, label, unit, precision in (
        ("live_vibration_g", "Live vibration", "g", 4),
        ("live_current_A", "Live current", "amps", 3),
        ("adc", "ADC input", "millivolts", 0),
    ):
        value = payload.get(key)
        if key in payload:
            summary.append(f"{label} {value:.{precision}f} {unit}."
                           if _valid_reading(value) else f"{label} unavailable.")
    if _valid_reading(payload.get("t")):
        summary.append(f"Dashboard demo temperature limit {payload['t']:g} degrees Celsius.")
    if _valid_reading(payload.get("v")):
        summary.append(f"Dashboard demo vibration limit {payload['v']:g} g RMS.")
    if "green" in payload:
        summary.append("Green indicator is on." if payload["green"] else "Green indicator is off.")
    for key, label in (("cal", "Calibration"), ("why", "Status detail")):
        value = _text(payload.get(key))
        if value:
            summary.append(f"{label}. {value}.")
    events = payload.get("events")
    if isinstance(events, list):
        recent = [_text(event, 100) for event in events[:10]]
        recent = [event for event in recent if event]
        if recent:
            summary.append("Recent events. " + ". ".join(recent) + ".")
    return summary


def _announce(player, message):
    log = getattr(player, "write_log", None)
    if callable(log):
        log("SYS: " + message)
    speak = getattr(player, "request_say", None)
    if callable(speak):
        speak("[SYSTEM] Give this Machine Guard temperature alert once in Jarvis's voice: " + message)


def _answer(action):
    try:
        payload = _read_telemetry(max_age=_POLL_SECONDS)
    except (OSError, ValueError, requests.RequestException):
        return "Machine Guard isn't responding. The live reading is unavailable."
    if action == "status":
        return " ".join(_summarize(payload))
    value = _temperature(payload)
    return (f"The live machine temperature is {value:.2f} degrees Celsius."
            if value is not None else "The machine's live temperature is unavailable.")


def is_monitoring():
    with _monitor_lock:
        return _monitor_stop is not None


def _monitor(player, stop, show):
    above_limit = False
    feed_unavailable = False
    while not stop.is_set():
        try:
            payload = _read_telemetry()
        except (OSError, ValueError, requests.RequestException):
            if not feed_unavailable and not stop.is_set():
                show('offline', None)
                log = getattr(player, "write_log", None)
                if callable(log):
                    log("SYS: Machine Guard telemetry is unavailable. Waiting to reconnect.")
            feed_unavailable = True
        else:
            if stop.is_set():
                return
            temperature = _temperature(payload)
            details = _summarize(payload)
            show("reading", {"telemetry": payload, "details": details[2:],
                             "above_limit": temperature is not None and temperature > _TEMPERATURE_LIMIT})
            if temperature is not None:
                above_now = temperature > _TEMPERATURE_LIMIT
                if above_now and not above_limit:
                    _announce(player, f"Machine Guard temperature alert. Live temperature is {temperature:.2f} degrees Celsius, above 32.")
                above_limit = above_now
            feed_unavailable = False
        stop.wait(_POLL_SECONDS)


def run(parameters, player=None, session_memory=None):
    global _monitor_stop
    action = (parameters or {}).get("action", "activate")
    show = getattr(player, "show_machine_guard", None)
    if action in ("temperature", "status"):
        return _answer(action)
    if action == "close":
        if callable(show):
            show("close", None)
        return "Closing the Machine Guard dashboard."
    with _monitor_lock:
        if action == "stop":
            if _monitor_stop is not None:
                _monitor_stop.set()
                _monitor_stop = None
            if callable(show):
                show("stopped", None)
            return "Machine Guard temperature monitoring is off."
        if action != "activate":
            return "Say activate Machine Guard AI, read the machine temperature, or stop Machine Guard monitoring."
        if not callable(show):
            return "Machine Guard needs the Jarvis desktop window."
        show("open", None)
        if _monitor_stop is not None:
            return "Machine Guard is open and monitoring the temperature."
        show("connecting", None)
        stop = threading.Event()
        threading.Thread(target=_monitor, args=(player, stop, show), daemon=True,
                         name="machine-guard-status").start()
        _monitor_stop = stop
    return "Opening Machine Guard inside Jarvis and monitoring for temperatures above 32 degrees Celsius."
