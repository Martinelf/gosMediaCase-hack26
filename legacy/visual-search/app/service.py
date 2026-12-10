import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict
from typing import Literal

from .config import Settings
from .images import PreparedImage
from .identity import grounded_person, source_support, visible_text_from_response
from .logging_config import logger, protect_text
from .models import AnalysisResult, DraftAnswer, Fact, HistoryTurn, ModelResponse, Observation, PersonNameContext, Source
from .providers import CallBudget, Provider, ProviderError, safe_url
from .quality import invalid_language_fields


def clean_strings(value):
    """Generated links are never trusted; URLs come only from the search adapters."""
    if isinstance(value, str):
        return re.sub(r'(?:https?://|www\.)[^\s<>\]\)]+', '[ссылка удалена]', value, flags=re.I)
    if isinstance(value, list):
        return [clean_strings(x) for x in value]
    if isinstance(value, dict):
        return {clean_strings(k): clean_strings(v) for k, v in value.items()}
    return value


class AnalysisService:
    def __init__(self, settings: Settings, provider: Provider):
        self.settings, self.provider = settings, provider
        self.cache: OrderedDict[str, tuple[float, AnalysisResult]] = OrderedDict()
        self.inflight: dict[str, asyncio.Task] = {}

    @staticmethod
    def check_language(value, stage):
        invalid_fields = invalid_language_fields(value)
        if invalid_fields:
            details = {'stage': stage, 'invalid_language_fields': invalid_fields}
            logger.warning('analysis.invalid_model_language', extra={'fields': details})
            error = ProviderError('invalid_model_language',
                'Модель вернула некорректный язык описания.', details=details)
            error.raw_response = value._raw_response or value.model_dump_json()
            raise error

    async def analyze(self, image: PreparedImage, question: str, named_person: str,
                      history: list[HistoryTurn], search: Literal['auto', 'on', 'off'],
                      ocr: Literal['auto', 'on', 'off'], refresh: bool, principal: str) -> AnalysisResult:
        started = time.monotonic()
        material = json.dumps([question, named_person, [x.model_dump() for x in history],
                               search, ocr, principal], ensure_ascii=False).encode()
        key = hashlib.sha256(image.data + material).hexdigest()
        now = time.monotonic()
        for stale in [k for k, (expiry, _) in self.cache.items() if expiry < now]:
            self.cache.pop(stale, None)
        if not refresh and key in self.cache:
            logger.debug('analysis.cache_hit')
            logger.info('yandex.usage_summary', extra={'fields': {'provider_calls': 0, 'cache_hit': True,
                        'recorded_api_calls': 0, 'operations': {}, 'tokens': {}}})
            self.cache.move_to_end(key)
            result = self.cache[key][1].model_copy(deep=True)
            result.cache_hit, result.provider_calls = True, 0
            result.timings_ms = {'cache': int((time.monotonic() - started) * 1000)}
            result.processing_time_ms = result.timings_ms['cache']
            return result
        if key in self.inflight:
            logger.debug('analysis.shared_request')
            logger.info('yandex.usage_summary', extra={'fields': {'provider_calls': 0, 'shared_request': True,
                        'recorded_api_calls': 0, 'operations': {}, 'tokens': {}}})
            result = (await asyncio.shield(self.inflight[key])).model_copy(deep=True)
            result.cache_hit, result.provider_calls = True, 0
            result.timings_ms = {'shared_request': int((time.monotonic() - started) * 1000)}
            result.processing_time_ms = result.timings_ms['shared_request']
            return result

        async def run():
            try:
                async with asyncio.timeout(self.settings.request_timeout_seconds):
                    result = await self._analyze(image, question, named_person, history, search, ocr)
                if self.settings.cache_ttl_seconds and result.status == 'success' and result._cacheable:
                    self.cache[key] = (time.monotonic() + self.settings.cache_ttl_seconds,
                                       result.model_copy(deep=True))
                    while len(self.cache) > self.settings.cache_max_entries:
                        self.cache.popitem(last=False)
                return result
            except TimeoutError as exc:
                raise ProviderError('request_timeout', 'Превышено общее время обработки.', 504) from exc
            finally:
                self.inflight.pop(key, None)

        task = asyncio.create_task(run())
        self.inflight[key] = task
        # Cancellation propagates for the owning request, releasing image memory and paid calls.
        try:
            return await task
        except TimeoutError as exc:
            raise ProviderError('request_timeout', 'Превышено общее время обработки.', 504) from exc

    async def _analyze(self, image, question, named_person, history, search, ocr):
        budget = CallBudget(self.settings.max_provider_calls)
        try:
            return await self._analyze_with_budget(image, question, named_person, history, search, ocr, budget)
        finally:
            logger.info('yandex.usage_summary', extra={'fields': budget.summary()})

    async def _analyze_with_budget(self, image, question, named_person, history, search, ocr, budget):
        started = time.monotonic()
        warnings, timings, model_responses = [], {}, []

        def finish(result):
            result.model_responses = model_responses
            result.warnings = list(dict.fromkeys(warnings))
            result.provider_calls = budget.used
            result.timings_ms = timings
            result.processing_time_ms = int((time.monotonic() - started) * 1000)
            logger.info('analysis.completed', extra={'fields': {
                'result_status': result.status, 'response_format': result.response_format,
                'provider_calls': budget.used, 'duration_ms': result.processing_time_ms,
                'timings_ms': timings, 'source_count': len(result.sources),
                'warning_count': len(result.warnings)}})
            return result

        async def timed(label, call):
            begin = time.monotonic()
            logger.debug('analysis.stage_started', extra={'fields': {'stage': label}})
            try:
                answer = await call
                logger.debug('analysis.stage_completed', extra={'fields': {
                    'stage': label, 'duration_ms': int((time.monotonic() - begin) * 1000)}})
                return answer
            except Exception:
                logger.exception('analysis.stage_failed', extra={'fields': {
                    'stage': label, 'duration_ms': int((time.monotonic() - begin) * 1000)}})
                raise
            finally:
                timings[label] = int((time.monotonic() - begin) * 1000)

        unstructured_vision = False
        context_failed = False
        try:
            observation = await timed('vision', self.provider.observe(image, budget))
            self.check_language(observation, 'vision')
        except ProviderError as exc:
            if not exc.raw_response:
                raise
            model_responses.append(ModelResponse(stage='vision', text=exc.raw_response, error_code=exc.code))
            warnings.append(exc.message)
            visible = visible_text_from_response(exc.raw_response) if exc.code == 'invalid_model_output' else ''
            if not visible and not named_person:
                return finish(self.text_fallback())
            # Keep the raw answer visible. Only an explicit OCR field may enter the
            # text-only name path; no inferred description, query or face-derived name.
            observation = Observation(title='Изображение', category='other',
                description='Структурированное описание недоступно.', visible_text=visible,
                contains_people=True, needs_search=False)
            unstructured_vision = True
        if observation._raw_response:
            model_responses.append(ModelResponse(stage='vision', text=observation._raw_response))
        protect_text(observation.description, observation.visible_text, *observation.visible_features)
        # Never reverse-search documents, people, events or ambiguous people flags.
        people = observation.category != 'document' and (observation.contains_people or observation.category in ('person', 'event'))
        sensitive = people or observation.category == 'document'
        evidence, recognized_text = [], observation.visible_text
        web_succeeded = False
        jobs = []
        want_search = search == 'on' or (search == 'auto' and (observation.needs_search or bool(named_person)))
        if people:
            warnings.append('Личность по лицу не определяется; обратный поиск снимков с людьми отключён.')
        if observation.category == 'document':
            warnings.append('Документ не передаётся в поисковые API.')
        # Reserve one call for the final synthesis; extra calls are bounded before scheduling.
        slots = max(0, budget.maximum - budget.used - 1)
        if self.settings.enable_ocr and ocr != 'off' and (ocr == 'on' or observation.visible_text or
                                                         observation.category == 'document'):
            jobs.append(('ocr', lambda: self.provider.ocr(image, budget)))
        if want_search and self.settings.enable_web_search:
            query = (named_person + ' биография официальный сайт') if people and named_person else observation.search_query
            if query and (not sensitive or (people and named_person)):
                jobs.append(('web_search', lambda q=query: self.provider.web_search(q, budget)))
        if want_search and self.settings.enable_reverse_search and not sensitive:
            jobs.append(('reverse_search', lambda: self.provider.reverse_search(image, budget)))
        if len(jobs) > slots:
            warnings.append('Часть инструментов пропущена из-за лимита платных обращений.')
        selected = jobs[:slots]
        answers = await asyncio.gather(*(timed(label, call()) for label, call in selected), return_exceptions=True)
        for (label, _), answer in zip(selected, answers):
            if isinstance(answer, ProviderError):
                warnings.append(f'{label}: {answer.message}')
            elif isinstance(answer, BaseException):
                if isinstance(answer, asyncio.CancelledError):
                    raise answer
                warnings.append(f'{label}: инструмент временно недоступен.')
            elif label == 'ocr':
                recognized_text = answer or recognized_text
                protect_text(recognized_text)
            else:
                evidence.extend(answer)
                web_succeeded = web_succeeded or label == 'web_search'
        person_context = None
        if people and named_person:
            person_context = PersonNameContext(name=named_person, basis='user_provided_name',
                evidence_text=named_person,
                explanation='Имя указано пользователем; личность на фотографии не подтверждена.')
        elif people and (observation.visible_text.strip() or recognized_text.strip()):
            caption_text = '\n'.join(dict.fromkeys(x for x in (observation.visible_text, recognized_text) if x.strip()))
            if budget.used < budget.maximum - 1:
                protect_text(caption_text)
                try:
                    mention = await timed('identity_context', self.provider.extract_person(caption_text, budget))
                    if mention._raw_response:
                        model_responses.append(ModelResponse(stage='identity_context', text=mention._raw_response))
                    person_context = grounded_person(mention, caption_text)
                    if person_context is None:
                        warnings.append('Однозначное имя в подписи или табличке не найдено.')
                except ProviderError as exc:
                    context_failed = True
                    warnings.append('Чтение имени из подписи недоступно: ' + exc.message)
                    if exc.raw_response:
                        model_responses.append(ModelResponse(stage='identity_context', text=exc.raw_response, error_code=exc.code))
            else:
                warnings.append('Чтение имени пропущено из-за бюджета обращений.')
            if person_context and search != 'off' and self.settings.enable_web_search:
                if budget.used < budget.maximum - 1:
                    try:
                        evidence.extend(await timed('web_search', self.provider.web_search(
                            person_context.name + ' официальный сайт', budget)))
                        web_succeeded = True
                    except ProviderError as exc:
                        context_failed = True
                        warnings.append('Проверка имени в интернете недоступна: ' + exc.message)
                else:
                    warnings.append('Проверка имени пропущена из-за бюджета обращений.')
        unique = {}
        for source in evidence:
            if (url := safe_url(source.url)) and url not in unique:
                unique[url] = source.model_copy(update={'id': f's{len(unique) + 1}'})
        evidence = list(unique.values())[:10]
        if person_context:
            source_support(person_context, evidence, web_succeeded)
            logger.info('analysis.person_context', extra={'fields': {
                'basis': person_context.basis, 'verification': person_context.verification,
                'source_count': len(person_context.source_ids)}})
        if not evidence:
            warnings.append('Внешняя проверка не выполнена или релевантные источники не найдены.')
        identity_question = not question or bool(re.search(
            r'кто|имя|личност|опозна|узна[йт]|похож|who|identif|name|recogniz', question, re.I))
        if unstructured_vision:
            result = self.text_fallback()
        elif people and not person_context and identity_question:
            # Identity questions have a deterministic answer; visible-detail follow-ups use text-only synthesis.
            result = self.fallback(observation, people=True)
            result.status = 'success' if not any(isinstance(x, BaseException) for x in answers) else 'partial'
            result.related_questions = ['Какие детали и надписи видны на фотографии?',
                                        'Что можно сказать об обстановке?']
        elif budget.used < budget.maximum:
            payload = {'observation': observation.model_dump(), 'ocr_text': recognized_text,
                       'question': question, 'named_person': named_person if people else '',
                       'person_context': person_context.model_dump() if person_context else None,
                       'history': [x.model_dump() for x in history],
                       'evidence': [x.model_dump() for x in evidence]}
            if people:
                payload['observation']['title'] = 'Человек на фотографии'
                payload['observation']['search_query'] = ''
                payload['observation']['alternatives'] = []
            try:
                draft = await timed('synthesis', self.provider.synthesize(payload, budget))
                self.check_language(draft, 'synthesis')
                if draft._raw_response:
                    model_responses.append(ModelResponse(stage='synthesis', text=draft._raw_response))
                result = AnalysisResult(**clean_strings(draft.model_dump()))
            except ProviderError as exc:
                warnings.append('Итоговое обобщение недоступно: ' + exc.message)
                if exc.raw_response:
                    model_responses.append(ModelResponse(stage='synthesis', text=exc.raw_response, error_code=exc.code))
                    result = self.text_fallback()
                else:
                    result = self.fallback(observation, people)
        else:
            warnings.append('Лимит обращений: возвращено только первичное наблюдение.')
            result = self.fallback(observation, people)

        valid = {s.id: s for s in evidence}
        cited = []
        for fact in result.facts:
            fact.source_ids = [s for s in fact.source_ids if s in valid]
            if fact.basis == 'source' and not fact.source_ids:
                fact.basis = 'hypothesis'
                warnings.append('Неподтверждённое утверждение помечено как предположение.')
            cited.extend(fact.source_ids)
        result.source_ids = list(dict.fromkeys(s for s in result.source_ids + cited + (person_context.source_ids if person_context else []) if s in valid))
        result.sources = [valid[s] for s in result.source_ids]
        if result.confidence == 'high' and (observation.confidence != 'high' or not result.sources):
            result.confidence = 'medium'
            result.confidence_reason += ' Недостаточно независимых оснований для высокой уверенности.'
        if not result.sources and observation.confidence == 'low':
            result.confidence = 'low'
        if people:
            result.person_name = person_context
            result.title = ('Фотография и справка: ' + named_person if named_person else
                            'Имя в подписи: ' + person_context.name if person_context else 'Человек на фотографии')
            result.identity_basis = person_context.basis if person_context else 'not_identified'
            note = (person_context.explanation if person_context else
                    'Личность человека по фотографии не определяется. Укажите имя или добавьте фото с читаемой подписью.')
            result.description = note + '\n\n' + result.description
            result.alternatives = []
        if context_failed or any(isinstance(x, BaseException) for x in answers):
            result.status = 'partial'
        result.recognized_text = recognized_text
        result._cacheable = not sensitive and result.response_format == 'structured'
        return finish(result)

    @staticmethod
    def text_fallback() -> AnalysisResult:
        return AnalysisResult(status='partial', response_format='text', title='Ответ модели',
            category='other', short_description='Полный ответ показан ниже без структурирования.',
            description='Ответ модели не прошёл проверку формата, языка или завершённости.',
            confidence='low', confidence_reason='Содержимое показано как получено; сведения не проверены.',
            warnings=[])

    @staticmethod
    def fallback(observation: Observation, people: bool) -> AnalysisResult:
        data = clean_strings(observation.model_dump())
        title = 'Человек на фотографии' if people else data['title']
        return AnalysisResult(status='partial', title=title, category=data['category'],
            short_description=data['description'][:600], description=data['description'],
            attributes={'видимые признаки': '; '.join(data['visible_features'])},
            confidence='low' if people else data['confidence'],
            confidence_reason=data['confidence_reason'] or 'Только первичное визуальное наблюдение.',
            alternatives=[] if people else data['alternatives'],
            facts=[Fact(text=x, basis='visible') for x in data['visible_features']])
