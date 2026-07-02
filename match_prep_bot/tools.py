"""Tool schema exposed to Claude. The model acts ONLY through these."""

TOOLS = [
    {
        "name": "press_button",
        "description": (
            "Press a button currently visible on screen. Identify it by the numeric 'id' from "
            "the latest state's 'actions' list. Only ids present in the current actions list are "
            "valid. Pressing performs a real UI click in the game."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "action id from the current actions list"},
                "label": {"type": "string", "description": "the button's label (for the log)"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "wait",
        "description": (
            "Wait, then re-read state. Use when the screen is busy (state.busy true), a match is "
            "loading/simulating, or no useful action is available yet."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "seconds": {"type": "number", "description": "1-10 seconds to wait before re-reading state"},
                "reason": {"type": "string"},
            },
            "required": ["seconds", "reason"],
        },
    },
    {
        "name": "finish",
        "description": (
            "End the run. Call when the goal is reached (success=true) or when it cannot be "
            "progressed (success=false), e.g. no free matches and not enough gold. Triggers the "
            "email report."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "summary": {
                    "type": "string",
                    "description": "final outcome, the key metrics for this task, and any blocker",
                },
            },
            "required": ["success", "summary"],
        },
    },
]
