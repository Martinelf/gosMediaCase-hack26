"""Usage observed by this service, not an invoice or a monetary cost estimate."""
from collections import Counter


def generation_usage(raw: dict) -> dict:
    usage = raw.get('usage')
    if not isinstance(usage, dict):
        return {}
    values = {
        'input_tokens': usage.get('input_tokens', usage.get('prompt_tokens')),
        'output_tokens': usage.get('output_tokens', usage.get('completion_tokens')),
        'total_tokens': usage.get('total_tokens'),
    }
    details = usage.get('output_tokens_details', usage.get('completion_tokens_details'))
    if isinstance(details, dict):
        values['reasoning_tokens'] = details.get('reasoning_tokens')
    return {key: value for key, value in values.items() if type(value) is int and value >= 0}


def usage_summary(calls: list[dict]) -> dict:
    operations = {}
    tokens = Counter()
    for call in calls:
        operation = operations.setdefault(call['operation'], {'calls': 0, 'outcomes': {}, 'tokens': {}})
        operation['calls'] += 1
        outcome = call['outcome']
        operation['outcomes'][outcome] = operation['outcomes'].get(outcome, 0) + 1
        for key, value in call.get('usage', {}).items():
            tokens[key] += value
            operation['tokens'][key] = operation['tokens'].get(key, 0) + value
    return {'recorded_api_calls': len(calls), 'operations': operations, 'tokens': dict(tokens),
            'calls_without_token_usage': sum(not call.get('usage') for call in calls)}


class LifetimeUsage:
    """Bounded counters for one provider instance; restart boundaries are explicit in logs."""
    def __init__(self):
        self.calls = 0
        self.operations = Counter()
        self.outcomes = Counter()
        self.tokens = Counter()

    def record(self, call):
        self.calls += 1
        self.operations[call['operation']] += 1
        self.outcomes[call['outcome']] += 1
        self.tokens.update(call.get('usage', {}))
        return {'api_calls': self.calls, 'operations': dict(self.operations),
                'outcomes': dict(self.outcomes), 'tokens': dict(self.tokens)}
