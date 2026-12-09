# Контракт AI, версия 1.0

URL внутри Compose: `http://ai-service:8001`, локально: `http://localhost:8001`. JSON/UTF-8. Источник схем: `backend/schemas.py`, экспорт: `python -m backend.export_contracts`; полные запросы и ответы в `*.schema.json`. Новые эндпоинты сверены с неизменённой веткой `ai-service` и проверены HTTPX/ASGI-интеграционными тестами.

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | /health | Доступность, версия, режим mock/real |
| POST | /extract-criteria | Совместимый краткий формат (не используется новым workflow) |
| POST | /extract-criteria-details | Требования, помесячный график, подтверждающие факты |
| POST | /check-documents | Документы и финансовые расчёты |
| POST | /analyze-media | Один медиафайл |
| POST | /check-batch | Комплект: уникальные количество/хронометраж, дубликаты, период |

Запросы синхронные, Backend вызывает их в фоне. Таймаут `AI_TIMEOUT_SEC=900`. HTTP-ошибки и ошибки JSON-валидации показываются пользователю, допускается повтор. Сервис возвращает JSON `detail` для HTTP 4xx/5xx. Дополнительные поля запрещены. Ответы содержат `contract_version=1.0` (при отсутствии применяется default совместимости).

## Пути, величины, доказательства

`file_path` относительно общего `storage/`, разделитель `/`, например `reports/<uuid>/<uuid>.mp4`. Абсолютные и выходящие за storage пути не допускаются. Исходные имена передаются отдельно. Секунды используются для длительностей, нормативов и таймкодов. `null` — неизвестное, ноль — известный ноль.

Форматы `extended/news/thematic/other`; документы `regulation/agreement/project/report/financial`. Результаты `passed/violation/review/error`. Отсутствие анализа не считается успехом. `checks[].reference` связывает вывод с документом, пунктом/страницей и цитатой; `timestamp` и `quote` — с записью. `transcript` содержит интервалы речи.

## Годовой и месячный планы

`DetailedExtract.criteria.material_count/total_duration_sec` — годовой план. `monthly_schedule` имеет строки месяцев `"1"`…`"12"`, в каждой — явные значения по форматам и `total`; например `{"1":{"extended":4,"news":5,"thematic":1,"total":10}}`. Неизвестные клетки — `null`. При явном месячном хронометраже допускается ключ `total_duration_sec`; текущая реализация извлечения может его не возвращать, тогда норматив неизвестен. `facts` содержит JSON-текст значения и `reference`. Полный ответ сохраняется.

Workflow вызывает `/extract-criteria-details` вместо повторных запросов обоих extraction-endpoints. Backend преобразует общий формат в `Criteria` для `/check-documents` и `/analyze-media`, сохраняя ссылки из фактов. Минимальный хронометраж формата передаётся в `AnalyzeRequest.min_duration_sec`.

Подтверждение в **API приложения** `POST /api/reports/{id}/confirm`:

```json
{
  "criteria": {
    "region":"Красноярский край", "year":2026,
    "material_count":145, "total_duration_sec":21300,
    "min_duration_by_type":{"extended":140,"news":70,"thematic":660},
    "topics":[], "references":[]
  },
  "monthly_plan":{"material_count":10,"total_duration_sec":null,"confirmed":true}
}
```

`criteria` — годовой план; `monthly_plan` — только месяц самого отчёта. Без `monthly_plan` он по умолчанию неизвестен и не подтверждён. Подтверждение общих критериев не подтверждает месячные автоматически. Месячный хронометраж не получается делением годового или умножением минимумов форматов.

## Групповая проверка

`/check-batch` использует `GroupRequest` реального сервиса:

```json
{
  "materials":[{
    "file_path":"reports/123/video.mp4",
    "sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "duration_sec":125, "declared_duration_sec":null,
    "published_on":null, "status":"passed"
  }],
  "planned_count":10, "planned_duration_sec":null,
  "period_start":"2026-01-01", "period_end":"2026-01-31",
  "scope_confirmed":true, "finances":null
}
```

SHA-256 вычисляет Backend при загрузке; для старых файлов без хеша — перед batch. `duration_sec=null` и статус `error` передаются при ошибке анализа. Неизвестные даты публикации остаются `null`, из имени файла они не выводятся. Границы — календарный месяц отчёта. Финансовые документы проверяются отдельно через `/check-documents`; необязательный `finances` сохранён для совместимости.

`planned_count/planned_duration_sec` — **только подтверждённый месячный план**, иначе `null`; `scope_confirmed` — отдельное подтверждение месяца. Годовые значения сюда не передаются. AI считает одинаковые SHA-256 одним оригиналом. Недостаток данных/неподтверждённый период дают `review`, известный недостигнутый месячный норматив — `violation`.

Ответ — `CheckDocumentsResponse`. Числовые проверки: `material_count`, `total_duration`; дубликаты: `duplicates`; даты: `report_period`. Backend сохраняет весь ответ в `batch_result`, а `aggregate_checks` показывает **те же** числовые проверки без повторного вычисления статусов. Остальные — в `batch_checks`. Статистика уникальных файлов и хронометража — по тем же хешам и в том же порядке, что переданы сервису.

Backend проверяет единственность числовых проверок и соответствие фактических/плановых значений отправленному комплекту. Несогласованный или недоступный ответ не заменяется локальным успехом: `batch_error`, пустой `batch_result`, `review`. Повтор: `POST /api/reports/{id}/batch/retry`. После retry отдельного материала весь batch выполняется заново. Совпадающие файлы, проверки и ошибки входят в PDF.

## Mock

`backend/mock_service.py` реализует те же шесть эндпоинтов. Локальный `AI_MODE=mock` вызывает его напрямую; `AI_MODE=http` использует HTTP без автоматического переключения на Mock. Mock не анализирует содержимое файлов и имеет отдельный Compose-режим. В реальном сервисе дополнительно есть `/ready`, показывающий готовность моделей, FFmpeg и GigaChat; он не заменяется `/health`.
