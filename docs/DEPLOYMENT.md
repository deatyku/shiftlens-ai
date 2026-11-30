# Развёртывание конкурсного релиза

Финальный Pages deployment `8f42a347-6408-4518-aead-2c418e3ec6c9` и минутный запуск FastAPI проверены в production. [Результаты публичной приёмки](PUBLIC-FINAL-ACCEPTANCE.md)

| Компонент | Действующая конфигурация |
| --- | --- |
| Frontend | [Cloudflare Pages](https://shiftlens-ai.pages.dev/), Free, Direct Upload принятой сборки. Vite встраивает публичный API origin. |
| Публичный HTTPS API | [Tailscale Funnel](https://larptop.taile2877a.ts.net/readyz) передаёт запросы локальному FastAPI на `127.0.0.1:48080`. CORS разрешает только `https://shiftlens-ai.pages.dev`. |
| Данные | PostgreSQL 16 в Docker Desktop, `shiftlens_eval` на `127.0.0.1:15479`, миграция `0005_history_read_grants`. В БД десять производственных смен, отдельный DEMO и единый журнал Groq. |
| Восстановление | Docker Desktop после входа в Windows, контейнер с `unless-stopped`, задача `ShiftLens Hackathon API` повторяется раз в минуту с `IgnoreNew` и ждёт готовности PostgreSQL, Tailscale сохраняет маршрут Funnel. |
| Экспертный доступ | MASTER для решений и сохранённых результатов. HISTORY_READER для истории, с грантами наборов. Выдача токенов — локальная административная операция. |
| Groq | Штатный launcher поднимает API в режиме просмотра сохранённых результатов и ручных решений. Дневные допуски неактивны. Полный допуск отсутствует. |

База и административные операции остаются на компьютере владельца. [Действующий runbook](DEPLOYMENT-RUNBOOK.md) · [Переменные окружения](ENVIRONMENT.md) · [Политика AI](AI-SPEC.md)

Render и Neon рассматривались на этапе подготовки и в конкурсной поставке не используются. Пошаговая инструкция этого варианта сохранена как [исторический план](DEPLOYMENT-RUNBOOK.md#исторический-план-neon--render--cloudflare-pages).
