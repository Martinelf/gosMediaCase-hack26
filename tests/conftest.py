import pytest
from app.config import Settings

@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, sber_auth_key='', service_token='', asr_token='', yandex_api_key='test-only-key', yandex_folder_id='test-folder',
        log_file=tmp_path/'service.log', runtime_dir=tmp_path/'runtime', response_format='json_schema', vision_api='responses',
        rate_limit_per_minute=1000, max_provider_calls=5, provider_connect_retries=0,
        video_max_duration_seconds=1800,
        provider_timeout_seconds=20, provider_connect_timeout_seconds=20,
        request_timeout_seconds=60, max_queue_wait_seconds=2)
