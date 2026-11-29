import { join } from 'node:path'
import { expect, test } from '@playwright/test'

const screenshots = process.env.SHIFTLENS_SCREENSHOTS_DIR

test('локальный API, данные PostgreSQL и снимки интерфейса', async ({ page }) => {
  test.skip(!screenshots, 'Укажите SHIFTLENS_SCREENSHOTS_DIR и запустите локальный API с разрешённой сменой S01.')
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Разбор смены S01' })).toBeVisible()
  await expect(page.getByText('76,00 %')).toBeVisible()
  await expect(page.getByText('432 шт.')).toBeVisible()
  await page.screenshot({ path: join(screenshots!, 'ShiftLens-S01-dashboard.png'), fullPage: true })
  await page.getByRole('button', { name: 'Открыть остановку 09:40–10:10' }).click()
  await expect(page.getByRole('heading', { name: 'Сообщение контроллера' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Заметка мастера' })).toBeVisible()
  await page.screenshot({ path: join(screenshots!, 'ShiftLens-S01-stop.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await page.screenshot({ path: join(screenshots!, 'ShiftLens-S01-mobile.png'), fullPage: true })
})
