
# Переменные окружения публичного RC

Значения ниже — параметры или формы заполнения. Секреты хранятся в менеджере секретов и в закрытых настройках платформ. В рабочий ZIP, Git и скриншоты они не входят.

| Где | Переменная | Назначение |
|---|---|---|
| Терминал установщика | `DATABASE_URL` | Секретный прямой URL установщика с verified TLS. Только для Alembic и импорта, затем удалить из окружения. |
| Терминал psql и CLI | `PGSSLMODE`, `PGSSLROOTCERT`, `PGGSSENCMODE` | `verify-full`, локальный доверенный CA PEM, `disable`. |
| Терминал psql и CLI | `SL_NEON_HOST`, `SL_NEON_DB`, `SL_NEON_INSTALLER`, `SL_NEON_OPERATOR`, `SL_NEON_RUNTIME`, `SL_INSTALLATION_ID`, `SL_SQL_FILE` | Несекретная конфигурация целевого подключения и генерации SQL. Хост прямой, порт 5432. UUID сохранить отдельно. |
| Render | `DATABASE_URL` | Секретный URL **runtime** с `sslmode=verify-full`, `gssencmode=disable` и CA. |
| Render | `CORS_ALLOWED_ORIGINS` | Точный HTTPS origin Cloudflare Pages, без пути и завершающего слеша. |
| Render | `PUBLIC_BUNDLE_SHA256` | Канонический SHA-256 Basic S01 из импорта. |
| Render | `SHIFTLENS_HISTORY_READ_BUNDLE_SHA256` | Канонические SHA-256 Basic S01 и Advanced S02–S10, разделённые запятой. Нужны отдельные гранты на токены. |
| Render | `PYTHON_VERSION`, `PORT` | `3.12.10`, порт предоставляет Render. |
| Cloudflare Pages | `NODE_VERSION`, `SKIP_DEPENDENCY_INSTALL` | `24.22.1`, `1`. Сборка сама выполняет `npm ci`. |
| Cloudflare Pages | `VITE_API_BASE_URL`, `VITE_AI_ANALYSIS_ENABLED` | HTTPS origin Render без `/api/v1`, `false`. Эти переменные публичные. |
| Локальный Docker | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_PASSWORD` | Выделенная локальная БД, PostgreSQL-логин, loopback, свободный порт, пароль в окружении терминала. |
| Локальная регрессия | `POSTGRES_TEST_URL`, `S01_CSV_DIR`, `HISTORY_CSV_DIR` | Секретный URL отдельной тестовой PostgreSQL и два каталога разрешённых CSV. |

`APPROVED_REPORT_SHA256 = None` — константа допуска в исходниках, а не переменная окружения. `GROQ_API_KEY`, `GEMINI_API_KEY`, `SHIFTLENS_GROQ_ADMISSION`, `SHIFTLENS_GROQ_CLOUD_GRANTS` и переменные `SHIFTLENS_GROQ_FREE_*` оставить незаданными. Секреты HISTORY_READER и MASTER вводятся через парольное приглашение CLI и в поле приложения.

[Пошаговый запуск](DEPLOYMENT-RUNBOOK.md)

