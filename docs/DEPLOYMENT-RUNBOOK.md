# Эксплуатация публичного стенда ShiftLens AI

Действующий маршрут — Cloudflare Pages → FastAPI на Render Free → Render PostgreSQL 16 Free. [Топология и штатные адреса](DEPLOYMENT.md)

## Проверка и восстановление облачного стенда

1. Откройте [публичный прототип](https://shiftlens-ai.pages.dev/) из отдельного сеанса. После простоя дайте стенду около 40–60 секунд. Ожидаются S01 с OEE 76%, STOP 50 минут и недовыпуском 132 изделия.
2. При сбое проверьте [readiness](https://shiftlens-cloud-rehearsal.onrender.com/readyz), действующий деплой Render и состояние PostgreSQL. Проверьте точные CORS origin и подключение ограниченной роли через TLS `verify-full`. В Render для libpq используется `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt`. Готовность подтверждает `{"status":"ready"}`.
3. В защищённом сеансе проверьте обе роли, историю и сохранённые результаты. Для просмотра открывайте карточки остановок. Ключа Groq и активных дневных разрешений на стенде нет. Проверка проводится без отправок.
4. При критическом сбое приостановите запись на Render, сделайте снимок облачной БД и сверяйте её с домашней копией. Сохраните и перенесите появившиеся после переключения решения и версии до возврата записи. Восстановите домашний API и проверьте его готовность до отката Pages на `8f42a347-6408-4518-aead-2c418e3ec6c9`. Запись открывайте только на выбранном контуре.
5. Бесплатная PostgreSQL истекает 30 декабря 2026 года. Снимите и проверьте закрытую резервную копию до истечения срока. Для Production ноутбук владельца не нужен. [Ограничения Render Free](https://render.com/docs/free) · [Откат Pages](https://developers.cloudflare.com/pages/configuration/rollbacks/)

## Исторический домашний контур и восстановление Windows

До переноса в облако использовался минутный запуск Windows. Этот раздел относится к прежнему контуру и процедуре отката. Перед любым согласованным изменением экспортируйте действующую задачу и сохраните XML для отката. Скрипт [New-RecoveryTaskXml.ps1](../scripts/windows/New-RecoveryTaskXml.ps1) создаёт второй XML из экспорта. Он сохраняет учётную запись, входной триггер и IgnoreNew, добавляет минутный запуск и вызывает launcher через обёртку. Штатный и операторский процессы используют один закрытый каталог блокировок Windows. Блокировки освобождаются при завершении процесса. Старый ручной сценарий прямого запуска на 48080 в этой схеме не применяется. Запуск и завершение попадают в ротационный журнал до трёх файлов по 128 КиБ. Принудительное завершение может оставить только запись START. Для восстановления причины используйте также журнал Task Scheduler.

При обслуживании отключите задачу перед остановкой. При откате восстановите экспортированный XML. Проверьте отдельно локальный и публичный readyz, чтобы внешний сбой связи не приводил к перезапуску работающего API.

## Историческое операторское окно Groq

Следующая процедура относится к прежнему локальному контуру. Облачный Production работает с сохранёнными ответами. Локальный сервер требовал **Free**, отдельное разрешение дня, согласованный отпечаток, хеш разрешения и отдельный допуск к передаче конкретного набора. `SHIFTLENS_GROQ_DEMO_USAGE_AT` — реальное время сверки со смещением. Сверка годна строго менее двух часов. Ровно через два часа подтверждение теряет силу. Дедлайн отправки — более ранний из двух моментов: срок разрешения и время сверки плюс два часа. Перед отправкой сервер заново проверяет разрешение и срок. Терминальные настройки владельца сами по себе не обновляют окружение уже работающего процесса.

Безопасный порядок во время оценки:

1. Для просмотра сохранённых ответов **сверка не нужна**. При истечении окна оставьте стенд доступным и продолжайте показ сохранённых результатов и ручного решения.
2. Если требуется продолжить живое окно и владелец отдельно его согласовал, сначала проверьте Groq Console: Free, фактические остатки RPM/TPM/RPD/TPD, отсутствие других отправителей и неопределённых попыток. Возьмите **тот же файл дневного разрешения без правок** и тот же журнал `shiftlens_eval`. Обновите только факт сверки Usage (время и служебную ссылку). Не создавать новый журнал или новое имя окна. При 429, тайм-ауте или неизвестном исходе сначала сверить журнал и провайдера, живую отправку держать закрытой.
3. Изменить время сверки без перезапуска в принятой версии нельзя. Для непрерывной доступности **оставьте работающий API и просмотр сохранённых ответов**. Если допустим короткий согласованный перерыв, локальным помощником владельца остановите прежний временный процесс и запустите один новый на том же endpoint и той же базе с обновлённым подтверждением. Ключ вводится скрыто. Проверьте локальный и публичный `/readyz`. При ошибке завершите временный процесс и верните штатную задачу. Ротация процесса не гарантирует нулевого простоя, поэтому её выполняют между сеансами, а при активном жюри пользуются просмотром.
4. После обновления не нажимайте кнопку для проверки доступности. Проверяйте `/readyz`, чтение карточки и журнал. Бюджет закреплён за датой UTC+05:00, повтор по уже обработанному событию в тот же день возвращает результат (либо статус незавершённой попытки). 2 и 3 декабря отдельные дневные разрешения, в каждом максимум 3 попытки и 16 029 токенов резерва, глобальный интервал не менее 61 секунды. Показания провайдера могут ограничить остаток ниже этих значений.

## Последовательная работа экспертов

Каждый эксперт открывает новую вкладку или чистый сеанс, вводит MASTER и открывает карточку заново перед выбором причины. После проверки завершает сеанс. Один общий экспертный токен соответствует одной записи актора, поэтому серверный журнал различает действия по версии и времени, персональная атрибуция при общем токене недоступна. Сохранённые решения видны следующим экспертам. При устаревшей версии сервер вернёт 409 и текущую версию. Перечитайте карточку, сравните решение другого эксперта и подтвердите только осознанное изменение. Для проверки без записи откройте уже сохранённое решение.

Открытие сохранённого AI-ответа — GET. На прежнем локальном контуре в открытом дневном окне кнопка «Запросить анализ» может создать одну попытку по событию за день, даже если виден ответ предыдущего окна. Второй эксперт в том же окне получает тот же результат или статус уже начатой попытки. Обновление сверки и смена вкладки не сбрасывают это ограничение.

## Исторический план Neon / Render / Cloudflare Pages

**Архив.** Раздел ниже описывает ранний RC и неподнятый вариант Render с Neon. Команды, окна и настройки этого раздела неприменимы к конкурсному стенду.

Этот исторический план предполагал действия владельца аккаунтов после отдельной санкции. База исходников — `8b82747e4d5c1534983fee4fdce29973de75b464`. Лимит 0 ₸. До запуска подтвердить Free, доступные квоты и отсутствие автосписаний в каждом аккаунте. Если услуга требует платного уровня или стоимость не подтверждена, выпуск остановить. [Тарифы Neon](https://neon.com/docs/introduction/plans) · [Ограничения Render Free](https://render.com/docs/free) · [Ограничения Cloudflare Pages](https://developers.cloudflare.com/pages/platform/limits/)

## 1. GitHub · действия владельца

1. Открыть чистый каталог из поставки и сверить `PUBLIC-GITHUB-FILES.txt` и `SHA256SUMS.txt`. Проверить восемь изображений, исходные CSV и отсутствующие чувствительные файлы. Выбрать, кто вправе публиковать код и под каким пользовательским именем. Перед публикацией перепроверить staged-файлы и выбранную видимость.
2. Создать **новый пустой** репозиторий GitHub. Выполнять из чистого каталога, содержащего подготовленный README и весь код. Параметр `core.autocrlf` глобально не менять. После санкции:

```powershell
git init -b main
git add --pathspec-from-file=PUBLIC-GITHUB-FILES.txt
git diff --cached --check
git diff --cached --name-only
git ls-files --eol -- scripts/cloud_access_admin.sql.in
git commit -m "Publish ShiftLens AI hackathon prototype"
git remote add origin '<HTTPS URL нового репозитория>'
git push -u origin main
```

3. Приватная история проекта остаётся отдельно. URL прототипа заполнить в README после независимой проверки. При правке README обновить внутренний манифест перед отправкой версии. Ни токены экспертов, ни секреты БД и провайдеров в коммит не входят.

## 2. Neon · выделенная БД и роли

### 2.1 Подготовить и проверить подключение

Владелец Neon создаёт выделенную БД, например `shiftlens_demo`, на PostgreSQL 16. Сохраняет имя БД, схему `public`, **прямой** endpoint без `-pooler` и проверенный доверенный CA PEM. Установщик владеет схемой и миграционными объектами и имеет CREATEROLE. Оператор и runtime — два отдельных LOGIN без членства, владения или возможности создавать роли, базы или объекты в схеме. Проверить факты по каталогам. В Neon роли из Console/API обычно получают `neon_superuser`, поэтому эти два ограниченных LOGIN следует создавать SQL-инструментом с последующей проверкой. Если управляемая платформа оставляет недопустимое членство, остановить выпуск и согласовать поддерживаемый способ подготовки ролей. [Роли Neon](https://neon.com/docs/manage/roles) · [Прямые подключения](https://neon.com/docs/connect/connect-from-any-app)

Использовать PowerShell, локальные psql и Python 3.12.10 с зависимостями из `backend/requirements.txt`. Выполнять из каталога поставки.

```powershell
$ErrorActionPreference = 'Stop'
$env:SL_NEON_HOST = '<прямой Neon hostname>'
$env:SL_NEON_DB = 'shiftlens_demo'
$env:SL_NEON_INSTALLER = '<фактический логин установщика>'
$env:SL_NEON_OPERATOR = 'shiftlens_access_operator'
$env:SL_NEON_RUNTIME = 'shiftlens_runtime'
$env:SL_INSTALLATION_ID = [guid]::NewGuid().ToString()
$env:PGSSLMODE = 'verify-full'
$env:PGSSLROOTCERT = (Resolve-Path '<доверенный CA PEM>').Path
$env:PGGSSENCMODE = 'disable'
Remove-Item Env:PGHOSTADDR,Env:PGSERVICE,Env:PGSERVICEFILE,Env:PGOPTIONS,Env:PGSSLCERT,Env:PGSSLKEY,Env:PGSSLPASSWORD,Env:PGPASSWORD -ErrorAction SilentlyContinue
Remove-Item Env:GROQ_API_KEY,Env:GEMINI_API_KEY,Env:SHIFTLENS_GROQ_ADMISSION,Env:SHIFTLENS_GROQ_CLOUD_GRANTS -ErrorAction SilentlyContinue

$pg = @('-X','-v','ON_ERROR_STOP=1','-h',$env:SL_NEON_HOST,'-p','5432','-d',$env:SL_NEON_DB)
psql @pg -U $env:SL_NEON_INSTALLER -W
```

В psql перед миграцией запросить версию, БД, роли и TLS. Подключение должно подтвердить заданный endpoint, БД и установщика.

```sql
SELECT current_database(), current_user, session_user, current_schema(),
       current_setting('server_version_num') AS postgres_version,
       (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) AS tls;
```

### 2.2 Подготовить ограниченные роли

На новой выделенной БД доверенный инфраструктурный администратор создаёт роли один раз после проверки, что имена свободны. Пароли вводятся скрыто через psql, отдельно для каждой роли. Установщик должен остаться отдельным логином.

```sql
CREATE ROLE shiftlens_access_operator LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE shiftlens_runtime LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS NOINHERIT;
\password shiftlens_access_operator
\password shiftlens_runtime

SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls
FROM pg_roles WHERE rolname IN ('shiftlens_access_operator','shiftlens_runtime',current_user);

SELECT pg_get_userbyid(roleid) AS granted_role,
       pg_get_userbyid(member) AS member,
       pg_get_userbyid(grantor) AS grantor, admin_option, inherit_option, set_option
FROM pg_auth_members
WHERE roleid IN ('shiftlens_access_operator'::regrole, 'shiftlens_runtime'::regrole)
   OR member IN ('shiftlens_access_operator'::regrole, 'shiftlens_runtime'::regrole);

SELECT rolname,
       has_schema_privilege(oid,'public','CREATE') AS schema_create,
       oid=(SELECT datdba FROM pg_database WHERE datname=current_database()) AS db_owner,
       oid=(SELECT nspowner FROM pg_namespace WHERE nspname='public') AS schema_owner
FROM pg_roles WHERE rolname IN ('shiftlens_access_operator','shiftlens_runtime');
```

Ожидания: PostgreSQL 16, TLS true, два ограниченных логина без перечисленных атрибутов, запрос членства пуст по обоим направлениям и три булевых поля последнего запроса false. Включая режим ADMIN-only, лишние рёбра недопустимы. PostgreSQL может выдать создателю роли административное членство автоматически. Здесь требуется проверка до продолжения и финальный аудит самого v3.1. Не выдавать MAINTAINER экспертам. [Матрица Cloud Access v3.1](CLOUD-ACCESS-RUNBOOK.md)

### 2.3 Миграция и импорт

Использовать отдельный URL установщика `postgresql+psycopg://…` с `sslmode=verify-full`, `gssencmode=disable` и `sslrootcert` с путём к согласованному CA. Percent-encode пароль и путь в URL при формировании в менеджере секретов. В этом блоке URL вводится скрыто. Не включать shell transcription и не печатать переменную.

```powershell
$env:DATABASE_URL = [Net.NetworkCredential]::new('',(Read-Host 'Прямой TLS DATABASE_URL установщика' -AsSecureString)).Password
try {
@'
import os
from sqlalchemy import create_engine, text
from backend.app.persistence import postgres_url
u=postgres_url()
assert u.host==os.environ['SL_NEON_HOST'] and u.database==os.environ['SL_NEON_DB']
assert u.username==os.environ['SL_NEON_INSTALLER'] and (u.port or 5432)==5432
assert u.query.get('sslmode')=='verify-full' and u.query.get('gssencmode')=='disable'
assert u.query.get('sslrootcert') and not ({'options','host','hostaddr','service'} & u.query.keys())
with create_engine(u, hide_parameters=True).connect() as c:
    assert c.execute(text("SELECT current_database(),session_user,current_schema(),ssl "
        "FROM pg_stat_ssl WHERE pid=pg_backend_pid()")).one()==(u.database,u.username,'public',True)
    assert 160000 <= int(c.execute(text("SHOW server_version_num")).scalar_one()) < 170000
print('Migration target and verified TLS confirmed')
'@ | python -
    if ($LASTEXITCODE) { throw 'Не подтверждена миграционная БД' }
    python -m alembic upgrade 0005_history_read_grants
    if ($LASTEXITCODE) { throw 'Миграция остановлена' }
    python -m alembic current
    if ($LASTEXITCODE) { throw 'Не прочитана ревизия' }
    $expected = @('cycles','messages','notes','planned_breaks','quality','shifts','states') | ForEach-Object {
        "participant-data/basic/S01/$_.csv"; "participant-data/advanced/$_.csv"
    }
    $seen = @()
    foreach ($line in Get-Content 'participant-data/SHA256SUMS.txt') {
        $hash,$file = $line -split '  ',2
        if ($file -cnotin $expected -or $file -cin $seen -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $hash) { throw 'Нарушена целостность CSV' }
        $seen += $file
    }
    if ($seen.Count -ne 14) { throw 'Ожидались 14 оригинальных файлов' }
@'
from pathlib import Path
from backend.app.history_access import APPROVED_BUNDLES
from backend.app.imports import load_history, load_shift
from backend.app.local_admin import create_actor
from backend.app.persistence import engine_from_env, schema_ready, store_import, store_history_import
e=engine_from_env()
assert schema_ready(e)
basic=load_shift(Path('participant-data/basic/S01'))
advanced=load_history(Path('participant-data/advanced'))
assert {basic.bundle_sha256,advanced.bundle_sha256} == APPROVED_BUNDLES
actor=create_actor(e,'MAINTAINER')
one,_=store_import(e,basic,actor)
history,_=store_history_import(e,advanced,actor)
assert one['bundle_sha256']==basic.bundle_sha256 and len(history['shifts'])==9
print('PUBLIC_BUNDLE_SHA256='+basic.bundle_sha256)
print('SHIFTLENS_HISTORY_READ_BUNDLE_SHA256='+basic.bundle_sha256+','+advanced.bundle_sha256)
'@ | python -
    if ($LASTEXITCODE) { throw 'Импорт не принят' }
} finally { Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue }
```

Записать выведенные два несекретных allowlist. Повторный импорт возвращает прежние смены. Для обновления уже используемой БД сначала сделать резервную копию с владельцами и ACL, проверить восстановление на выделенной БД и только потом мигрировать.

### 2.4 Runtime ACL и установка Cloud Access v3.1

В psql под подтверждённым установщиком выполнить блок для выделенной схемы. Предпосылка — runtime создан без наследуемых прав и неприменимых default grants. Runtime не используется для импортов или управления токенами. Выдача INSERT в журнал квот не требуется для текущего выпуска с отключённым провайдером.

```sql
BEGIN;
GRANT USAGE ON SCHEMA public TO shiftlens_runtime;
GRANT SELECT ON TABLE public.alembic_version, public.actors, public.access_tokens, public.history_read_grants,
    public.shifts, public.imports, public.state_intervals, public.quality_summaries, public.cycles,
    public.history_import_batches, public.history_import_shifts, public.stop_events, public.stop_decisions,
    public.stop_evidence, public.source_evidence, public.ai_analyses, public.ai_evidence,
    public.analysis_requests, public.groq_quota_attempts TO shiftlens_runtime;
GRANT SELECT (import_id,source_kind) ON public.source_files TO shiftlens_runtime;
GRANT SELECT (batch_id) ON public.history_import_files TO shiftlens_runtime;
GRANT INSERT ON public.stop_decisions, public.analysis_requests, public.ai_analyses TO shiftlens_runtime;
GRANT UPDATE (decision_version) ON public.stop_events TO shiftlens_runtime;
GRANT UPDATE (analysis_id,quota_blocked) ON public.analysis_requests TO shiftlens_runtime;
GRANT UPDATE (state,finished_at,blocked,reason) ON public.groq_quota_attempts TO shiftlens_runtime;
COMMIT;
```

Сформировать SQL из принятых LF-байтов. Сохранить UUID установки в закрытом журнале без паролей. Для уже установленной схемы применять status существующей установки и сверку вместо повторного install.

```powershell
$sqlFile = Join-Path ([IO.Path]::GetTempPath()) "shiftlens-access-$($env:SL_INSTALLATION_ID).sql"
$env:SL_SQL_FILE = $sqlFile
@'
import os
from pathlib import Path
from uuid import UUID
from scripts.cloud_access_admin import install_sql
sql=install_sql('public',os.environ['SL_NEON_INSTALLER'],os.environ['SL_NEON_OPERATOR'],
                os.environ['SL_NEON_RUNTIME'],UUID(os.environ['SL_INSTALLATION_ID']))
Path(os.environ['SL_SQL_FILE']).write_bytes(sql.encode('utf-8'))
'@ | python -
if ($LASTEXITCODE) { throw 'Не прошла проверка SHA-256 шаблона Cloud Access' }
psql @pg -U $env:SL_NEON_INSTALLER -W -f $sqlFile
if ($LASTEXITCODE) { throw 'Cloud Access v3.1 не прошёл аудит ролей или ACL' }
Remove-Item -LiteralPath $sqlFile
```

Повторить проверки роли runtime и оператора с их прямыми подключениями. Для runtime проверка `SELECT version_num FROM public.alembic_version` подтверждает 0005; EXECUTE `public.cloud_access_assert_v3()` должен быть запрещён. Для оператора успешный status через CLI подтверждает целевой хост, TLS, ревизию, владельца и матрицу ACL. Проверку прав на реальном Neon выполнить до выдачи экспертных токенов. При отказе установка считается заблокированной. [Принятый шаблон и ограничения](CLOUD-ACCESS-RUNBOOK.md)

## 3. Render · FastAPI на Free

Владелец Render выбирает **New → Web Service**, GitHub и нужный публичный commit, тип **Free**, корневой каталог репозитория. Build Command и Start Command:

```sh
python -m pip install -r backend/requirements.txt
```

```sh
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port "$PORT"
```

В Dashboard выставить `PYTHON_VERSION=3.12.10`, Health Check Path `/readyz`. `/healthz` проверяет HTTP-процесс, `/readyz` — БД и миграции. Добавить runtime `DATABASE_URL` через защищённые настройки, а CA при необходимости через Secret File `neon-ca.pem`, доступный по `/etc/secrets/neon-ca.pem`. Сверить этот путь в выбранной среде. В URL оставить `sslmode=verify-full&gssencmode=disable&sslrootcert=/etc/secrets/neon-ca.pem`. Использовать runtime LOGIN, настроить точный origin Pages и два allowlist из импорта. В Render не передавать административный URL и ключи ИИ. [Render FastAPI](https://render.com/docs/deploy-fastapi) · [Health Checks](https://render.com/docs/health-checks) · [Environment и Secret Files](https://render.com/docs/configure-environment-variables)

После развёртывания подтвердить два HTTP 200 и корректный CORS. Free-инстанс может засыпать; проверить холодный старт из чистого сеанса заранее. [Render Free](https://render.com/docs/free)

```powershell
$api = 'https://<фактический Render origin>'
$front = 'https://<фактический Pages origin>'
(Invoke-RestMethod "$api/healthz").status
(Invoke-RestMethod "$api/readyz").status
$preflight = Invoke-WebRequest -Method Options "$api/api/v1/history/shifts" -Headers @{
  Origin = $front; 'Access-Control-Request-Method' = 'GET'; 'Access-Control-Request-Headers' = 'authorization'
}
if ($preflight.Headers['Access-Control-Allow-Origin'] -ne $front) { throw 'CORS не подтвердился' }
```

Повторить OPTIONS с посторонним origin, убедиться, что он не разрешён. Если Pages origin изменился, обновить Render CORS перед внешней проверкой. Не включать `*`.

## 4. Cloudflare Pages · React из lock-файла

Владелец Pages выбирает проект Pages с Git-интеграцией, Free, production branch `main`, **Root directory** `frontend`, **Build output directory** `dist`. Установить `NODE_VERSION=24.22.1`, `SKIP_DEPENDENCY_INSTALL=1`, `VITE_API_BASE_URL=https://<Render hostname>` без `/api/v1` и `VITE_AI_ANALYSIS_ENABLED=false` в production и preview. Build command:

```sh
npm view zrender@6.0.0 version --registry=https://registry.npmjs.org/ && npm ci --no-audit --no-fund && npm run build
```

`npm ci` использует принятый `frontend/package-lock.json` и проверяет integrity пакетов. При недоступности `zrender@6.0.0` остановить сборку и записать ошибку. Lock-файл и версии сохраняются в рамках Feature Freeze. Проверить, что в `dist` отсутствуют секреты. [Cloudflare Pages Build configuration](https://developers.cloudflare.com/pages/configuration/build-configuration/) · [Build image и SKIP_DEPENDENCY_INSTALL](https://developers.cloudflare.com/pages/configuration/build-image/) · [Релиз zrender 6.0.0](https://github.com/ecomfe/zrender/releases/tag/6.0.0)

## 5. Доступ экспертов и внешняя проверка

Владелец токенов работает локальным CLI с прямым verified TLS. Сначала выпустить отдельные короткоживущие QA-токены и пройти сценарий в другом браузере или профиле, из внешней сети, без сессии владельца. Для QA задать текущий UTC ISO и срок, например один час. После проверки отозвать QA-токены.

Для экспертов создать отдельные URL-safe секреты длиной 43–128 символов в менеджере паролей. CLI запрашивает пароль БД и токен скрыто. UUID операций записать отдельно, секреты публиковать только в согласованном защищённом канале для экспертов. Токены в браузере вводятся через «Доступ по токену». Для истории нужен отдельный HISTORY_READER, для ручного решения — отдельный MASTER. MASTER не получает автоматически доступ к истории.

```powershell
$argsAccess = @('--host',$env:SL_NEON_HOST,'--port','5432','--database',$env:SL_NEON_DB,
    '--schema','public','--revision','0005_history_read_grants','--installation-id',$env:SL_INSTALLATION_ID,
    '--admin-user',$env:SL_NEON_OPERATOR,'--runtime-user',$env:SL_NEON_RUNTIME,'--ca-file',$env:PGSSLROOTCERT)
$basic = 'e21189c0df7b4dc4e7d1bfb99ea8c1b2f4c8a444a2a6484a571dce9b48e1938d'
$advanced = '91a085ab3268133c87a964b7889cb43f55a405113b6bf6e02b3eb576bf5e75ee'
$readerOp = [guid]::NewGuid().ToString()
$masterOp = [guid]::NewGuid().ToString()
$from = '2026-12-02T00:00:00+05:00'
$until = '2026-12-04T00:00:00+05:00'
python -m scripts.cloud_access_admin @argsAccess issue --operation-id $readerOp --role HISTORY_READER --starts-at $from --expires-at $until --bundle $basic --bundle $advanced
if ($LASTEXITCODE) { throw 'Проверить status этого же UUID перед повтором' }
python -m scripts.cloud_access_admin @argsAccess issue --operation-id $masterOp --role MASTER --starts-at $from --expires-at $until
if ($LASTEXITCODE) { throw 'Проверить status этого же UUID перед повтором' }
python -m scripts.cloud_access_admin @argsAccess status --operation-id $readerOp
python -m scripts.cloud_access_admin @argsAccess status --operation-id $masterOp
```

Окно длится ровно 48 часов, правая граница исключена. До его начала ожидается `SCHEDULED` для обоих экспертных токенов. В начале окна подтвердить `ACTIVE` и пройти обе роли. Если CLI вернул неопределённый итог, повторить `status` с тем же UUID. По завершении окна отозвать обе записи:

```powershell
python -m scripts.cloud_access_admin @argsAccess revoke --operation-id $readerOp
python -m scripts.cloud_access_admin @argsAccess revoke --operation-id $masterOp
```

### Критерии перед необратимой отправкой

- В стороннем браузере открыть **оба** внешних URL. GitHub должен открываться без входа; публичный S01 показывает 76% OEE, 132 шт. недовыпуска, 50 мин STOP. Проверить чистый сеанс после ожидания холодного запуска.
- Без токена история закрыта. С QA HISTORY_READER открыть две страницы, S06 и S10, прямой переход по номеру смены при 390 px. Запись и управление токенами недоступны. С отдельным QA MASTER сохранить ручное решение, перезагрузить и сверить его версию, OEE и STOP. Кнопка ИИ отключена и не отправляет POST. Перед началом оценки сверить состояние экспертных токенов.
- Капитан сверяет семь полей финальной формы: название команды из заявки, кейс OEE, URL прототипа, URL публичного GitHub, описание, данные доступа при необходимости и контакты капитана. Передача данных доступа — по согласованному каналу. Дедлайн по согласованному плану сдачи — **1 декабря 2026, 12:00 UTC+05:00**. Период оценки — 2–3 декабря. Контакты не попадают в этот репозиторий.

Сохранить идентификатор отправленной ревизии и несекретный протокол проверки. При сбое вернуть последнюю согласованную пару Frontend/API и применять проверенный план восстановления БД. Реальные вызовы Groq в пределах текущего выпуска не требуются.

[Переменные окружения](ENVIRONMENT.md) · [Требования и статус](CHECKLIST.md)
