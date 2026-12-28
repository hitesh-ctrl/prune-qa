"""Tool definitions used in tests."""

GET_WEATHER = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}


def weather_tool(note: str) -> dict:
    """The same tool with a note in its description, so the mock's log can show whether the tools were forwarded."""
    return {**GET_WEATHER, "function": {**GET_WEATHER["function"], "description": f"Get the weather for a city ({note})"}}
