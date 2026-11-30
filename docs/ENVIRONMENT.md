# Конфигурация конкурсного релиза

| Где | Параметры |
| --- | --- |
| Production FastAPI | Закрытая `DATABASE_URL` ограниченной роли Render PostgreSQL с `sslmode=verify-full` и `sslrootcert=system`. `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt`. CORS разрешает точные адреса Production и Preview. `PUBLIC_BUNDLE_SHA256` для Basic, `SHIFTLENS_HISTORY_READ_BUNDLE_SHA256` для Basic и Advanced. |
| Видимость DEMO | `SHIFTLENS_GROQ_DEMO_FIXTURE_VISIBLE=1` на сервере. DEMO и сохранённые Evidence-First ответы видит MASTER. |
| Production Vite | `VITE_API_BASE_URL=https://shiftlens-cloud-rehearsal.onrender.com`, `VITE_AI_ANALYSIS_ENABLED=false`, `VITE_AI_DEMO_ENABLED=true`. Встраиваются при сборке. |
| Обычный локальный запуск | Обе настройки Vite для AI — `false`. `POSTGRES_*` задать для отдельной локальной PostgreSQL. |
| Локальная регрессия | `POSTGRES_TEST_URL` для выделенной тестовой БД, `S01_CSV_DIR` и `HISTORY_CSV_DIR` для разрешённых входов. |

`APPROVED_REPORT_SHA256 = None` — константа допуска. Облачный FastAPI работает без ключа и активных дневных разрешений Groq. Строка подключения хранится в защищённых настройках Render. Экспертные коды передаются по закрытому каналу. [Действующий runbook](DEPLOYMENT-RUNBOOK.md)
