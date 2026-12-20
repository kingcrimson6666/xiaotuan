"""The built-in stdio provider's public contract, pinned by both peers."""
VERSION = "2025-11-25"
NAME = "personal-workspace"
REVISION = "1.0"
LINE = 2200000
PROVIDERS = {
    "pa_mcp_profile": "table_profile",
    "pa_mcp_actions": "extract_actions",
}


def available():
    descriptions = {
        "table_profile": "Inspect one granted UTF-8 CSV for missing, repeated and numeric data.",
        "extract_actions": "Find explicit action items and deadlines in one granted document.",
    }
    return [
        {"name": name, "description": description,
         "inputSchema": {"type": "object", "properties": {
             "text": {"type": "string", "maxLength": 1048576}},
             "required": ["text"], "additionalProperties": False},
         "annotations": {"readOnlyHint": True, "openWorldHint": False}}
        for name, description in descriptions.items()
    ]


def envelope(**values):
    return dict(jsonrpc="2.0", **values)
