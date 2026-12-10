# Контракт документов и проверок v1

Общие модели находятся в `app/contracts.py`. Формат согласован между документными
компонентами агента №1 и контрактной частью агента №2 в ветке `den`.
Модели Pydantic читают словари и атрибуты, сохраняют дополнительные поля (`extra=allow`).
Перед записью JSON использовать `model_dump(mode="json")`; вход проверять через
`Model.model_validate(value)`. Локальный dataclass читателя преобразуется через `to_dict()`.

## Идентификаторы и источники

- `document_id` и `file_id` идентифицируют конкретный файл реестра пакета.
- `relative_path` сохраняет подпапку; одинаковые имена не означают одинаковый файл.
- `sha256` предназначен для обнаружения дубликатов, не заменяет ID файла.
- `row_id` устойчиво строится из `document_id` и локатора строки. Номер 7 из двух
  разных справок — две разные строки. У старого результата парсера ID может быть `null`;
  до сопоставления интеграция обязана назначить его. Не использовать только `row_number`.
- `SourceRef` хранит `document_id`, `page`, `row`, `cell`, `table_index`, `quote`;
  для медиа — `file_id`, `segment_id`, временной интервал либо `frame_id` и таймкод.
  Неизвестный физический номер страницы DOCX должен быть `null`; внутренний логический
  индекс хранится отдельным дополнительным полем. Источник нельзя домысливать.

## Модели

| Модель | Назначение и существенные поля |
|---|---|
| `InputFile` | `file_id`, `relative_path`, `sha256`, роль, размер, `execution_status`, ошибка |
| `Batch` | период `month/year`, `complete_upload=false`, отдельно `all_files_processed` |
| `DocumentText` | полный `text`, `pages`, `tables`, предупреждения, исходный файл |
| `DocumentPage` | номер, полный текст, таблицы, метод `direct/ocr/converted`, ошибка страницы |
| `DocumentTable` | `rows`, исходные `cells` с координатами; индекс таблицы и страница |
| `ProjectCriteria` | требования `criteria`, форматы, темы, период, месячный график, итоги и повторы |
| `ProjectRequirement` | `operator=min/exact/max`, значение, единица, область `material/month/project/period`, источник |
| `AirCertificate` | месяц, год, проект/соглашение, строки и заявленные итоги |
| `AirRow` | тема, формат, длительность, основной эфир и отдельный список `repeats` |
| `MediaAnalysis` | ID/путь, точная длительность, полная речь и сегменты, описания и выбранные кадры |
| `MaterialMatch` | кандидаты с оценками и причинами, подтверждение, автор и история решений |
| `CheckResult` | статус, причина, ожидаемое/факт, объекты, доказательства, покрытие и ограничения |
| `BatchResult` | те же проверки, проблемы, документы, медиа, привязки и покрытие для UI/JSON/PDF |

Числа из конкретного примера не являются значениями по умолчанию в контракте.
Повторы вложены в оригинальную строку и не увеличивают число оригинальных материалов.
`date/time` в `AirBroadcast` сохраняются строками: испорченное OCR нельзя автоматически
превращать в достоверную дату. `raw` хранит исходное значение.

## Выполнение и вердикты

`execution_status`: queued/running/completed/partial/failed/cancelled/interrupted.
В `MediaAnalysis.status` сохраняется совместимость медиадвижка:
queued/running/success/partial/error/cancelled. Это техническое состояние файла.

`CheckResult.status` — только passed/failed/needs_review/not_run/error:

- `passed`: конкретное условие проверено и доказано.
- `failed`: доказано конкретное расхождение.
- `needs_review`: OCR, применимость, привязка или доказательства неоднозначны.
- `not_run`: проверка не выполнялась или входные данные отсутствуют.
- `error`: техническая ошибка, не нарушение СМИ.

`completed` не означает соответствия; общая оценка строится из проверок и покрытия.
Неполная загрузка или необработанные файлы блокируют положительное заключение о целом
месяце. Годовой план не применяется к одному месяцу.

## Адаптер существующего видео

`MediaAnalysis.from_video_result(file_id=..., relative_path=..., result=VideoResult)`
сохраняет полную речь, создаёт устойчивые ID речевых сегментов и выбранных кадров,
сохраняет `transcription_status` отдельным дополнительным полем.
Описание `VideoSegment` относится к интервалу; оно не объявляется наблюдением каждого
кадра. В кадре стоит `description_scope="segment"`. Точные файлы кадров и артефакты
добавляет медиадвижок при сохранении; контракт не создаёт фиктивные изображения.
Для смыслового проверяющего передавать `transcript_segments` в аргумент `segments`,
`sampled_frames` — отдельно. Для аудио кадры остаются пустым списком.

## Примеры результатов

Успешная конкретная проверка:

```json
{"check_id":"duration_minimum","status":"passed","reason":"Минимум соблюдён","object_ids":["file-1","doc-1:row-1"],"expected":{"operator":"min","value":70,"unit":"seconds"},"observed":{"value":72.5,"unit":"seconds"},"source":{"document_id":"project-1","page":2,"quote":"не менее 70 секунд"}}
```

Доказанное расхождение:

```json
{"check_id":"duration_minimum","status":"failed","reason":"Минимум не достигнут без округления вверх","object_ids":["file-1"],"expected":{"operator":"min","value":70,"unit":"seconds"},"observed":{"value":69.64,"unit":"seconds"}}
```

Плохой OCR:

```json
{"check_id":"air_date_period","status":"needs_review","reason":"Дата распознана неоднозначно","observed":{"raw":"04.09.207f"},"evidence_refs":[{"document_id":"doc-1","page":1,"row":2,"cell":5,"quote":"04.09.207f"}]}
```

Неполный комплект:

```json
{"check_id":"monthly_format_quota","status":"needs_review","reason":"Доступно 7 файлов; выполнение всего месячного плана не доказано","coverage":{"complete_upload":false,"all_files_processed":true},"observed":{"files":7,"certificate_rows":13}}
```

Неоднозначная пара:

```json
{"file_id":"file-1","relative_path":"one/04.mp4","status":"ambiguous","confirmed":false,"candidates":[{"row_id":"doc-1:row-4","score":0.6,"reasons":["Близкая длительность"]},{"row_id":"doc-1:row-5","score":0.58,"reasons":["Близкая тема"]}]}
```

Техническая ошибка и нормативная заглушка:

```json
[{"check_id":"ocr_page","status":"error","reason":"Yandex Vision вернул HTTP 429","object_ids":["doc-1"],"page":2,"http_status":429},{"check_id":"regulation_placeholder","status":"not_run","reason":"Проверка по постановлению не реализована","norm_refs":[]}]
```

Примеры иллюстрируют структуру, не являются ответами по реальному пакету или ручной
разметкой. Совместимость контрактов не заменяет сквозную приёмку приложения агента №2.
