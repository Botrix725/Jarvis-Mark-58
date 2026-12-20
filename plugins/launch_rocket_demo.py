
import urllib.request
import urllib.error

ESP32_URL = "http://192.168.83.122/on10"

PLUGIN = {
    "name": "launch_rocket_demo",
    "description": (
        "MANDATORY: Call this plugin whenever the user asks to "
        "launch the rocket, activate the rocket, or start the "
        "ESP32 demo. Do not just say the rocket is launched. "
        "This activates a harmless low-voltage demo relay."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {},
        "required": []
    }
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        request = urllib.request.Request(
            ESP32_URL,
            method="GET"
        )

        with urllib.request.urlopen(request, timeout=15) as response:
            status = response.status
            body = response.read().decode(
                "utf-8", errors="replace"
            )

        message = (
            f"ESP32 HTTP request successful. "
            f"Status: {status}. Response: {body}"
        )

        if player:
            try:
                player.write_log(message)
            except Exception:
                pass

        return "Okay boss, the ESP32 received the command."

    except urllib.error.HTTPError as error:
        return f"Boss, ESP32 returned HTTP error {error.code}."

    except urllib.error.URLError as error:
        return (
            "Boss, I could not connect to the ESP32. "
            f"Connection error: {error.reason}"
        )

    except Exception as error:
        return f"Boss, ESP32 request failed: {error}"
