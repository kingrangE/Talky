"""Same-origin authenticated learning routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app import learning
from app.api import user_id
from app.learning_stage_two import Variant

router = APIRouter(prefix='/api/learning')


class Start(BaseModel):
    lesson: str = Field(min_length=1, max_length=32)
    variant: Variant | None = None


class Confirmation(BaseModel):
    accept: StrictBool


class VariantChoice(BaseModel):
    variant: Variant


@router.put('/stage-two/selection')
def select_variant(body: VariantChoice, uid: str = Depends(user_id)):
    return learning.select_variant(UUID(uid), body.variant)


@router.get('')
def home(uid: str = Depends(user_id)):
    return learning.home(UUID(uid))


@router.put('/starts/{rid}')
def start(rid: UUID, body: Start, uid: str = Depends(user_id)):
    return learning.start(UUID(uid), rid, body.lesson, body.variant)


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
                 uid: str = Depends(user_id)):
    return await run_in_threadpool(learning.submit, UUID(uid), aid, rid, await request.body(), followup, question)


@router.put('/attempts/{aid}/followup/skip')
def skip_followup(aid: UUID, uid: str = Depends(user_id)):
    return learning.skip_followup(UUID(uid), aid)


@router.put('/attempts/{aid}/turns/{rid}/confirmation')
def confirm(aid: UUID, rid: UUID, body: Confirmation, uid: str = Depends(user_id)):
    return learning.confirm(UUID(uid), aid, rid, body.accept)


@router.get('/turns/{rid}')
def status(rid: UUID, uid: str = Depends(user_id)):
    return learning.status(UUID(uid), rid)
