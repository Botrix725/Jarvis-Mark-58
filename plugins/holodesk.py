"""Voice and text commands for the native HoloDesk workbench and dashboard."""

_MESSAGES = {
    "open": "Opening the HoloDesk workbench in fullscreen.",
    "close": "Closing HoloDesk and returning to the Arc Reactor.",
    "workbench": "Showing the HoloDesk assembly workbench.",
    "dashboard": "Showing the HoloDesk clock, reminders, timers and news.",
    "explode": "Separating the assembly parts.",
    "assemble": "Bringing the assembly back together.",
    "reset_view": "Resetting the HoloDesk model view.",
    "return_part": "Returning the isolated part to the assembly.",
    "rotate_left": "Turning the assembly left.",
    "rotate_right": "Turning the assembly right.",
    "load": "Opening the model picker for OBJ and STL files.",
}

PLUGIN = {
    "name": "holodesk",
    "description": (
        "Open or close Jarvis HoloDesk, the in-window camera and hand-gesture workspace. "
        "Say 'open HoloDesk' for the fullscreen 3D model workbench, or 'show the HoloDesk dashboard' "
        "for the clock, reminders, timers, news and radial hand menus. Send 'explode the "
        "assembly', 'assemble it', 'rotate left/right', 'reset the model view', 'return the "
        "isolated part' and 'load a CAD model' to this tool when referring to HoloDesk."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": list(_MESSAGES)},
        },
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    control = getattr(player, "show_holodesk", None)
    if not callable(control):
        return "HoloDesk needs the Jarvis desktop window."
    action = (parameters or {}).get("action", "open")
    if action not in _MESSAGES:
        return "Say open HoloDesk, show the HoloDesk dashboard, or close HoloDesk."
    try:
        control(action != "close", "workbench" if action == "open" else action)
    except Exception as error:
        return f"I couldn't change HoloDesk: {error}"
    return _MESSAGES[action]

