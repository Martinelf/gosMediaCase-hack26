import io

import pytest
from PIL import Image

from app.config import Settings
from app.models import DraftAnswer, Fact, Observation, Source
from app.providers import ProviderError


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, yandex_api_key='test-only-key', yandex_folder_id='test-folder',
                    rate_limit_per_minute=1000, log_file=tmp_path / 'service.log', response_format='json_schema',
                    vision_api='responses',vision_max_output_tokens=4096,answer_max_output_tokens=6144,
                    max_upload_mb=10,max_image_pixels=20000000,max_image_edge=2048,
                    max_concurrency=3,max_provider_calls=5,provider_timeout_seconds=20,
                    provider_connect_timeout_seconds=20,provider_connect_retries=0,
                    request_timeout_seconds=60,max_queue_wait_seconds=2)


@pytest.fixture
def image_bytes():
    stream = io.BytesIO()
    Image.new('RGB', (160, 120), '#5a7651').save(stream, 'PNG')
    return stream.getvalue()


class StubProvider:
    """Deterministic contract fixture. This is NOT a recognition model."""
    def __init__(self):
        self.calls = []
        self.payload = None
        self.failure = None
        self.observation = Observation(title='Volkswagen Golf, предположительно VII GTI', category='vehicle',
            description='Белый хетчбэк с эмблемой VW и красной полосой на решётке.',
            visible_features=['Эмблема VW', 'Красная полоса на решётке'], contains_people=False,
            confidence='medium', confidence_reason='Видны характерные элементы, поколение требует проверки.',
            search_query='Volkswagen Golf VII GTI отличительные признаки')
        self.draft = DraftAnswer(title='Предположительно Volkswagen Golf VII GTI', category='vehicle',
            short_description='Белый хетчбэк Volkswagen.', description='Версия требует сопоставления деталей.',
            confidence='medium', confidence_reason='Есть характерные детали и поисковый источник.',
            facts=[Fact(text='У GTI есть красная полоса на решётке.', basis='source', source_ids=['s1'])],
            source_ids=['s1'], related_questions=['Какие признаки указывают на GTI?'])

    def called(self, label, budget):
        budget.consume()
        self.calls.append(label)
        if self.failure == label:
            raise ProviderError('test_unavailable', 'Тестовая недоступность инструмента.', 503)

    async def observe(self, image, budget):
        self.called('vision', budget)
        return self.observation.model_copy(deep=True)

    async def synthesize(self, data, budget):
        self.called('synthesis', budget)
        self.payload = data
        return self.draft.model_copy(deep=True)

    async def ocr(self, image, budget):
        self.called('ocr', budget)
        return 'Тестовый текст 123'

    async def web_search(self, query, budget):
        self.called('web_search', budget)
        self.query = query
        return [Source(id='', title='Источник о Golf', url='https://www.volkswagen-newsroom.com/en/golf-gti-3607',
                       kind='web', snippet='GTI — спортивная версия Golf.')]

    async def reverse_search(self, image, budget):
        self.called('reverse_search', budget)
        return [Source(id='', title='Похожее изображение', url='https://commons.wikimedia.org/wiki/Volkswagen_Golf_VII',
                       kind='reverse_image', snippet='Похожий автомобиль.')]


@pytest.fixture
def provider():
    return StubProvider()
