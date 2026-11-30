import { expect, test } from '@playwright/test'

test('mobile access modes use the server, opt in to reload and clear on exit', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  let expired = false
  let networkFailure = false
  let revoked = false
  let verifications = 0
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    const bearer = route.request().headers().authorization
    if (path.endsWith('/access')) {
      verifications++
      if (networkFailure) return route.abort()
      if (expired || bearer === 'Bearer invalid') return route.fulfill({ status: 401, json: {} })
      return route.fulfill({ json: { master: bearer === 'Bearer master', history: bearer === 'Bearer reader' } })
    }
    if (path.endsWith('/history/shifts')) {
      expect(bearer).toBe('Bearer reader')
      if (revoked) return route.fulfill({ status: 401, json: {} })
      return route.fulfill({ json: { items: [], pagination: { limit: 5, offset: 0, total: 0 } } })
    }
    expect(path.endsWith('/shifts')).toBeTruthy()
    return route.fulfill({ json: { items: [] } })
  })
  await page.goto('/')
  await expect(page.getByText('Нет доступной смены.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Мастер', exact: true }).click()
  await expect(page.getByText('Код выдаёт организатор демонстрации.')).toBeVisible()
  const code = page.getByLabel('Токен доступа')
  const enter = page.getByRole('button', { name: 'Войти', exact: true })
  const remember = page.getByRole('checkbox', { name: 'Сохранить доступ при обновлении этой вкладки' })
  await expect(remember).not.toBeChecked()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await code.fill('invalid')
  await enter.click()
  await expect(page.getByRole('alert')).toContainText('истёк')
  await code.fill('reader')
  await enter.click()
  await expect(page.getByRole('alert')).toContainText('для режима «Мастер»')
  networkFailure = true
  await code.fill('master')
  await enter.click()
  await expect(page.getByRole('alert')).toContainText('Не удалось проверить доступ')
  networkFailure = false
  await enter.click()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.length)).toBe(0)
  await page.reload()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toHaveCount(0)
  await page.getByRole('button', { name: 'История смен', exact: true }).click()
  await code.fill('reader')
  await remember.check()
  await enter.click()
  await expect(page.getByRole('heading', { name: 'История смен' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  const beforeReload = verifications
  await page.reload()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  expect(verifications).toBe(beforeReload + 1)
  expired = true
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('истёк')
  await expect.poll(() => page.evaluate(() => sessionStorage.length)).toBe(0)
  expired = false
  await code.fill('reader')
  await remember.check()
  await enter.click()
  await expect(page.getByRole('button', { name: 'Завершить сеанс' })).toBeVisible()
  await expect(page.getByText('Смены по выбранным фильтрам не найдены.')).toBeVisible()
  revoked = true
  await page.getByLabel('Станок', { exact: true }).fill('qa-revoked')
  await page.getByRole('button', { name: 'Применить' }).click()
  await expect(page.getByRole('alert')).toContainText('Сеанс завершён')
  await expect(code).toHaveValue('')
  await expect.poll(() => page.evaluate(() => sessionStorage.length)).toBe(0)
  revoked = false
  await code.fill('reader')
  await remember.check()
  await enter.click()
  await page.getByRole('button', { name: 'Завершить сеанс' }).click()
  await expect(page.getByText('Нет доступной смены.', { exact: false })).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.length)).toBe(0)
})
