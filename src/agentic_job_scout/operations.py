"""Operations Job Scout offers, and the input each accepts.

``feedback`` and ``tracked`` are filled in by the platform, never by hand: the
jobs you saved or dismissed (to personalise ranking) and the jobs on your
application tracker (to check for closures, edits, deadlines and follow-ups).
"""

from __future__ import annotations

from typing import Any

SERVICE_ID = "job-scout"
SUPPORTED_OPERATIONS = ["collect_and_report", "analyze_posting", "prepare_application"]

_FEEDBACK_SIGNAL = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title"],
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 500},
        "text": {"type": "string", "maxLength": 4000},
    },
}

_TRACKED_JOB = {
    "type": "object",
    "additionalProperties": True,
    "required": ["item_id", "status"],
    "properties": {
        "item_id": {"type": "string", "maxLength": 200},
        "status": {"type": "string", "maxLength": 40},
        "status_since": {"type": ["string", "null"], "maxLength": 40},
        "deadline_at": {"type": ["string", "null"], "maxLength": 40},
    },
}

OPERATION_INPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "collect_and_report": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "max_items": {
                "type": "integer",
                "minimum": 1,
                "maximum": 40,
                "description": "Cap on jobs in this report (never above ranking.max_items).",
            },
            "feedback": {
                "type": "object",
                "additionalProperties": False,
                "description": "Supplied by the platform: jobs you saved or dismissed.",
                "properties": {
                    "liked": {"type": "array", "maxItems": 50, "items": _FEEDBACK_SIGNAL},
                    "disliked": {"type": "array", "maxItems": 50, "items": _FEEDBACK_SIGNAL},
                },
            },
            "tracked": {
                "type": "array",
                "maxItems": 200,
                "description": "Supplied by the platform: jobs on your application tracker.",
                "items": _TRACKED_JOB,
            },
        },
    },
    "analyze_posting": {
        "type": "object",
        "additionalProperties": False,
        "title": "Analyze a posting",
        "description": "Paste a link to any job posting (or its text) for a full brief.",
        "properties": {
            "url": {
                "type": "string",
                "format": "uri",
                "maxLength": 2000,
                "title": "Link to the posting",
            },
            "text": {
                "type": "string",
                "maxLength": 40000,
                "title": "…or paste the posting text",
            },
            "company": {"type": "string", "maxLength": 200, "title": "Company (for pasted text)"},
            "title": {"type": "string", "maxLength": 300, "title": "Job title (for pasted text)"},
        },
        "anyOf": [{"required": ["url"]}, {"required": ["text"]}],
    },
    "prepare_application": {
        "type": "object",
        "additionalProperties": False,
        "title": "Prepare application",
        "description": "Draft a cover letter, résumé bullets and form answers for one job.",
        "properties": {
            "item_id": {"type": "string", "maxLength": 200, "title": "Job"},
            "source_url": {"type": "string", "format": "uri", "maxLength": 2000},
            "materials": {
                "type": "array",
                "maxItems": 4,
                "title": "Extra material (project notes, a past cover letter…)",
                "items": {"type": "string", "maxLength": 6000},
            },
        },
        "anyOf": [{"required": ["item_id"]}, {"required": ["source_url"]}],
    },
}
