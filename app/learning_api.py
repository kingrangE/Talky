"""Same-origin authenticated learning routes."""

from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app import learning, learning_levels, learning_cards, learning_review, pilot_pass
from app.learning_lesson import OPINION_REASON
from app.api import user_id
from app.learning_stage_two import Variant

router = APIRouter(prefix='/api/learning')


class Start(BaseModel):
    level: int = Field(default=1, ge=1, le=2147483646)
    lesson: str = Field(min_length=1, max_length=32)
    variant: Variant | None = None


class TextAnswer(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class Confirmation(BaseModel):
    accept: StrictBool
    transcript: str | None = Field(default=None, max_length=4000)


class VariantChoice(BaseModel):
    variant: Variant


class CardSource(BaseModel):
    model_config = ConfigDict(extra='forbid')

    attempt_id: UUID
    kind: Literal['example', 'feedback']
    source_id: str = Field(min_length=1, max_length=64)


@router.get('/cards')
def list_cards(uid: str = Depends(user_id)):
    return learning_cards.list_cards(UUID(uid))


@router.post('/cards')
def save_card(body: CardSource, request_id: UUID = Header(alias='Idempotency-Key'), uid: str = Depends(user_id)):
    return learning_cards.save(UUID(uid), body.attempt_id, body.kind, body.source_id, request_id)


@router.post('/cards/visits')
def visit_cards(uid: str = Depends(user_id)):
    return learning_review.visit(UUID(uid))


@router.put('/cards/{cid}/reviews/{rid}')
def start_card_review(cid: UUID, rid: UUID, uid: str = Depends(user_id)):
    return learning.start_card_review(UUID(uid), cid, rid)


@router.get('/cards/{cid}')
def card(cid: UUID, uid: str = Depends(user_id)):
    return learning_cards.detail(UUID(uid), cid)


@router.delete('/cards/{cid}')
def remove_card(cid: UUID, uid: str = Depends(user_id)):
    return learning_cards.remove(UUID(uid), cid)


@router.put('/stage-two/selection')
def select_variant(body: VariantChoice, uid: str = Depends(user_id)):
    return learning.select_variant(UUID(uid), body.variant)


@router.get('')
def home(uid: str = Depends(user_id)):
    return learning.home(UUID(uid))


@router.get('/reports/{level}')
def level_report(level: int = Path(ge=1, le=2147483646), uid: str = Depends(user_id)):
    return learning_levels.report(UUID(uid), level)


@router.post('/levels/{level}/retry')
def retry_level(level: int = Path(ge=2, le=2147483647), uid: str = Depends(user_id)):
    return learning_levels.retry(UUID(uid), level)


@router.get('/pilot-pass')
def my_pilot_pass(uid: str = Depends(user_id)):
    return pilot_pass.status(UUID(uid))


@router.put('/pilot-pass/starts/{rid}')
def start_pilot(rid: UUID, uid: str = Depends(user_id)):
    return learning.start(UUID(uid), rid, OPINION_REASON['lesson_id'], pilot=True)


@router.put('/starts/{rid}')
def start(rid: UUID, body: Start, uid: str = Depends(user_id)):
    return learning.start(UUID(uid), rid, body.lesson, body.variant, level=body.level)


@router.get('/attempts/{aid}')
def detail(aid: UUID, uid: str = Depends(user_id)):
    return learning.detail(UUID(uid), aid)


@router.put('/attempts/{aid}/hints/{level}')
def hint(aid: UUID, level: int = Path(ge=1, le=3), question: str | None = None, uid: str = Depends(user_id)):
    return learning.hint(UUID(uid), aid, level, question)


@router.get('/attempts/{aid}/clerk-audio')
def clerk_audio(aid: UUID, followup: bool = False, question: str | None = None, uid: str = Depends(user_id)):
    wav = learning.clerk_audio(UUID(uid), aid, followup, question)
    if wav is None:
        raise HTTPException(503, '음성을 준비 중이에요. 영어 대사를 읽거나 잠시 후 다시 재생해 주세요.')
    return Response(wav, media_type='audio/wav')


@router.put('/attempts/{aid}/turns/{rid}')
async def submit(aid: UUID, rid: UUID, request: Request, followup: bool = False, question: str | None = None,
                 review_transcript: bool = False, uid: str = Depends(user_id)):
    return await run_in_threadpool(learning.submit, UUID(uid), aid, rid, await request.body(), followup, question,
                                   review_transcript=review_transcript)


@router.put('/attempts/{aid}/turns/{rid}/text')
def submit_text(aid: UUID, rid: UUID, body: TextAnswer, question: str | None = None, uid: str = Depends(user_id)):
    return learning.submit(UUID(uid), aid, rid, body.text, question=question)


@router.put('/attempts/{aid}/followup/skip')
def skip_followup(aid: UUID, uid: str = Depends(user_id)):
    return learning.skip_followup(UUID(uid), aid)


@router.put('/attempts/{aid}/turns/{rid}/confirmation')
def confirm(aid: UUID, rid: UUID, body: Confirmation, uid: str = Depends(user_id)):
    return learning.confirm(UUID(uid), aid, rid, body.accept, body.transcript)


@router.get('/turns/{rid}')
def status(rid: UUID, uid: str = Depends(user_id)):
    return learning.status(UUID(uid), rid)
