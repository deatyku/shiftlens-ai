# Развёртывание конкурсного релиза

Публичный стенд работает в Cloudflare Pages и Render. Production deployment Pages — `e0db7c32-4654-4d3d-b833-bb0d9c276499`. [Результаты публичной приёмки](PUBLIC-FINAL-ACCEPTANCE.md)

| Компонент | Действующая конфигурация |
| --- | --- |
| Frontend | [Cloudflare Pages](https://shiftlens-ai.pages.dev/), Free, Direct Upload принятой сборки. |
| Публичный HTTPS API | [FastAPI на Render Free](https://shiftlens-cloud-rehearsal.onrender.com/readyz). Сервер разрешает точные CORS origin Production и Preview. |
| Данные | Render PostgreSQL 16 Free, Alembic `0005_history_read_grants`, TLS `verify-full`, ограниченная роль приложения. Десять производственных смен, отдельный DEMO и 13 записей журнала Groq на момент переключения. |
| Экспертный доступ | MASTER для решений и сохранённых результатов. HISTORY_READER для истории с грантами наборов. Действующие коды сохранены. |
| Groq | Три ранее принятых результата доступны на чтение. В облаке нет ключа Groq и активных дневных разрешений. Новые запросы отключены. |

Холодный запуск после простоя в репетиции занял 39,2 и 39,5 секунды. При первом открытии планируйте около 40–60 секунд. Бесплатная PostgreSQL истекает **30 декабря 2026 года**. Дампы перед переключением хранятся отдельно в закрытом хранилище. [Ограничения Render Free](https://render.com/docs/free)

Прежний маршрут через Docker Desktop, локальный FastAPI и Tailscale Funnel сохранён как вариант контролируемого отката. Публичный стенд проверен при остановленных домашних сервисах. [Действующий runbook](DEPLOYMENT-RUNBOOK.md) · [Переменные окружения](ENVIRONMENT.md) · [Политика AI](AI-SPEC.md)
