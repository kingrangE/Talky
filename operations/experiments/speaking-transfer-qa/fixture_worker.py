"""Run the real queues with one synthetic structured-model answer in the QA DB."""
import json

from app import learning_evaluation
from app.mock_exam.worker import main
from app.settings import get_settings


class FixtureModel:
    def invoke(self, messages):
        assert json.loads(messages[-1][1])['transcript'] == (
            'I would plant vegetables because we could share the harvest with our neighbors.'
        )
        return {'choice_category': 'vegetables', 'choice_quote': 'vegetables', 'reason_type': 'supporting',
                'reason_quote': 'we could share the harvest with our neighbors'}


assert get_settings().POSTGRES_DB == 'transfer_flow_test'
# The worker spawns a child that imports this file again.
learning_evaluation.get_structured_llm = lambda *_args, **_kwargs: FixtureModel()
if __name__ == '__main__':
    main()
