
# ShiftLens AI

**Разбор смены термопластавтомата для мастера и оператора.** ShiftLens AI связывает производственный план, выпуск, интервалы простоя и исходные свидетельства. Мастер видит, где смена потеряла выпуск, открывает сообщение контроллера и заметку смены, вручную подтверждает причину остановки и может проверить сохранённое решение после перезагрузки.

**Публичный прототип:** ссылка появится здесь после публикации и проверки из внешней сети.

![Дашборд S01 с OEE, выпуском и хронологией](docs/screenshots/01-s01-dashboard.png)

## Попробуйте самостоятельно

1. Откройте приложение. Смена **S01** доступна сразу. Найдите **OEE 76%**, **50 минут простоя** и **132 шт. недовыпуска**. 132 — разница между планом в 1 500 годных изделий и фактом в 1 368. **432 шт. потерь** — разница между теоретической мощностью 1 800 и тем же годным выпуском. У показателей разные базы.
2. Нажмите «Перейти к остановкам». Выберите интервал **09:40–10:10** на шкале или в таблице. Сопоставьте сообщение контроллера и заметку мастера. В сессии **MASTER** выберите категорию, сохраните решение и откройте карточку после перезагрузки. Распределение причин меняется, общий STOP и OEE сохраняются.
3. Войдите с отдельным доступом чтения и откройте **«Историю смен»**. В списке десять смен на двух страницах. Используйте фильтр по станку и изделию, затем откройте детали по номеру смены. На мобильном номер остаётся видимым при прокрутке.
4. Сравните два диагностических случая. **S06** — 153 бракованных изделия из 3 828, **4,00%**. Серии замедленных циклов показаны отдельно. **S10** — **100 минут NO_SIGNAL**, **78,77% наблюдаемого OEE** и **неизвестный полный OEE**. Зафиксированный STOP в S10 — 38 минут. Отсутствие сигнала не считается простоем.

Доступ к истории и форме мастера выдаётся отдельно. Для самостоятельного локального просмотра используйте инструкцию ниже.

| Сценарий | Реальные экраны |
|---|---|
| Остановка, свидетельства и ручное решение | [Карточка мастера](docs/screenshots/02-master-manual-review.png) |
| История и узкий экран | [История на desktop](docs/screenshots/03-history-desktop.png) · [Мобильная история](docs/screenshots/07-mobile-history-scrolled.png) · [Мобильный дашборд](docs/screenshots/08-mobile-dashboard.png) |
| Качество, замедления и телеметрия | [S06 и брак](docs/screenshots/04-s06-quality.png) · [Серии S06](docs/screenshots/05-s06-slow-cycles.png) · [S10 и пропуск сигнала](docs/screenshots/06-s10-observed.png) |

## Как устроено

**React, TypeScript, Vite и Apache ECharts** отображают готовые показатели API. **FastAPI и Pydantic** принимают и проверяют данные; **SQLAlchemy, PostgreSQL 16 и Alembic** хранят оригиналы CSV, нормализованные смены и версии решений. OEE рассчитывается детерминированно в backend. Публичный S01, ограниченное чтение истории и запись решения мастера имеют разные права. Изменение причины не пересчитывает длительность исходных интервалов.

[Архитектура](docs/ARCHITECTURE.md) · [Контракт API](docs/API.md) · [Модель данных](docs/DATABASE.md) · [Аудит OEE](docs/OEE-AUDIT.md)

## Локальный запуск

Нужны Python 3.12, Node.js 24, npm и Docker Compose. Команды выполняются из корня в PowerShell. PostgreSQL 16 слушает только loopback. Смена S01 доступна без токена, история и решение мастера требуют разных полномочий.

```powershell
$ErrorActionPreference = 'Stop'
python -m venv .venv
$py = Join-Path (Get-Location) '.venv/Scripts/python.exe'
& $py -m pip install -r backend/requirements-test.txt
if ($LASTEXITCODE) { throw 'Не установились зависимости Python' }
npm.cmd --prefix frontend ci
if ($LASTEXITCODE) { throw 'Не установились зависимости Frontend' }

$env:POSTGRES_DB = 'shiftlens_rc_local'
$env:POSTGRES_USER = 'shiftlens'
$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = '55432'
$env:POSTGRES_PASSWORD = [Net.NetworkCredential]::new('', (Read-Host 'Пароль для выделенного локального тома' -AsSecureString)).Password
$env:VITE_AI_ANALYSIS_ENABLED = 'false'
Remove-Item Env:DATABASE_URL,Env:GROQ_API_KEY,Env:GEMINI_API_KEY,Env:SHIFTLENS_GROQ_ADMISSION,Env:SHIFTLENS_GROQ_CLOUD_GRANTS -ErrorAction SilentlyContinue
docker compose -p shiftlens-final-rc up -d --wait db
if ($LASTEXITCODE) { throw 'Не запущен PostgreSQL' }
& $py -m alembic upgrade 0005_history_read_grants
if ($LASTEXITCODE) { throw 'Не применены миграции' }

$csvFiles = Get-Content -LiteralPath 'participant-data/SHA256SUMS.txt'
if ($csvFiles.Count -ne 14) { throw 'Неполный набор CSV' }
foreach ($line in $csvFiles) {
    $expected,$name = $line -split '  ',2
    if ((Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash -ne $expected) { throw "SHA-256 не совпал для $name" }
}
$basic = & $py -m backend.app.local_admin seed participant-data/basic/S01 | ConvertFrom-Json
if ($LASTEXITCODE -or -not $basic.bundle_sha256) { throw 'Не импортирована S01' }
$env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN = & $py -m backend.app.local_admin issue-token MAINTAINER
if ($LASTEXITCODE -or -not $env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN) { throw 'Не подготовлен локальный импорт' }
try {
    $advanced = & $py -m backend.app.local_admin import-history participant-data/advanced | ConvertFrom-Json
    if ($LASTEXITCODE -or $advanced.shifts.Count -ne 9) { throw 'Не импортированы S02–S10' }
} finally { Remove-Item Env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN }
$env:PUBLIC_BUNDLE_SHA256 = $basic.bundle_sha256
$env:SHIFTLENS_HISTORY_READ_BUNDLE_SHA256 = "$($basic.bundle_sha256),$($advanced.bundle_sha256)"
```

Для истории сгенерируйте новый независимый URL-safe токен не короче 43 символов в менеджере паролей. Запустите следующие команды в том же терминале. CLI принимает секрет только скрытым интерактивным вводом и возвращает UUID записи. Для ручного решения повторите `issue` с ролью MASTER и другим секретом. Гранты истории для MASTER зависят от отдельного разрешения.

```powershell
$starts = [DateTimeOffset]::UtcNow.ToString('o')
$expires = [DateTimeOffset]::UtcNow.AddHours(1).ToString('o')
$readerId = & $py -m scripts.manage_history_access --database $env:POSTGRES_DB issue --role HISTORY_READER --label 'Local history reader' --starts-at $starts --expires-at $expires
if ($LASTEXITCODE) { throw 'Не выдан локальный токен' }
foreach ($bundle in @($basic.bundle_sha256,$advanced.bundle_sha256)) {
    & $py -m scripts.manage_history_access --database $env:POSTGRES_DB grant --token-id $readerId --bundle-sha256 $bundle --expires-at $expires
    if ($LASTEXITCODE) { throw 'Не выдан грант истории' }
}
& $py -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Из второго терминала с корнем проекта:

```powershell
$env:VITE_AI_ANALYSIS_ENABLED = 'false'
Remove-Item Env:VITE_API_BASE_URL -ErrorAction SilentlyContinue
npm.cmd --prefix frontend run dev -- --host 127.0.0.1
```

Откройте локальный интерфейс на порту 5173. API `/readyz` на порту 8000 должен вернуть `ready`. В S01 ожидаются OEE 76%, простой 50 мин, план 1 500, годный выпуск 1 368 и недовыпуск 132. Через «Доступ по токену» войдите с ограниченным читателем. В истории S06 показывает 4,00% брака, S10 — 100 мин без сигнала, 78,77% наблюдаемого OEE и неизвестный полный OEE. Остановка локальной БД с сохранением тома — `docker compose -p shiftlens-final-rc stop db`.

## Регрессия

Из первого терминала подготовьте отдельную тестовую БД PostgreSQL 16 на loopback и задайте `POSTGRES_TEST_URL` на неё с учётной записью, которая может создавать схемы и роли. Укажите каталоги CSV, затем запустите pytest и Playwright. Установите Edge для браузерного теста. Браузерный прогон создаёт временные схемы и использует синтетический офлайн-сценарий для проверки конфликтующих свидетельств. Продуктовые провайдеры остаются выключенными.

```powershell
$env:S01_CSV_DIR = (Resolve-Path 'participant-data/basic/S01').Path
$env:HISTORY_CSV_DIR = (Resolve-Path 'participant-data/advanced').Path
& $py -m pytest -p no:cacheprovider -q -rs tests/backend
& $py -m scripts.run_integrated_rc_e2e --database '<имя выделенной тестовой БД>' --screenshots test-results
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run build
```

## Проверки принятого RC

| Проверка | Результат |
|---|---:|
| Backend pytest с PostgreSQL 16 | 193 из 193 |
| Отдельные офлайн-проверки замороженного AI v2 | 7 из 7 |
| Playwright в Edge | 18 из 18 |
| Vitest | 3 из 3 |
| TypeScript и production Vite Build | Пройдены |

Проверки прогнаны локально. Закрытые материалы оценивания хранятся отдельно от публичного дерева.

## Ограничения

Демонстрационные данные синтетические. Прототип разбирает завершённые смены и не отображает поток с оборудования в реальном времени. Данные S06 не позволяют связать брак с отдельными замедленными циклами. В S10 отсутствует часть телеметрии. Groq отключён в интерфейсе и на сервере. Технический офлайн-preflight 40/40 проверил возможность сериализации запросов. Оценка качества новой конфигурации ещё не проведена. Ручной сценарий проверен без вызова Groq. Промышленное внедрение и экономический эффект предстоит проверить в пилоте.

[Бизнес-обоснование](docs/BUSINESS.md) · [План пилота](docs/PILOT.md) · [Чек-лист кейса](docs/CHECKLIST.md) · [Подготовка развёртывания](docs/DEPLOYMENT-RUNBOOK.md)
