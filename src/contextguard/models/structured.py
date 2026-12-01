"""Decode a JSON response from the model, allowing a single enclosing Markdown fence."""

import re
from typing import TypeVar

from pydantic import BaseModel

_Result = TypeVar("_Result", bound=BaseModel)
_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(?P<body>.+?)\r?\n```", re.DOTALL | re.IGNORECASE)


def parse_model_json(schema: type[_Result], content: str) -> _Result:
    text = content.strip()
    match = _FENCE.fullmatch(text)
    return schema.model_validate_json(match["body"] if match else text)
