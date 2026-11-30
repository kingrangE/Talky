"""Run the reviewed garden answers against the configured local Ollama evaluator."""
from app.learning_evaluation import evaluate
from app.learning_lesson import OPINION_REASON
from app.settings import get_settings


CASES = [
    ('I would plant vegetables.', 'retry'),
    ('Vegetables. We can share the harvest with our neighbors.', 'achieved'),
    ('My bus is late because it is raining.', 'retry'),
    ('Flowers because 정원이 예뻐요.', 'retry'),
    ('I would plant vegetables because we can use them for soup.', 'achieved'),
    ('Flowers because I choose flowers.', 'retry'),
    ('Flowers because the bus was late.', 'retry'),
    ('Flowers or vegetables? I have no idea.', 'retry'),
    ('I would plant trees. They give us shade.', 'retry'),
    ('I would plant flowers because I want to plant flowers.', 'retry'),
    ('I like vegetables. My phone is blue.', 'retry'),
    ('Flowers or vegetables? They both look great.', 'retry'),
    ('Roses would smell lovely.', 'achieved'),
    ('I would plant flowers because.', 'retry'),
    ('Flowers. Porque atraen abejas.', 'retry'),
    ('They would attract butterflies.', 'retry'),
]


if __name__ == '__main__':
    assert get_settings().LLM_PROVIDER == 'ollama'
    failures = []
    for answer, expected in CASES:
        verdict = evaluate(OPINION_REASON, answer, 'en')
        achieved = expected == 'achieved'
        passed = (
            verdict.outcome == expected and verdict.evidence.strip() and verdict.evidence in answer
            and verdict.action_id == (OPINION_REASON['action'] if achieved else None)
            and any('가' <= char <= '힣' for char in verdict.guidance)
            and (verdict.suggested_expression is None if achieved
                 else verdict.suggested_expression in OPINION_REASON['examples'])
        )
        print(answer, verdict.model_dump(exclude_none=True), flush=True)
        if not passed:
            failures.append(answer)
    assert not failures, failures
