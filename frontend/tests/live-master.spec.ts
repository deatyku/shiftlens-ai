import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import type { ShiftDetail, ShiftSummary, Stop, StopDetail } from '../src/api'

const token = process.env.SHIFTLENS_MASTER_TOKEN
const expiredToken = process.env.SHIFTLENS_EXPIRED_MASTER_TOKEN
const screenshots = process.env.SHIFTLENS_PHASE4_SCREENSHOTS_DIR
const conflictApi = process.env.SHIFTLENS_CONFLICT_API_TARGET
const conflictToken = process.env.SHIFTLENS_CONFLICT_MASTER_TOKEN
const conflictScreenshots = process.env.SHIFTLENS_CONFLICT_SCREENSHOTS_DIR

async function signIn(page: Page, credential: string) {
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await page.getByLabel('Токен доступа').fill(credential)
  await page.getByRole('button', { name: 'Войти' }).click()
}

test('мастер сохраняет версии в PostgreSQL, а время STOP и OEE сохраняются', async ({ page }) => {
  test.skip(!token || !process.env.SHIFTLENS_API_TARGET, 'Укажите токен и URL отдельной тестовой базы API.')
  if (!token) return
  const headers = { Authorization: `Bearer ${token}` }
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  await expect(page.getByText('91,20 %')).toBeVisible()
  const { items: shifts } = await (await page.request.get('/api/v1/shifts')).json() as { items: ShiftSummary[] }
  const shiftPath = `/api/v1/shifts/${shifts[0].shift_id}`
  const summary = await (await page.request.get(shiftPath)).json() as ShiftDetail
  expect(summary.metrics.oee_percent).toBe('76.00')
  expect(summary.time.stop_seconds).toBe(3000)
  expect(summary.production).toMatchObject({ target_good: 1500, good: 1368, shortfall: 132 })
  const { items: stops } = await (await page.request.get(`${shiftPath}/stop-events`)).json() as { items: Stop[] }
  const first = stops.find((stop) => stop.duration_seconds === 1800)!
  const path = `/api/v1/stop-events/${first.event_id}`
  const initial = await (await page.request.get(path, { headers })).json() as StopDetail
  expect(initial.evidence).toHaveLength(2)
  const anonymousPut = await page.request.put(path + '/decision', {
    data: { category: 'BREAKDOWN', expected_version: initial.decision_version },
  })
  expect(anonymousPut.status()).toBe(401)

  await signIn(page, token)
  const distribution = page.getByRole('region', { name: 'Простой по причинам' })
  await expect(distribution).toBeVisible()
  await page.locator('.timeline-chart [fill="#c2410c" i]').first().click()
  await expect(page.getByRole('heading', { name: 'Остановка 09:40–10:10' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Сообщение контроллера' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Заметка мастера' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Запросить анализ' })).toBeDisabled()
  await expect(page.getByText('ИИ-анализ недоступен. Причину можно указать вручную.')).toBeVisible()
  await page.getByLabel('Категория').selectOption('OTHER')
  await page.getByLabel('Комментарий').fill('Временная классификация до проверки причины')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect(page.getByText('Решение сохранено.')).toBeVisible()
  const versionOne = (initial.decision_version ?? 0) + 1
  await expect(page.getByText(`Версия ${versionOne}`, { exact: true })).toBeVisible()
  await expect(distribution.locator('dl > div').filter({ hasText: 'Иное' })).toContainText('30 мин')

  const concurrent = await page.request.put(path + '/decision', {
    headers, data: { category: 'OTHER', expected_version: versionOne, comment: 'Уточнение в другом сеансе' },
  })
  expect(concurrent.status()).toBe(200)
  await page.getByLabel('Категория').selectOption('BREAKDOWN')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect(page.getByText('Другой мастер уже изменил решение.', { exact: false })).toBeVisible()
  await expect(page.getByText(`Версия ${versionOne + 1}`, { exact: true })).toBeVisible()
  await expect(page.getByLabel('Категория')).toHaveValue('OTHER')
  await page.getByLabel('Категория').selectOption('BREAKDOWN')
  await page.getByLabel('Комментарий').fill('Подтверждена утечка в контуре давления')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect(page.getByText(`Версия ${versionOne + 2}`, { exact: true })).toBeVisible()
  await expect(distribution.locator('dl > div').filter({ hasText: 'Поломка' })).toContainText('30 мин')
  await expect(distribution.locator('dl > div').filter({ hasText: 'Иное' })).toContainText('0 мин')
  await expect(distribution.getByText('Всего 50 мин')).toBeVisible()
  await expect(page.getByText('76,00 %')).toBeVisible()

  await page.reload()
  await signIn(page, token)
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByLabel('Категория')).toHaveValue('BREAKDOWN')
  await expect(page.getByText(`Версия ${versionOne + 2}`, { exact: true })).toBeVisible()
  const final = await (await page.request.get(path, { headers })).json() as StopDetail
  expect(final.evidence).toEqual(initial.evidence)
  expect(final.current_decision?.category).toBe('BREAKDOWN')

  if (screenshots) {
    await page.screenshot({ path: join(screenshots, 'ShiftLens-Phase4-master.png'), fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
    await page.screenshot({ path: join(screenshots, 'ShiftLens-Phase4-master-mobile.png'), fullPage: true })
  }
})

test('истёкший доступ завершает сеанс без доступа к редактированию', async ({ page }) => {
  test.skip(!expiredToken || !process.env.SHIFTLENS_API_TARGET, 'Укажите истёкший тестовый токен и API.')
  if (!expiredToken) return
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  await signIn(page, expiredToken)
  await expect(page.getByRole('alert')).toContainText('Срок действия доступа истёк')
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByRole('heading', { name: 'Сообщение контроллера' })).toBeVisible()
  await expect(page.getByLabel('Категория')).toHaveCount(0)
})

test('P0-CONFLICT-01 сохраняет ручную переналадку при противоречии двух записей', async ({ page }) => {
  test.skip(!conflictApi || !conflictToken, 'Нужен изолированный синтетический контур PostgreSQL.')
  if (!conflictApi || !conflictToken) return
  const headers = { Authorization: `Bearer ${conflictToken}` }
  const explanation = 'Свидетельства расходятся. Уточните наличие смеси и причину перенастройки дозатора.'
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const response = await route.fetch({ url: `${conflictApi}${path}`, maxRedirects: 0 })
    await route.fulfill({ response })
  })
  const { items: shifts } = await (await page.request.get(`${conflictApi}/api/v1/shifts`)).json() as { items: ShiftSummary[] }
  expect(shifts).toHaveLength(1)
  const shiftPath = `${conflictApi}/api/v1/shifts/${shifts[0].shift_id}`
  const { items: stops } = await (await page.request.get(`${shiftPath}/stop-events`)).json() as { items: Stop[] }
  expect(stops).toHaveLength(1)
  expect(stops[0]).toMatchObject({
    start_at: '2026-01-01T10:00:00+05:00', end_at: '2026-01-01T10:12:00+05:00', duration_seconds: 720,
  })
  const stopPath = `${conflictApi}/api/v1/stop-events/${stops[0].event_id}`
  expect((await page.request.post(`${stopPath}/analyses`)).status()).toBe(401)
  const publicSummary = await (await page.request.get(shiftPath)).json() as ShiftDetail
  expect(publicSummary.downtime_by_reason).toBeUndefined()
  const before = await (await page.request.get(shiftPath, { headers })).json() as ShiftDetail
  expect(before.metrics.oee_percent).toBe('50.00')
  expect(before.downtime_by_reason).toMatchObject({ unresolved_seconds: 720, changeover_seconds: 0, total_seconds: 720 })

  await page.goto('http://127.0.0.1:4175/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  await signIn(page, conflictToken)
  const openStop = page.getByRole('button', { name: 'Открыть остановку 10:00–10:12' })
  await openStop.click()
  await expect(page.getByText('Подача смеси остановилась из-за пустого накопителя, настройки не менялись', { exact: true })).toBeVisible()
  await expect(page.getByText('Смесь оставалась в накопителе. Цикл поставили на паузу только для перенастройки дозатора по новому заданию', { exact: true })).toBeVisible()
  const distribution = page.getByRole('region', { name: 'Простой по причинам' })
  const reason = (label: string) => distribution.locator('dl > div').filter({ hasText: label })
  await expect(reason('Без причины')).toContainText('12 мин')
  await expect(reason('Переналадка')).toContainText('0 мин')
  await page.getByRole('button', { name: 'Запросить анализ' }).click()
  await expect(page.getByText('Нужна проверка мастера')).toBeVisible()
  await expect(page.getByText(explanation, { exact: true })).toBeVisible()
  await expect(page.getByLabel('Категория')).toHaveValue('')
  await expect(page.getByRole('button', { name: 'Сохранить решение' })).toBeDisabled()
  await expect(reason('Без причины')).toContainText('12 мин')
  const analyzed = await (await page.request.get(stopPath, { headers })).json() as StopDetail
  expect(analyzed.current_decision).toBeNull()
  expect(analyzed.decision_version).toBe(0)
  expect(analyzed.evidence).toMatchObject([
    { evidence_id: 'P0-CONFLICT-01-M', message_at: '2026-01-01T10:00:05+05:00' },
    { evidence_id: 'P0-CONFLICT-01-N', start_at: '2026-01-01T10:01:00+05:00', end_at: '2026-01-01T10:10:00+05:00' },
  ])
  expect(analyzed.latest_analysis).toMatchObject({
    status: 'NEEDS_REVIEW', suggested_category: null, requires_review: true, explanation,
  })
  expect(analyzed.latest_analysis?.evidence_ids.slice().sort()).toEqual(['P0-CONFLICT-01-M', 'P0-CONFLICT-01-N'])
  if (conflictScreenshots) await page.screenshot({ path: join(conflictScreenshots, 'P0-CONFLICT-01-needs-review.png'), fullPage: true })

  await page.getByLabel('Категория').selectOption('CHANGEOVER')
  await page.getByRole('button', { name: 'Сохранить решение' }).click()
  await expect(page.getByText('Решение сохранено.')).toBeVisible()
  await expect(reason('Переналадка')).toContainText('12 мин')
  await expect(reason('Без причины')).toContainText('0 мин')
  await expect(distribution.getByText('Всего 12 мин')).toBeVisible()
  await expect(page.getByText('50,00 %').first()).toBeVisible()
  await page.reload()
  await signIn(page, conflictToken)
  await openStop.click()
  await expect(page.getByLabel('Категория')).toHaveValue('CHANGEOVER')
  await expect(page.getByText('Версия 1', { exact: true })).toBeVisible()
  await expect(page.getByText(explanation, { exact: true })).toBeVisible()
  const reopened = await (await page.request.get(stopPath, { headers })).json() as StopDetail
  expect(reopened.current_decision?.category).toBe('CHANGEOVER')
  expect(reopened.latest_analysis).toEqual(analyzed.latest_analysis)
  const after = await (await page.request.get(shiftPath, { headers })).json() as ShiftDetail
  expect(after.metrics.oee_percent).toBe(before.metrics.oee_percent)
  expect(after.time.stop_seconds).toBe(before.time.stop_seconds)
  expect(after.downtime_by_reason).toMatchObject({ unresolved_seconds: 0, changeover_seconds: 720, total_seconds: 720 })
  if (conflictScreenshots) await page.screenshot({ path: join(conflictScreenshots, 'P0-CONFLICT-01-saved.png'), fullPage: true })
})
