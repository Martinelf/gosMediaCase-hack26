import pytest
from app.config import Settings
from app.video_models import ClipDescription

@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, yandex_api_key='test-only-key', yandex_folder_id='test-folder',
        log_file=tmp_path/'service.log', batch_runtime=tmp_path/'runtime', response_format='json_schema', vision_api='responses',
        rate_limit_per_minute=1000, max_provider_calls=5, provider_connect_retries=0,
        video_max_duration_seconds=1800,
        provider_timeout_seconds=20, provider_connect_timeout_seconds=20,
        request_timeout_seconds=60, max_queue_wait_seconds=2)

class StubProvider:
    def __init__(self): self.calls = []
    async def describe_video(self, frames, start, end, budget):
        budget.consume()
        self.calls.append('video_segment')
        return ClipDescription(description='В кадре видны цветные объекты.')

@pytest.fixture
def provider(): return StubProvider()
