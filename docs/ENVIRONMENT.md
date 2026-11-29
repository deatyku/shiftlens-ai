# Конфигурация конкурсного релиза

| Где | Параметры |
| --- | --- |
| Production FastAPI | `DATABASE_URL` для ограниченного runtime на loopback, `CORS_ALLOWED_ORIGINS=https://shiftlens-ai.pages.dev`, `PUBLIC_BUNDLE_SHA256` для Basic, `SHIFTLENS_HISTORY_READ_BUNDLE_SHA256` для Basic и Advanced. |
| Видимость DEMO | `SHIFTLENS_GROQ_DEMO_FIXTURE_VISIBLE=1` на сервере. DEMO и сохранённые Evidence-First ответы видит MASTER. |
| Production Vite | `VITE_API_BASE_URL=https://larptop.taile2877a.ts.net`, `VITE_AI_ANALYSIS_ENABLED=false`, `VITE_AI_DEMO_ENABLED=true`. Встраиваются при сборке. |
| Обычный локальный запуск | Обе настройки Vite для AI — `false`. `POSTGRES_*` задать для отдельной локальной PostgreSQL. |
| Локальная регрессия | `POSTGRES_TEST_URL` для выделенной тестовой БД, `S01_CSV_DIR` и `HISTORY_CSV_DIR` для разрешённых входов. |

`APPROVED_REPORT_SHA256 = None` — константа допуска. Штатная задача Windows не включает отправки Groq. Секреты БД и ключи хранятся локально, доступ эксперта передаётся по закрытому каналу. Отдельное согласованное окно, настройки Usage, обновление и откат описаны в [действующем runbook](DEPLOYMENT-RUNBOOK.md). Конфигурация Render и Neon относится к архивному варианту.
