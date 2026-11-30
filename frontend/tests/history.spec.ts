import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/access', (route) => route.fulfill({ json: { master: false, history: true } }))
  await page.route('**/api/v1/shifts', (route) => route.fulfill({ json: { items: [] } }))
})

const s06 = '86ccdf52-cb9b-48a2-8500-4bff397bfdd6'
const s10 = 'f10fe826-18cc-4f5f-85ec-3dc7cd779678'
const at = (hour: string) => '2026-11-05T' + hour + '+05:00'

function summary(id: string, source: string) {
  const partial = source === 'S10'
  return {
    shift_id: id, source_shift_id: source, machine_id: 'TPA-02', product: 'Крышка',
    start_at: at('08:00:00'), end_at: at('16:00:00'), coverage_percent: partial ? '77.78' : '100.00',
    metrics: {
      scope: partial ? 'OBSERVED_WINDOW' : 'WHOLE_SHIFT', oee_percent: partial ? '78.77' : '81.67',
      full_shift_oee_percent: partial ? null : '81.67', availability_percent: '92.67',
      performance_percent: '91.80', quality_percent: '96.00',
    },
    reject_rate_percent: partial ? '2.79' : '4.00',
    quality_scope: partial ? 'observed_cycles_only' : 'whole_shift',
  }
}

test('история фильтруется на сервере и различает S06 и наблюдаемую S10', async ({ page }) => {
  const queries: URLSearchParams[] = []
  await page.route('**/api/v1/history/**', async (route) => {
    const url = new URL(route.request().url())
    expect(route.request().headers().authorization).toBe('Bearer fixture-reader')
    if (url.pathname.endsWith('/shifts')) {
      queries.push(url.searchParams)
      const offset = Number(url.searchParams.get('offset'))
      const filtered = url.searchParams.get('source_shift_id')
      const items = filtered === 'NONE' ? [] : [offset === 0 ? summary(s06, 'S06') : summary(s10, 'S10')]
      await route.fulfill({ json: { items, pagination: { limit: 1, offset, total: items.length ? 2 : 0 } } })
    } else if (url.pathname.endsWith('/timeline')) {
      await route.fulfill({ json: { items: [{
        state_interval_id: 'fixture-gap', record_id: 'fixture-gap', kind: 'NO_SIGNAL',
        start_at: at('12:08:00'), end_at: at('13:48:00'), duration_seconds: 6000, event_id: null,
      }] } })
    } else if (url.pathname.endsWith('/slow-cycles')) {
      await route.fulfill({ json: { items: url.pathname.includes(s06) ? [{
        first_cycle_no: 722, last_cycle_no: 818, start_at: at('14:12:36'), end_at: at('15:00:00'),
        cycle_count: 97, ideal_cycle_s: '24', max_duration_s: 33, duration_counts: { '32': 93, '33': 4 },
        excess_seconds: '780', equivalent_parts: '130',
      }] : [] } })
    } else {
      const partial = url.pathname.includes(s10)
      const item = partial ? summary(s10, 'S10') : summary(s06, 'S06')
      await route.fulfill({ json: {
        ...item, time: { shift_seconds: 28800, observed_seconds: 21000, planned_seconds: 27000,
          stop_seconds: 2280, run_seconds: 18720, break_seconds: 1800, unknown_seconds: partial ? 6000 : 0 },
        standard: { ideal_cycle_s: '24', active_cavities: 4 },
        production: { target_good: 3650, produced: 3828, rejected: 153, good: 3675,
          reject_rate_percent: item.reject_rate_percent, quality_scope: item.quality_scope,
          shortfall: partial ? null : 0, plan_completion_percent: partial ? null : '100.68' },
        losses: { availability_parts: '380', performance_parts: '260', performance_seconds: '1560',
          quality_parts: '153', unknown_capacity_parts: '1000' }, warnings: [],
      } })
    }
  })
  await page.goto('/#history')
  await expect(page.getByRole('heading', { name: 'История смен' })).toBeVisible()
  await expect(page.getByText('Войдите по токену, чтобы открыть историю смен.')).toBeVisible()
  await page.getByRole('button', { name: 'История смен', exact: true }).click()
  await page.getByLabel('Токен доступа').fill('fixture-reader')
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.getByRole('link', { name: 'Открыть S06' }).click()
  await expect(page.getByText('33 с × 4')).toBeVisible()
  await expect(page.getByText('4,00 %', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'К истории смен' }).click()
  await page.getByLabel('Станок', { exact: true }).fill('TPA-02')
  await page.getByLabel('С даты').fill('2026-11-05')
  await page.getByRole('button', { name: 'Применить' }).click()
  await expect.poll(() => queries.at(-1)?.get('machine_id')).toBe('TPA-02')
  expect(queries.at(-1)?.get('from')).toBe('2026-11-05T00:00:00+05:00')
  await page.getByRole('button', { name: 'Далее' }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  const table = page.getByRole('region', { name: 'Таблица истории смен' })
  await expect(table).toBeVisible()
  const shiftNumber = table.getByRole('link', { name: 'Смена S10, подробности' })
  await expect(shiftNumber).toBeVisible()
  await table.evaluate((node) => { node.scrollLeft = node.scrollWidth })
  const cell = table.getByRole('rowheader', { name: /S10/ })
  const bounds = await table.boundingBox()
  expect(bounds).not.toBeNull()
  await expect.poll(async () => (await cell.boundingBox())?.x).toBeCloseTo(bounds!.x, 0)
  await table.focus()
  await page.keyboard.press('Tab')
  await expect(shiftNumber).toBeFocused()
  expect(await shiftNumber.evaluate((node) => getComputedStyle(node).outlineStyle)).toBe('solid')
  await page.keyboard.press('Enter')
  await expect(page.getByText('78,77 %', { exact: true })).toBeVisible()
  await expect(page.getByText('неизвестно', { exact: true }).first()).toBeVisible()
  await expect(page.getByText('100 мин', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: 'Завершить сеанс' }).click()
  await expect(page.getByText('78,77 %', { exact: true })).toHaveCount(0)
  await expect(page.getByText('Нет доступной смены.', { exact: false })).toBeVisible()
})



const accessErrors = [
  [401, 'Сеанс завершён. Введите действующий токен.'],
  [403, 'Для этого токена не выдан доступ к истории смен.'],
  [404, 'Смена отсутствует или недоступна.'],
  [422, 'Проверьте фильтры, диапазон дат или ссылку на смену.'],
  [503, 'История временно недоступна. Повторите запрос.'],
] as const

for (const [status, message] of accessErrors) {
  test('история обрабатывает HTTP ' + status, async ({ page }) => {
    await page.route('**/api/v1/history/**', (route) => route.fulfill({ status, json: {} }))
    await page.goto('/#history/' + s10)
    await page.getByRole('button', { name: 'История смен', exact: true }).click()
    await page.getByLabel('Токен доступа').fill('fixture-error-token')
    await page.getByRole('button', { name: 'Войти' }).click()
    await expect(page.getByRole('alert')).toHaveText(message)
    if (status === 401) await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toHaveCount(0)
    else await expect(page.getByRole('button', { name: 'Повторить' })).toBeVisible()
  })
}

test('смена токена отменяет чтение и не показывает ответ предыдущего сеанса', async ({ page }) => {
  let finish!: () => void
  const delayed = new Promise<void>((resolve) => { finish = resolve })
  const requested: string[] = []
  await page.route('**/api/v1/history/**', async (route) => {
    const owner = route.request().headers().authorization
    requested.push(owner)
    if (owner === 'Bearer fixture-old-token') {
      await delayed
      await route.fulfill({ json: { items: [summary(s10, 'S10')], pagination: { limit: 5, offset: 0, total: 1 } } }).catch(() => {})
    } else await route.fulfill({ json: { items: [], pagination: { limit: 5, offset: 0, total: 0 } } })
  })
  await page.goto('/#history')
  const signIn = async (credential: string) => {
    await page.getByRole('button', { name: 'История смен', exact: true }).click()
    await page.getByLabel('Токен доступа').fill(credential)
    await page.getByRole('button', { name: 'Войти' }).click()
  }
  try {
    await signIn('fixture-old-token')
    await expect.poll(() => requested).toContain('Bearer fixture-old-token')
    await page.getByRole('button', { name: 'Завершить сеанс' }).click()
    await signIn('fixture-new-token')
    await expect(page.getByText('Смены по выбранным фильтрам не найдены.')).toBeVisible()
    finish()
    await expect(page.getByRole('link', { name: 'Открыть S10' })).toHaveCount(0)
  } finally { finish() }
})
