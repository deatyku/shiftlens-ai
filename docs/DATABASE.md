# PostgreSQL и модель данных

Действующая схема до `0005_history_read_grants` включительно. Технические идентификаторы типа UUID создаются сервером. Исходные идентификаторы остаются текстовыми. Столбцы обязательны, если рядом явно не указано `nullable`. Все измеримые длительности хранятся в целых секундах.

```mermaid
erDiagram
    MACHINES ||--o{ SHIFTS : contains
    IMPORTS ||--|| SHIFTS : materializes
    IMPORTS ||--|{ SOURCE_FILES : preserves
    SHIFTS ||--|{ STATE_INTERVALS : covers
    SHIFTS ||--o{ PLANNED_BREAKS : schedules
    SHIFTS ||--o{ CYCLES : records
    SHIFTS ||--|| QUALITY_SUMMARIES : measures
    SHIFTS ||--o{ SOURCE_EVIDENCE : documents
    STATE_INTERVALS ||--o| STOP_EVENTS : derives
    STOP_EVENTS ||--o{ STOP_EVIDENCE : joins
    SOURCE_EVIDENCE ||--o{ STOP_EVIDENCE : joins
    STOP_EVENTS ||--o{ AI_ANALYSES : analyzed
    STOP_EVENTS ||--o{ ANALYSIS_REQUESTS : requested
    ANALYSIS_REQUESTS o|--o| AI_ANALYSES : saved_result
    AI_ANALYSES ||--o{ AI_EVIDENCE : references
    STOP_EVIDENCE ||--o{ AI_EVIDENCE : bounds
    STOP_EVENTS ||--o{ STOP_DECISIONS : resolves
    ACTORS ||--o{ ACCESS_TOKENS : authenticates
    ACCESS_TOKENS ||--o{ HISTORY_READ_GRANTS : limits
    ACTORS ||--o{ IMPORTS : imports
    ACTORS ||--o{ HISTORY_IMPORT_BATCHES : imports
    HISTORY_IMPORT_BATCHES ||--|{ HISTORY_IMPORT_FILES : preserves
    HISTORY_IMPORT_BATCHES ||--|{ HISTORY_IMPORT_SHIFTS : links
    SHIFTS ||--o{ HISTORY_IMPORT_SHIFTS : originates
    ACTORS ||--o{ AI_ANALYSES : requests
    ACTORS ||--o{ STOP_DECISIONS : decides
```

## Импорт и неизменяемые сведения о смене

| Таблица | Ключи и поля | Ограничения |
|---|---|---|
| `machines` | `id text PK` | Значение из `machine_id`; пустая строка запрещена |
| `imports` | `id UUID PK`, `bundle_sha256 char(64)`, `imported_at timestamptz`, `actor_id UUID FK` | Дайджест соответствует точным байтам. Один импорт содержит один комплект для одной смены |
| `source_files` | `import_id UUID FK`, `filename text`, `sha256 char(64)`, `content bytea`, `source_kind text` | PK `(import_id, filename)`, имя из списка семи файлов. `SHIFT_ORIGINAL` для исходного одиночного комплекта, `SHIFT_PROJECTION` для строк одной смены из исторической партии. |
| `history_import_batches` | `id UUID PK`, `actor_id UUID FK`, `bundle_sha256 char(64)`, `imported_at timestamptz` | Хеш манифеста исходных байтов уникален. |
| `history_import_files` | `batch_id UUID FK`, `filename text`, `sha256 char(64)`, `content bytea` | PK `(batch_id, filename)`. Хранятся семь общих исходных CSV. |
| `history_import_shifts` | `batch_id UUID FK`, `shift_id UUID FK` | PK `(batch_id, shift_id)` обеспечивает связь исходной партии и нормализованной смены. |
| `shifts` | `id UUID PK`, `import_id UUID FK UNIQUE`, `machine_id text FK`, `source_shift_id text`, `product text`, `start_at / end_at timestamptz`, `source_utc_offset_minutes smallint`, `planned_seconds bigint`, `ideal_cycle_s numeric`, `active_cavities integer`, `target_good bigint` | UNIQUE `(machine_id, source_shift_id)`. Конец после начала, `planned_seconds > 0`, норматив и гнёзда положительны, план выпуска неотрицателен |
| `state_intervals` | `id UUID PK`, `shift_id UUID FK`, `record_id text`, `start_at / end_at timestamptz`, `kind text` | UNIQUE `(shift_id, record_id)`, UNIQUE `(id, shift_id)`, конец после начала. `RUN/STOP/BREAK/NO_SIGNAL`. Одиночный HTTP-импорт отклоняет NO_SIGNAL. Исторический импорт поддерживает его. |
| `planned_breaks` | `shift_id UUID FK`, `start_at / end_at timestamptz` | PK `(shift_id, start_at)`, конец после начала. Интервалы уравниваются с BREAK при импорте |
| `cycles` | `shift_id UUID FK`, `cycle_no bigint`, `end_at timestamptz`, `duration_s bigint`, `produced bigint` | PK `(shift_id, cycle_no)`, номер и длительность положительны, выпуск неотрицателен |
| `quality_summaries` | `shift_id UUID PK/FK`, `scope text`, `produced bigint`, `rejected bigint` | `0 ≤ rejected ≤ produced`. Охват `whole_shift` или `observed_cycles_only`. Одиночный HTTP-импорт принимает `whole_shift`; исторический с NO_SIGNAL требует `observed_cycles_only` |
| `source_evidence` | `shift_id UUID FK`, `record_id text`, `kind text`, `message_at timestamptz nullable`, `start_at / end_at timestamptz nullable`, `body text` | PK `(shift_id, record_id)` общий для сообщений и заметок. Для `CONTROLLER_MESSAGE` обязательна точка времени, начало и конец пусты. Для `SUPERVISOR_NOTE` обязательны начало и конец с положительной длительностью, точка пуста |

Межстрочные правила импорта — отсутствие пересечений и разрывов временной шкалы, перерывы в границах смены, соответствие планового времени расписанию, принадлежность циклов RUN, сверка ОТК с циклами и ссылок на пару станок–смена — проверяются прикладным модулем целиком. Сырые байты позволяют повторить проверку. Клиентские POST-запросы без отдельного доступа не получают сырые файлы, новые версии или удаление исторических комплектов через P0 API недоступны.

`0003_history_batches` добавляет происхождение файлов и таблицы партий. Данные одиночного импорта получают `SHIFT_ORIGINAL` по умолчанию. Историческая партия, её семь оригиналов, новые смены и связи записываются одной транзакцией. При неполном покрытии историческая сводка ОТК должна иметь `observed_cycles_only`.

## Остановки, анализ и решение

| Таблица | Ключи и поля | Ограничения |
|---|---|---|
| `stop_events` | `id UUID PK`, `shift_id UUID FK`, `state_interval_id UUID`, `decision_version integer default 0` | UNIQUE `(id, shift_id)`, UNIQUE `(state_interval_id)`, FK `(state_interval_id, shift_id)` → `state_intervals`. При импорте назначается ровно одна строка для каждого STOP, для других состояний строк нет. Время и длительность берутся из состояния |
| `stop_evidence` | `event_id UUID`, `shift_id UUID`, `record_id text` | PK `(event_id, record_id)`, FK `(event_id, shift_id)` → `stop_events`, FK `(shift_id, record_id)` → `source_evidence`. Одна исходная запись может пояснять несколько остановок |
| `ai_analyses` | `id UUID PK`, `event_id UUID FK`, `actor_id UUID FK`, `requested_provider text`, `actual_provider text nullable`, `model text nullable`, `analyzed_at timestamptz`, `prompt_version text`, `result_origin text`, `status text`, `suggested_category text nullable`, `explanation text nullable`, `error_code text nullable` | UNIQUE `(id, event_id)`. Статусы `SUGGESTED`, `NEEDS_REVIEW`, `PROVIDER_UNAVAILABLE`, `INVALID_RESPONSE`. Категория обязательна только при `SUGGESTED`. Для `SUGGESTED/NEEDS_REVIEW` схема требует не-NULL. У валидного модельного Evidence-First хранится пустая строка для совместимости, API отдаёт `null` и исходные цитаты. У технического отказа объяснение отсутствует. Для `MODEL` обязательны фактический провайдер, модель и один из двух валидных статусов. `SYSTEM` отмечает запрос об отсутствующих свидетельствах и технические ошибки. `requires_review` вычисляется для ответа |
| `ai_evidence` | `analysis_id UUID`, `event_id UUID`, `record_id text`, `use_kind text` | PK `(analysis_id, record_id, use_kind)`. FK `(analysis_id, event_id)` → `ai_analyses`, FK `(event_id, record_id)` → `stop_evidence`. `INPUT` отражает записи, переданные анализу, `CITED` — ссылки из валидного результата. `CITED` подмножество `INPUT` в пределах одного запуска |
| `stop_decisions` | `event_id UUID FK`, `version integer`, `actor_id UUID FK`, `category text`, `comment text nullable`, `decided_at timestamptz` | PK `(event_id, version)`, версия положительная. Допустимые категории `BREAKDOWN/CHANGEOVER/MATERIAL_WAIT/OTHER`. История добавляется, поэтому прежние версии остаются доступны для расследования |

Ручное решение работает без готового AI-анализа, поэтому FK на анализ в решении отсутствует. Последнее решение определяется `decision_version` события. Версия 0 означает отсутствие решения. В транзакции PUT сервер блокирует соответствующую строку `stop_events` на запись, сверяет `expected_version`, вставляет `stop_decisions` и повышает версию события на единицу. При конфликте возвращает 409 и текущую версию. Состояния, длительность и результаты формулы OEE запись решения не изменяет. Суммы по причинам вычисляются по одному текущему решению каждого STOP. Неразобранные STOP образуют отдельную некатегориальную корзину.

AI выполняет внешний запрос вне транзакции хранения. При сохранении одним коммитом вставляются `ai_analyses` и допустимые связи `ai_evidence`. При недоступности БД API не сообщает о сохранённом результате. Исходные тексты не дублируются в анализах. Связи `INPUT` описывают записи в запросе внешней попытки, даже если транспорт вернул ошибку. Связи `CITED` указывают на свидетельства валидного результата. `suggested_category` при наличии ограничена тем же списком, что у `stop_decisions`. `error_code` обязателен только у двух технических статусов и пуст для остальных. Для `SYSTEM/NEEDS_REVIEW` без свидетельств сохраняются `actual_provider = null`, `model = null`, время, версия промпта и запрос на уточнение. Внешний вызов и связи `ai_evidence` в этом случае отсутствуют. У вывода модели `MODEL` сохраняются фактический провайдер и модель.

## Evidence-First, попытки и квота

Отдельной таблицы ответов Evidence-First нет. `ai_analyses.prompt_version = groq-evidence-first-v2-demo` различает контракт. Цитаты восстанавливаются через `ai_evidence` → `stop_evidence` → `source_evidence`. Текст не копируется в журнал квоты. `latest_demo_analysis` выбирает последний модельный результат этой версии для события.

| Таблица | Назначение и связь |
| --- | --- |
| `analysis_requests` | UUID попытки, актор, событие, idempotency key, окно и резерв. Составной FK `(analysis_id, event_id)` связывает результат с тем же событием. В Evidence-First повтор ищется по событию и окну под блокировкой. |
| `groq_quota_attempts` | UUID резерва, окно, токены, время и состояние `RESERVED/DISPATCHING/COMPLETED/UNKNOWN`, отметки блокировки и сверки. UUID связывается в запросах с `analysis_requests.id`; схема намеренно не требует FK, журнал также хранит попытки отдельного оценочного runner. |
| `groq_quota_reconciliations` | Подтверждённое состояние общей квоты. Дневное окно Evidence-First дополнительно проверяет отдельное подтверждение свежего Usage и даты. Обновление времени Usage не очищает эти таблицы. |

## Доступ и эксплуатация

| Таблица | Ключи и поля | Ограничения |
|---|---|---|
| `actors` | `id UUID PK`, `label text`, `roles text[]`, `is_active boolean` | Разрешены `MASTER/MAINTAINER/OPERATOR/HISTORY_READER`, список непуст. HISTORY_READER нельзя совмещать с другой ролью. `label` внутри команды и не требуется в открытых ответах |
| `access_tokens` | `id UUID PK`, `actor_id UUID FK`, `token_sha256 char(64) UNIQUE`, `issued_at timestamptz`, `expires_at timestamptz`, `revoked_at timestamptz nullable` | Строгий срок действия, срок окончания позже выдачи. Случайный секрет токена в БД отсутствует |
| `history_read_grants` | `access_token_id UUID FK`, `bundle_sha256`, срок, время отзыва | PK по токену и набору. Доступ даёт пересечение действующего гранта и серверного списка. |

Индексы чтения: `state_intervals(shift_id, start_at)`, `cycles(shift_id, end_at)`, `stop_events(shift_id)`, `ai_analyses(event_id, analyzed_at DESC, id)`, `stop_decisions(event_id, version)` через PK. Привязка единиц и ограничений проверяется в миграции Alembic и на пустой базе в CI. У сервисной роли нет доступа к другим базам. Схема мигрирует отдельно от старта публичного приложения. Импорт, решения и анализы проходят проверки с PostgreSQL, чтобы воспроизвести ограничения, блокировки и откат транзакций.

[Архитектура](ARCHITECTURE.md) · [REST API](API.md) · [Контракт AI](AI-SPEC.md) · [Тестирование](TESTING.md)
