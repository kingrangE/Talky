"""한국어·한영 혼합 입력 → 영어 응답 + 전체 발화의 원어민 영어 표현."""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.nodes.better_expr import ExpressionNote
from app.agents.state import GraphState
from app.llm.factory import get_structured_llm
from app.llm.prompt_registry import builtin_text, invoke_with_prompt
from app.llm.conversation_style import FRIENDLY_REPLY_STYLE, NATIVE_ENGLISH_STYLE, rewrite_fidelity
from app.llm.rewrite_protection import prepare_rewrite, repair_notes, restore_rewrite
from app.runtime import bounded_messages

KO_COACH_SUFFIX = builtin_text("talky/ko-coach")

MEMORY_HEADER = "\n\n[참고할 이전 대화 메모리]\n"


class KoCoachOutput(BaseModel):
    reply: str = Field(description="native English conversational reply")
    english_expression: str = Field(
        description="The user's ENTIRE latest message rewritten in natural English, including both English and Korean portions. Preserve all supported facts, subjects, comparisons, time, quantity, negation and uncertainty. Never invent technical names or skills to replace unclear fragments. Copy protected name markers exactly; do not infer their meaning."
    )
    note: ExpressionNote = Field(description='Full Korean translation of english_expression, with optional learning points.')


def _build_messages(state: GraphState) -> list:
    suffix = state.get("common_prompt_texts", {}).get("talky/ko-coach", KO_COACH_SUFFIX)
    system = state["system_prompt"] + "\n\n" + suffix
    system += ('\n\nRewrite every clause of the latest message as natural spoken English in english_expression. '
               'Include and polish any English already present. Preserve the order, facts and intent. '
               'Use history only for context. Continue the conversation separately in reply.')
    system += NATIVE_ENGLISH_STYLE + FRIENDLY_REPLY_STYLE
    system += "\n\nReturn a separate note object even if an older prompt lists only two fields. Its translation must be the natural Korean meaning of the entire english_expression. Its explanations may be empty if there is no useful learning point. Otherwise briefly explain meaningful patterns from the actual English wording in Korean, prioritizing tense, aspect and voice."
    system += rewrite_fidelity(speech=bool(state.get('audio_bytes')))
    if state.get('_rewrite_names'):
        system += '\nLiteral name key (for grammar and pronunciation only): ' + json.dumps(state['_rewrite_names'], ensure_ascii=False)
        system += '\nMandatory copy counts in the English rewrite: ' + json.dumps({marker:state['user_text'].count(marker) for marker in state['_rewrite_names']})
        system += '\nCopy each occurrence in its original clause. Do not turn repeated named subjects into pronouns: the learner may be comparing their own app with a different named app, and a pronoun changes whose facts are stated. Never translate or identify an unfamiliar literal name. Preserve its marker even in needs_improvement=false output.'


    msgs = [SystemMessage(content=system)]
    for m in state.get("history", []):
        if m["role"] == "user":
            msgs.append(HumanMessage(content=m["content"]))
        elif m["role"] == "assistant":
            msgs.append(AIMessage(content=m["content"]))
    msgs.append(HumanMessage(content=state["user_text"]))
    return msgs


def ko_coach_node(state: GraphState) -> dict:
    prepared = prepare_rewrite(state)
    llm = get_structured_llm(KoCoachOutput)
    messages = bounded_messages(_build_messages(prepared.state),
                                memory=state.get("retrieved_memory"), memory_header=MEMORY_HEADER)
    out: KoCoachOutput = invoke_with_prompt(llm, messages, state, "talky/ko-coach")
    out = restore_rewrite(out, prepared)
    feedback = f"**{out.english_expression}**\n\n{out.note.as_bullets()}"
    if prepared.repairs:
        feedback += "\n" + repair_notes(prepared)
    return {
        "ai_reply": out.reply,
        "english_expression": out.english_expression,
        "better_expression": feedback,
    }
