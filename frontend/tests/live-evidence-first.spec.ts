import { expect, test } from '@playwright/test'
import type { ShiftSummary, StopDetail } from '../src/api'

const master = process.env.SHIFTLENS_MASTER_TOKEN
const base = process.env.SHIFTLENS_API_TARGET

test('candidate reads the three original accepted receipts without sending writes', async ({ page }) => {
  test.skip(!master || !base || process.env.SHIFTLENS_ACCEPTED_RECEIPTS !== '1',
    'Only the isolated copy of the three accepted receipts.')
  const headers = { Authorization: 'Bearer ' + master }
  const { items } = await (await page.request.get(base + '/api/v1/shifts', { headers })).json() as { items: ShiftSummary[] }
  const demo = items.find(shift => shift.source_shift_id === 'DEMO-INSUFFICIENT')
  expect(demo).toBeDefined()
  const cases = [
    { id: 'f6bd82d9-145c-4f4d-b89c-e1bd0881f231', time: '09:40–10:10', status: 'SUGGESTED', category: 'BREAKDOWN' },
    { id: '03a092d1-547c-4acf-aff5-18cf03ec9a9a', time: '14:00–14:20', status: 'SUGGESTED', category: 'MATERIAL_WAIT' },
    { id: '55ba2f1f-791e-43fa-9692-98406644914a', time: '16:01–16:02', status: 'NEEDS_REVIEW', category: null },
  ]
  let writes = 0
  page.on('request', request => {
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())) writes++
  })
  async function signIn(path: string) {
    await page.goto(path)
    await page.getByRole('button', { name: 'Мастер', exact: true }).click()
    await page.getByLabel('Токен доступа').fill(master!)
    await page.getByRole('button', { name: 'Войти' }).click()
    await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  }
  await signIn('/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  for (const record of cases) {
    if (record.status === 'NEEDS_REVIEW') await signIn('/?shift_id=' + demo!.shift_id)
    const responsePromise = page.waitForResponse(response =>
      /\/api\/v1\/stop-events\/[^/]+$/.test(response.url()) && response.request().method() === 'GET')
    await page.getByRole('button', { name: 'Открыть остановку ' + record.time }).click()
    const detail = await (await responsePromise).json() as StopDetail
    const result = detail.latest_demo_analysis
    expect(result).toMatchObject({
      analysis_id: record.id, status: record.status, suggested_category: record.category, result_origin: 'MODEL',
    })
    expect(result?.cited_evidence?.length).toBeGreaterThan(0)
    const citationList = page.getByRole('list', { name: 'Исходные свидетельства анализа' }).locator('blockquote')
    await expect(citationList).toHaveCount(result!.cited_evidence!.length)
    expect(await citationList.allTextContents()).toEqual(result!.cited_evidence!.map(item => item.text))
    for (const quote of result!.cited_evidence!) {
      expect(detail.evidence.find(item => item.evidence_id === quote.evidence_id)?.text).toBe(quote.text)
    }
    if (record.status === 'NEEDS_REVIEW') {
      await expect(page.getByRole('heading', { name: 'Что уточнить мастеру' })).toBeVisible()
      if (!detail.current_decision) await expect(page.getByLabel('Категория')).toHaveValue('')
    } else await expect(page.getByText(/опирается на источники ниже/)).toBeVisible()
    await expect(page.getByText('Повторное использование сохранённого ответа Groq.')).toBeVisible()
    await page.getByRole('button', { name: 'Закрыть', exact: true }).click()
  }
  expect(writes).toBe(0)
})
