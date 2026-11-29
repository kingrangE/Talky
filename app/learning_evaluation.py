"""Structured cafe judgement with server-owned evidence and completion."""

import json
from typing import Literal

from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.nodes.stt import _has_hangul
from app.errors import UserFacingError
from app.llm.factory import get_structured_llm


class Verdict(BaseModel):
    model_config = ConfigDict(extra='forbid')

    outcome: Literal['achieved', 'retry']
    action_id: str | None
    evidence: str = Field(min_length=1, max_length=4000)
    guidance: str = Field(min_length=1, max_length=400)
    suggested_expression: str | None = Field(default=None, min_length=1, max_length=180)


def evaluate(definition, transcript, language):
    if language == 'ko' or _has_hangul(transcript):
        return Verdict(outcome='retry', action_id=None, evidence=transcript,
                       guidance='이번에는 원하는 음료를 영어로 주문해 보세요.',
                       suggested_expression=definition['hints'][-1]['text'])
    instructions = (
        f"{definition['criteria']} The clerk says: {definition['line']} "
        f"Use action_id {definition['action']} for achieved and null for retry. "
        "Copy a nonempty contiguous excerpt exactly from the transcript into evidence."
    )
    from langchain_core.exceptions import OutputParserException
    try:
        with tracing_context(enabled=False):
            result = get_structured_llm(Verdict, temperature=0).invoke([
                ('system', instructions), ('human', json.dumps({'transcript': transcript}, ensure_ascii=False)),
            ])
        verdict = Verdict.model_validate(result)
    except (ValidationError, OutputParserException):
        raise UserFacingError('response_invalid') from None
    expected = definition['action'] if verdict.outcome == 'achieved' else None
    if (verdict.action_id != expected or not verdict.evidence.strip()
            or verdict.evidence not in transcript or not _has_hangul(verdict.guidance)):
        raise UserFacingError('response_invalid')
    return verdict
