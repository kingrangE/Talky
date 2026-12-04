import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    display_name: Mapped[str | None] = mapped_column(String(128))
    login_name: Mapped[str | None] = mapped_column(String(64), unique=True)
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True)
    google_email: Mapped[str | None] = mapped_column(String(254))
    password_hash: Mapped[str | None] = mapped_column(Text)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GoogleLoginChallenge(Base):
    __tablename__ = 'google_login_challenges'

    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PilotPass(Base):
    __tablename__ = 'pilot_passes'

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PilotPayment(Base):
    __tablename__ = 'pilot_payments'

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    payment_key: Mapped[str | None] = mapped_column(String(200))
    grant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('pilot_passes.id'), unique=True)


class LearningAttempt(Base):
    __tablename__ = 'learning_attempts'
    __table_args__ = (UniqueConstraint('user_id', 'request_id'),
                      Index('ix_learning_attempts_user_lesson', 'user_id', 'lesson', 'created_at'),
                      Index('uq_learning_stage_two_open', 'user_id', unique=True,
                            postgresql_where=text("lesson = 'cafe-stage-two' AND completed_at IS NULL")),
                      Index('ix_learning_attempts_review_card_id', 'review_card_id',
                            postgresql_where=text('review_card_id IS NOT NULL')),
                      Index('uq_learning_card_review_open', 'review_card_id', unique=True,
                            postgresql_where=text('completed_at IS NULL AND review_card_id IS NOT NULL')))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    pilot_pass_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('pilot_passes.id'), index=True)
    lesson: Mapped[str] = mapped_column(String(32))
    level: Mapped[int] = mapped_column(server_default=text("1"))
    review_card_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('learning_cards.id', ondelete='CASCADE'))
    definition: Mapped[dict] = mapped_column(JSONB)
    hint_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Keep the receipt after deletion so a delayed retry cannot recreate a deleted chat.
    transfer_conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    followup_skipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stage_two_progress: Mapped[dict | None] = mapped_column(JSONB)


class LearningLevel(Base):
    __tablename__ = 'learning_levels'
    __table_args__ = (Index('ix_learning_levels_pending', 'status', 'lease_until',
                            postgresql_where=text("status IN ('step_queued', 'step_processing')")),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    level: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), server_default='step_queued')
    attempts: Mapped[int] = mapped_column(server_default=text('0'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text('now()'))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    claims: Mapped[int] = mapped_column(server_default=text('0'))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lessons: Mapped[list | None] = mapped_column(JSONB)
    report: Mapped[dict | None] = mapped_column(JSONB)
    source: Mapped[str | None] = mapped_column(String(16))


class LearningRecommendation(Base):
    __tablename__ = 'learning_recommendations'

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    recommendation: Mapped[dict] = mapped_column(JSONB)
    selected: Mapped[str | None] = mapped_column(String(16))


class LearningCard(Base):
    __tablename__ = 'learning_cards'
    __table_args__ = (UniqueConstraint('user_id', 'expression_key'),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    expression_key: Mapped[str] = mapped_column(Text)
    expression: Mapped[str] = mapped_column(Text)
    notes: Mapped[dict] = mapped_column(JSONB)
    source: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class LearningCardSave(Base):
    __tablename__ = 'learning_card_saves'

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    source_digest: Mapped[str] = mapped_column(String(64))
    card_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))


class LearningReviewStats(Base):
    __tablename__ = 'learning_review_stats'

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    library_visits: Mapped[int] = mapped_column(server_default=text('0'))
    starts: Mapped[int] = mapped_column(server_default=text('0'))
    independent_successes: Mapped[int] = mapped_column(server_default=text('0'))


class LearningStart(Base):
    __tablename__ = 'learning_starts'

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    attempt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('learning_attempts.id', ondelete='CASCADE'), index=True)


class LearningJob:
    status: Mapped[str] = mapped_column(String(24), default='queued')
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearningTurn(LearningJob, Base):
    __tablename__ = 'learning_turns'
    __table_args__ = (UniqueConstraint('user_id', 'request_id'),
                      Index('ix_learning_turns_attempt_created', 'attempt_id', 'created_at'),
                      Index('ix_learning_turns_status_expiry', 'status', 'expires_at'))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    attempt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('learning_attempts.id', ondelete='CASCADE'))
    digest: Mapped[str] = mapped_column(String(64))
    hint_count: Mapped[int] = mapped_column()
    review_transcript: Mapped[bool] = mapped_column(Boolean, server_default=false())
    followup: Mapped[bool] = mapped_column(Boolean, server_default=false())
    question_id: Mapped[str | None] = mapped_column(String(16))
    audio_path: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(16))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB)


class LearningClerkAudio(LearningJob, Base):
    __tablename__ = 'learning_clerk_audio'

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    line: Mapped[str] = mapped_column(Text)
    definition_version: Mapped[int] = mapped_column()
    wav: Mapped[bytes | None] = mapped_column(LargeBinary)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    title: Mapped[str | None] = mapped_column(String(256))
    prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("prompt_versions.id", ondelete="SET NULL")
    )
    common_prompt_refs: Mapped[dict | None] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_conversations_user_started_id", user_id, started_at.desc(), id),)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant','system')", name="messages_role_chk"),
        CheckConstraint(
            "language IS NULL OR language IN ('ko','en')", name="messages_lang_chk"
        ),
        Index("ix_messages_conv_created", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str | None] = mapped_column(String(4))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    english_expression: Mapped[str | None] = mapped_column(Text)
    better_expression: Mapped[str | None] = mapped_column(Text)
    korean_translation: Mapped[str | None] = mapped_column(Text)
    memory_topics: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class PromptVersion(Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (
        CheckConstraint(
            "(langfuse_name IS NULL AND langfuse_version IS NULL) OR (langfuse_name IS NOT NULL AND langfuse_version IS NOT NULL AND langfuse_version > 0)",
            name="langfuse_reference_pair",
        ),
        CheckConstraint("NOT active OR user_id IS NOT NULL", name="active_prompt_has_owner"),
        Index(
            "one_active_prompt_per_user",
            "user_id",
            unique=True,
            postgresql_where="active = true",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    # NULL 소유자는 마이그레이션으로 보존한 비활성 공통 버전뿐이다.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    langfuse_name: Mapped[str | None] = mapped_column(String(512))
    langfuse_version: Mapped[int | None] = mapped_column(Integer)
    rationale: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("prompt_versions.id", ondelete="SET NULL")
    )
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    avg_rating: Mapped[float | None] = mapped_column(Numeric(3, 2))
    sample_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    summary: Mapped[str | None] = mapped_column(Text)
    strengths: Mapped[dict | None] = mapped_column(JSONB)
    weaknesses: Mapped[dict | None] = mapped_column(JSONB)
    vocab_learned: Mapped[dict | None] = mapped_column(JSONB)
    memory_topics: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Rating(Base):
    __tablename__ = "ratings"
    __table_args__ = (
        CheckConstraint("stars BETWEEN 1 AND 5", name="ratings_stars_chk"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("prompt_versions.id", ondelete="SET NULL")
    )
    stars: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    consumed_for_evolution: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class MockExamSession(Base):
    __tablename__ = "mock_exam_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','scoring','completed','abandoned','failed')",
            name="mock_exam_sessions_status_chk",
        ),
        CheckConstraint(
            "scoring_profile IN ('basic','advanced')",
            name="mock_exam_sessions_profile_chk",
        ),
        Index("ix_mock_exam_sessions_visitor_started", "visitor_hash", "started_at"),
        Index("ix_mock_exam_sessions_expires", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    visitor_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    exam_set_id: Mapped[str] = mapped_column(String(128), nullable=False)
    exam_set_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    current_question: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    scoring_profile: Mapped[str] = mapped_column(String(16), nullable=False, default="basic")
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    retry_question: Mapped[int | None] = mapped_column(SmallInteger)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    responses: Mapped[list["MockExamResponse"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    report: Mapped["MockExamReport"] = relationship(
        back_populates="session", cascade="all, delete-orphan", uselist=False
    )


class MockExamResponse(Base):
    __tablename__ = "mock_exam_responses"
    __table_args__ = (
        UniqueConstraint("session_id", "question_number", name="uq_mock_exam_response_question"),
        CheckConstraint(
            "status IN ('queued','processing','scored','no_response','technical_error','failed')",
            name="mock_exam_responses_status_chk",
        ),
        Index("ix_mock_exam_responses_expires", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mock_exam_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    question_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    encrypted_audio_path: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[str | None] = mapped_column(Text)
    audio_metrics: Mapped[dict | None] = mapped_column(JSONB)
    language_evaluation: Mapped[dict | None] = mapped_column(JSONB)
    task_evaluation: Mapped[dict | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    session: Mapped[MockExamSession] = relationship(back_populates="responses")


class MockExamReport(Base):
    __tablename__ = "mock_exam_reports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','scoring','partial','completed','failed')",
            name="mock_exam_reports_status_chk",
        ),
        Index("ix_mock_exam_reports_expires", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mock_exam_sessions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False)
    score_low: Mapped[int | None] = mapped_column(SmallInteger)
    score_high: Mapped[int | None] = mapped_column(SmallInteger)
    expected_level: Mapped[str | None] = mapped_column(String(64))
    confidence: Mapped[str | None] = mapped_column(String(16))
    scoring_profile: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    session: Mapped[MockExamSession] = relationship(back_populates="report")


class MockExamCalibrationSample(Base):
    __tablename__ = "mock_exam_calibration_samples"
    __table_args__ = (
        CheckConstraint("official_score BETWEEN 0 AND 200", name="mock_exam_official_score_chk"),
        CheckConstraint("official_score % 10 = 0", name="mock_exam_official_score_step_chk"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    official_score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    official_exam_month: Mapped[str | None] = mapped_column(String(7))
    predicted_low: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    predicted_high: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False)
    scoring_profile: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MockExamDailyAggregate(Base):
    __tablename__ = "mock_exam_daily_aggregates"
    __table_args__ = (
        UniqueConstraint("day", "scoring_profile", name="uq_mock_exam_aggregate_day_profile"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    day: Mapped[str] = mapped_column(String(10), nullable=False)
    scoring_profile: Mapped[str] = mapped_column(String(16), nullable=False)
    started_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_processing_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    score_bands: Mapped[dict | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PendingAudioDeletion(Base):
    __tablename__ = "pending_audio_deletions"

    path: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GraphSyncEvent(Base):
    __tablename__ = 'graph_sync_events'
    __table_args__ = (CheckConstraint("kind IN ('upsert','delete','topics')", name='graph_sync_kind'),
                     Index('ix_graph_sync_ready', 'available_at', 'created_at'),
                     Index('ix_graph_sync_conversation', 'conversation_id', 'created_at', 'id'))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(128))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ConversationTurn(Base):
    __tablename__ = 'conversation_turns'
    __table_args__ = (
        CheckConstraint("status IN ('queued','processing','completed','failed')", name='conversation_turn_status'),
        Index('ix_conversation_audio_expiry', 'audio_expires_at',
              postgresql_where='input_audio_path IS NOT NULL OR output_audio_path IS NOT NULL'),
        Index('ix_conversation_turn_queue', 'status', 'queue_deadline', 'created_at'),
        Index('ix_conversation_turns_conversation_created_id', 'conversation_id', 'created_at', 'id'),
        Index('one_active_conversation_turn', 'conversation_id', unique=True,
              postgresql_where="status IN ('queued','processing')"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('conversations.id', ondelete='CASCADE'), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    starter_topic: Mapped[str | None] = mapped_column(String(32))
    input_text: Mapped[str | None] = mapped_column(Text)
    input_audio_path: Mapped[str | None] = mapped_column(Text)
    output_audio_path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='queued')
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(128))
    queue_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    audio_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class PromptSnapshot(Base):
    __tablename__ = 'prompt_snapshots'
    name: Mapped[str] = mapped_column(String(512), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
