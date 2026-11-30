import { expect, test, type Page } from '@playwright/test'
import type { Category, Interval, ShiftDetail } from '../src/api'

const shift: ShiftDetail = {
  shift_id: '11111111-1111-4111-8111-111111111111', source_shift_id: 'S01', machine_id: 'TPA-01',
  product: 'Тестовое изделие', start_at: '2026-11-01T08:00:00+05:00', end_at: '2026-11-01T16:00:00+05:00',
  coverage_percent: '100.00',
  time: { shift_seconds: 28800, planned_seconds: 27000, run_seconds: 24000, stop_seconds: 3000,
    break_seconds: 1800, unknown_seconds: 0, observed_seconds: 27000 },
  standard: { ideal_cycle_s: '30', active_cavities: 2 },
  production: { target_good: 1500, produced: 1440, good: 1368, rejected: 72, shortfall: 132 },
  metrics: { oee_percent: '76.00', availability_percent: '88.89', performance_percent: '90.00', quality_percent: '95.00' },
  losses: { theoretical_parts: '1800.00', availability_parts: '200.00', performance_parts: '160.00',
    quality_parts: '72.00', total_gap_from_theoretical_parts: '432.00' },
  warnings: [],
}

const clock = (value: string) => '2026-11-01T' + value + ':00+05:00'
const timeline = ([
  ['08:00', '09:40', 'RUN', null], ['09:40', '10:10', 'STOP', 'stop-one'],
  ['10:10', '11:50', 'RUN', null], ['11:50', '12:20', 'BREAK', null],
  ['12:20', '14:00', 'RUN', null], ['14:00', '14:20', 'STOP', 'stop-two'], ['14:20', '16:00', 'RUN', null],
] as const).map(([start, end, kind, event_id], index): Interval => ({
  state_interval_id: String(index), record_id: 'T-' + index, event_id, kind,
  start_at: clock(start), end_at: clock(end), duration_seconds: (Date.parse(clock(end)) - Date.parse(clock(start))) / 1000,
}))
const stops = timeline.filter((item) => item.event_id).map((item) => ({
  event_id: item.event_id, state_record_id: item.record_id, shift_id: shift.shift_id,
  start_at: item.start_at, end_at: item.end_at, duration_seconds: item.duration_seconds,
}))

async function fixture(page: Page, shouldFail = () => false) {
  let saved: { category: Category; comment: string; version: number } | null = null
  let protectedWrites = 0
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname.replace('/api/v1', '')
    const signedIn = req.headers().authorization === 'Bearer fixture-token'
    if (path === '/access') return route.fulfill({ json: { master: signedIn, history: false } })
    if (path === '/shifts' && shouldFail()) {
      await route.fulfill({ status: 503, json: {} })
    } else if (path === '/shifts') await route.fulfill({ json: { items: [shift] } })
    else if (path.endsWith('/timeline')) await route.fulfill({ json: { items: timeline } })
    else if (path.endsWith('/stop-events')) await route.fulfill({ json: { items: stops } })
    else if (path.endsWith('/decision') && req.method() === 'PUT') {
      const payload = req.postDataJSON()
      expect(signedIn).toBeTruthy()
      expect(payload.expected_version).toBe(saved?.version ?? 0)
      saved = { category: payload.category, comment: payload.comment, version: payload.expected_version + 1 }
      protectedWrites++
      await route.fulfill({ json: { decision: saved } })
    } else if (path.includes('/stop-events/')) await route.fulfill({ json: {
      ...stops[path.endsWith('stop-one') ? 0 : 1],
      ...(signedIn ? { decision_version: saved?.version ?? 0, current_decision: saved } : {}),
      evidence: [
        { evidence_id: 'C-1', kind: 'CONTROLLER_MESSAGE', text: 'Тестовый контроллер зарегистрировал остановку.', message_at: clock('09:41'), matched_stop_count: 1 },
        { evidence_id: 'N-1', kind: 'SUPERVISOR_NOTE', text: 'Тестовая заметка о проверке оборудования.', start_at: clock('09:45'), end_at: clock('09:55'), matched_stop_count: 1 },
      ],
    } })
    else if (path === '/shifts/' + shift.shift_id) await route.fulfill({ json: {
      ...shift,
      production: { ...shift.production, plan_completion_percent: '91.20' },
      ...(signedIn ? { downtime_by_reason: {
        breakdown_seconds: 0, changeover_seconds: 0, material_wait_seconds: saved ? 1800 : 0,
        other_seconds: 0, unresolved_seconds: saved ? 1200 : 3000, total_seconds: 3000,
      } } : {}),
    } })
    else await route.fulfill({ status: 404, json: {} })
  })
  return () => protectedWrites
}

test('демо показывает NEEDS_REVIEW и маркирует сохранённый ответ без повторной отправки', async ({ page }) => {
  test.skip(process.env.VITE_AI_DEMO_ENABLED !== 'true')
  const decisionWrites = await fixture(page)
  const original = 'Сырьё  поступило к концу остановки.\nОператор:  «Пуск».'
  const result = {
    analysis_id: 'demo-result', status: 'NEEDS_REVIEW', result_origin: 'MODEL', suggested_category: null,
    explanation: null, evidence_ids: ['C-1'], model: 'openai/gpt-oss-20b',
    cited_evidence: [{ evidence_id: 'C-1', kind: 'CONTROLLER_MESSAGE', text: original }],
    prompt_version: 'groq-evidence-first-v2-demo', analyzed_at: clock('10:11'), error_code: null,
  }
  let sends = 0
  await page.route('**/api/v1/stop-events/stop-one', (route) => sends ? route.fulfill({ json: {
    ...stops[0], evidence: [], current_decision: null, decision_version: 0,
    latest_demo_analysis: result, latest_analysis: result,
  } }) : route.fallback())
  await page.route(/\/api\/v1\/stop-events\/stop-one\/analyses\?demo=true$/, (route) => {
    expect(route.request().method()).toBe('POST')
    sends++
    return route.fulfill({ status: 201, json: result })
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  const open = page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' })
  await open.click()
  await expect(page.getByText('Демонстрационный AI-анализ. Полная квалификация модели не завершена. Решение принимает мастер')).toBeVisible()
  await page.getByRole('button', { name: 'Запросить анализ' }).click()
  await expect(page.getByText('Нужна проверка мастера')).toBeVisible()
  const quote = page.getByRole('list', { name: 'Исходные свидетельства анализа' }).locator('blockquote')
  await expect(quote).toBeVisible()
  expect(await quote.textContent()).toBe(original)
  await expect(page.getByLabel('Категория')).toHaveValue('')
  await expect(page.getByText('Повторное использование сохранённого ответа Groq.')).toHaveCount(0)
  await page.getByRole('button', { name: 'Закрыть' }).click()
  await open.click()
  await expect(page.getByText('Повторное использование сохранённого ответа Groq.')).toBeVisible()
  expect(await quote.textContent()).toBe(original)
  await expect(page.getByText('76,00 %')).toBeVisible()
  expect(sends).toBe(1)
  expect(decisionWrites()).toBe(0)
})

test('разбор смены и источники доступны с клавиатуры', async ({ page }) => {
  const writes = await fixture(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  await expect(page.getByText('76,00 %')).toBeVisible()
  await expect(page.getByText('Потери выпуска')).toBeVisible()
  const table = page.getByText('Показать интервалы таблицей')
  await table.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('table').first().getByText('11:50–12:20')).toBeVisible()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Остановка 09:40–10:10' })).toBeVisible()
  await expect(page.getByText('Тестовая заметка о проверке оборудования.')).toBeVisible()
  await expect(page.getByLabel('Категория')).toHaveCount(0)
  expect(writes()).toBe(0)
})

test('API отдаёт процент плана, а мастер видит распределение простоев', async ({ page }) => {
  await fixture(page)
  await page.goto('/')
  await expect(page.getByText('91,20 %')).toBeVisible()
  await expect(page.getByText(/132 шт\. до плана в 1\s500 шт\./)).toBeVisible()
  await expect(page.getByText(/От теоретической мощности в 1\s800 шт\./)).toBeVisible()
  await expect(page.getByText('432 шт.', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByRole('region', { name: 'Простой по причинам' })).toContainText('Без причины')
})

test('при потере ответа анализа экран перечитывает карточку и не отправляет запрос сам', async ({ page }) => {
  await fixture(page)
  const sequence: string[] = []
  const keys: string[] = []
  await page.route('**/api/v1/stop-events/stop-one', async (route) => {
    sequence.push('GET')
    await route.fallback()
  })
  await page.route('**/api/v1/stop-events/stop-one/analyses', async (route) => {
    sequence.push('POST')
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length === 1) await route.abort()
    else await route.fulfill({ status: 201, json: {
      status: 'PROVIDER_UNAVAILABLE', result_origin: 'SYSTEM', error_code: 'PROVIDER_DISABLED',
      suggested_category: null, explanation: null, evidence_ids: [],
    } })
  })
  await page.goto('http://127.0.0.1:4175/')
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await page.getByRole('button', { name: 'Запросить анализ' }).click()
  await expect(page.getByText('Ответ анализа не получен. Карточка перечитана.')).toBeVisible()
  expect(sequence[0]).toBe('GET')
  expect(sequence.slice(sequence.indexOf('POST'))).toEqual(['POST', 'GET'])
  await page.getByRole('button', { name: 'Запросить анализ' }).click()
  await expect(page.getByText('ИИ-анализ недоступен. Причину можно указать вручную.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Запросить анализ' })).toBeDisabled()
  expect(keys[0]).toMatch(/^[0-9a-f-]{36}$/)
  expect(keys).toEqual([keys[0], keys[0]])
  await expect(page.getByLabel('Категория')).toBeEnabled()
})

test('запрос анализа различает ожидание и отказ в полномочиях', async ({ page }) => {
  await fixture(page)
  let answer!: () => void
  const pending = new Promise<void>((resolve) => { answer = resolve })
  await page.route('**/stop-events/stop-one/analyses', async (route) => {
    await pending
    await route.fulfill({ status: 403, json: {} })
  })
  await page.goto('http://127.0.0.1:4175/')
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await page.getByRole('button', { name: 'Запросить анализ' }).click()
  try {
    await expect(page.getByRole('button', { name: 'Анализ выполняется…' })).toBeDisabled()
  } finally { answer() }
  await expect(page.getByText('Для запроса ИИ-анализа нужны права мастера.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Запросить анализ' })).toBeDisabled()
})

test('ручное решение сохраняется отдельно от показателей', async ({ page }) => {
  const writes = await fixture(page)
  const analyses: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/analyses')) analyses.push(request.url())
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByText('ИИ-анализ недоступен. Причину можно указать вручную.')).toBeVisible()
  const analyze = page.getByRole('button', { name: 'Запросить анализ' })
  await expect(analyze).toBeDisabled()
  await analyze.evaluate((button: HTMLButtonElement) => button.click())
  await page.getByLabel('Категория').selectOption('MATERIAL_WAIT')
  await page.getByLabel('Комментарий').fill('Уточнено мастером')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect(page.getByText('Решение сохранено.')).toBeVisible()
  await expect(page.getByText('76,00 %')).toBeVisible()
  await page.getByRole('button', { name: 'Закрыть', exact: true }).click()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByLabel('Категория')).toHaveValue('MATERIAL_WAIT')
  expect(writes()).toBe(1)
  expect(analyses).toHaveLength(0)
})

test('повтор загрузки после ошибки и узкий экран', async ({ page }) => {
  let failure = true
  await fixture(page, () => failure)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect(page.getByRole('alert')).toContainText('Сервис недоступен')
  failure = false
  await page.getByRole('button', { name: 'Обновить данные' }).click()
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('сохранённый конфликт требует уточнения без автоматической категории и POST', async ({ page }) => {
  const decisionWrites = await fixture(page)
  const citations = [
    { evidence_id: 'C-1', kind: 'CONTROLLER_MESSAGE', text: 'Дозатор остановился.  Сырьё отсутствует.\nЗапись 09:41.' },
    { evidence_id: 'N-1', kind: 'SUPERVISOR_NOTE', text: 'Сырьё было в дозаторе. Оператор менял настройки.' },
  ]
  let posts = 0
  await page.route('**/api/v1/stop-events/stop-one', (route) => route.fulfill({ json: {
    ...stops[0], evidence: [], decision_version: 0, current_decision: null,
    latest_demo_analysis: {
      analysis_id: 'fixture-only-result', status: 'NEEDS_REVIEW', result_origin: 'MODEL', suggested_category: null,
      explanation: null, cited_evidence: citations, evidence_ids: ['C-1', 'N-1'], model: 'test-only',
      prompt_version: 'test-only', analyzed_at: clock('10:11'), error_code: null,
    },
  } }))
  page.on('request', request => { if (request.method() === 'POST') posts++ })
  await page.goto('/')
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-token')
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByRole('heading', { name: 'Что уточнить мастеру' })).toBeVisible()
  const rendered = page.getByRole('list', { name: 'Исходные свидетельства анализа' }).locator('blockquote')
  expect(await rendered.allTextContents()).toEqual(citations.map(value => value.text))
  await expect(page.getByLabel('Категория')).toHaveValue('')
  await expect(page.getByRole('button', { name: 'Сохранить решение' })).toBeDisabled()
  await page.getByLabel('Категория').selectOption('CHANGEOVER')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect.poll(decisionWrites).toBe(1)
  expect(posts).toBe(0)
})
