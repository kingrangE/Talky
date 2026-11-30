"""Generate a synthetic completed exam for the real recovery and report APIs."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db.models import MockExamReport, MockExamSession
from app.db.postgres import session_scope
from app.mock_exam.content import EXPECTED_LAYOUT, load_exam_set
from app.mock_exam.privacy import sign_recovery_token
from app.settings import get_settings


marker = 'QA_SYNTHETIC_EXAM_ONLY'
directory = Path('.cache/transfer-qa/sets')
assert get_settings().POSTGRES_DB == 'transfer_flow_test'
assert Path(get_settings().MOCK_EXAM_SET_DIR).resolve() == directory.resolve()
directory.mkdir(exist_ok=True)
questions = []
for number, (kind, prep, duration) in EXPECTED_LAYOUT.items():
    questions.append(dict(number=number, question_type=kind, preparation_seconds=prep,
                          response_seconds=duration, prompt=marker, direction=marker,
                          rubric_anchors=[marker], asset_id='qa' if number in (3, 4) else None,
                          group_read_seconds=45 if number == 8 else 0,
                          prompt_repeat_count=2 if number == 10 else 1,
                          information_panel=dict(title=marker, headers=['qa'], rows=[['qa']])
                          if number in (8, 9, 10) else None))
exam = dict(id='qa', version='qa', status='approved', title=marker, target=marker,
            questions=questions, assets=[dict(asset_id='qa', kind='image', local_path='unused',
            author='qa', license_name='qa')], audit=dict(generator_model='qa', reviewer_model='qa',
            prompt_version='qa', attempts=0, deterministic_checks=[], reviewer_findings=[],
            adjudication='approved', approved_by='qa', approved_at='2026-11-30'))
(directory / 'qa.json').write_text(json.dumps(exam))
load_exam_set('qa')
expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
with session_scope() as session:
    row = MockExamSession(visitor_hash='qa', exam_set_id='qa', exam_set_version='qa',
                          status='completed', current_question=11, consent_version='qa', expires_at=expiry)
    session.add(row)
    session.flush()
    session.add(MockExamReport(session_id=row.id, status='completed', scoring_version='qa',
                               scoring_profile='basic', expires_at=expiry, payload={'items': [{
                                   'question_number': 11, 'question_type': 'express_opinion', 'score': 2,
                                   'transcript': marker + '_transcript', 'evidence': [marker + '_evidence'],
                               }]}))
    token = sign_recovery_token(str(row.id), ttl_seconds=900)
print(token)
