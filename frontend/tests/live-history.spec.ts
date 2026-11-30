import { expect, test } from '@playwright/test'
import { join } from 'node:path'

const token = process.env.SHIFTLENS_HISTORY_READER_TOKEN
const screenshots = process.env.SHIFTLENS_HISTORY_SCREENSHOTS_DIR

test('история из PostgreSQL для ограниченного чтения на desktop и mobile', async ({ page }) => {
  test.skip(!token || !screenshots, 'Требуются отдельный локальный API, временный читатель и каталог снимков.')
  if (!token || !screenshots) return
  await page.goto('/#history')
  await page.getByRole('button', { name: 'История смен', exact: true }).click()
  await page.getByLabel('Токен доступа').fill(token)
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByText('Показано 1–5 из 10')).toBeVisible()
  await page.screenshot({ path: join(screenshots, 'ShiftLens-history-desktop.png'), fullPage: true })
  await page.getByLabel('Станок', { exact: true }).fill('TPA-02')
  await page.getByLabel('Изделие', { exact: true }).fill('Крышка')
  await page.getByRole('button', { name: 'Применить' }).click()
  await expect(page.getByText('Показано 1–5 из 5')).toBeVisible()
  await page.getByRole('link', { name: 'Открыть S06' }).press('Enter')
  await expect(page.getByRole('heading', { name: 'Смена S06 · подробности' })).toBeVisible()
  await expect(page.getByText('33 с × 4')).toBeVisible()
  await expect(page.getByText('4,00 %', { exact: true })).toBeVisible()
  await page.screenshot({ path: join(screenshots, 'ShiftLens-S06-desktop.png'), fullPage: true })
  await page.getByRole('link', { name: 'К истории смен' }).click()
  await page.getByRole('link', { name: 'Открыть S10' }).click()
  await expect(page.getByRole('heading', { name: 'Смена S10 · подробности' })).toBeVisible()
  await expect(page.getByText('77,78 %', { exact: true })).toBeVisible()
  await expect(page.getByText('78,77 %', { exact: true })).toBeVisible()
  await expect(page.getByText('38 мин', { exact: true })).toBeVisible()
  await expect(page.locator('.history-kpis').getByText('100 мин', { exact: true })).toBeVisible()
  await expect(page.getByText('неизвестно', { exact: true })).toHaveCount(3)
  await page.getByText('Показать интервалы таблицей').click()
  await expect(page.getByRole('row', { name: /Нет сигнала.*12:08.*13:48/ })).toBeVisible()
  await page.screenshot({ path: join(screenshots, 'ShiftLens-S10-desktop.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await page.screenshot({ path: join(screenshots, 'ShiftLens-S10-mobile.png'), fullPage: true })
})
