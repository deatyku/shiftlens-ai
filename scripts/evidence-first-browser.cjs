// Drives the accepted local UI. Only the app server calls Groq.
const fs = require('node:fs')
const path = require('node:path')

function browserRequestGuard(origin, allowedMethod, allowedUrl) {
  let permitted = false
  return (method, url) => {
    if (new URL(url).origin !== origin) return false
    if (method === 'GET' || method === 'HEAD') return true
    if (permitted || method !== allowedMethod || url !== allowedUrl) return false
    permitted = true
    return true
  }
}

async function drive(options) {
  const { frontend, url, clock, eventId, master, output, mode } = options
  const origin = 'http://127.0.0.1:15175'
  if (new URL(url).origin !== origin || !/^[0-9a-f-]{36}$/.test(eventId) ||
      !['analysis', 'decision'].includes(mode)) throw new Error('Unexpected local browser configuration')
  const { chromium, expect } = require(path.join(frontend, 'node_modules', '@playwright', 'test'))
  const isAnalysis = mode === 'analysis'
  const method = isAnalysis ? 'POST' : 'PUT'
  const detailUrl = `${origin}/api/v1/stop-events/${eventId}`
  const actionUrl = detailUrl + (isAnalysis ? '/analyses?demo=true' : '/decision')
  const guard = browserRequestGuard(origin, method, actionUrl)
  const diagnostic = { mode, stage: 'browser-start', permitted_requests: 0, blocked_local_writes: 0, page_errors: 0 }
  fs.mkdirSync(output, { recursive: true })
  const browser = await chromium.launch({ channel: 'msedge', headless: isAnalysis })
  let page
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1080 }, serviceWorkers: 'block' })
    page = await context.newPage()
    page.setDefaultTimeout(12000)
    page.on('pageerror', () => { diagnostic.page_errors++ })
    await page.route('**/*', async (route) => {
      const request = route.request()
      const verb = request.method()
      const target = request.url()
      const mutation = verb !== 'GET' && verb !== 'HEAD'
      const local = new URL(target).origin === origin
      if (mutation && local && await request.headerValue('authorization') !== 'Bearer ' + master) {
        diagnostic.blocked_local_writes++
        return route.abort()
      }
      if (!guard(verb, target)) {
        if (mutation && local) diagnostic.blocked_local_writes++
        return route.abort()
      }
      if (mutation) diagnostic.permitted_requests++
      return route.continue()
    })
    diagnostic.stage = 'master-login'
    const homepage = await page.goto(url, { waitUntil: 'domcontentloaded' })
    if (!homepage?.ok()) throw new Error('Candidate is unavailable')
    await page.getByRole('button', { name: 'Мастер', exact: true }).click()
    await page.getByLabel('Токен доступа').fill(master)
    await page.getByRole('button', { name: 'Войти', exact: true }).click()

    diagnostic.stage = 'open-stop'
    const detailPair = await Promise.all([
      page.waitForResponse((res) => res.url() === detailUrl && res.request().method() === 'GET'),
      page.getByRole('button', { name: 'Открыть остановку ' + clock, exact: true }).click(),
    ])
    const detail = await detailPair[0].json()
    if (detailPair[0].status() !== 200 || detail.event_id !== eventId ||
        !Number.isInteger(detail.decision_version) || !Array.isArray(detail.evidence)) {
      throw new Error('The authorized stop detail was not returned')
    }
    const panel = page.getByRole('region', { name: 'Остановка ' + clock, exact: true })
    await expect(panel.getByRole('heading', { name: 'Решение мастера', exact: true })).toBeVisible()
    fs.writeFileSync(path.join(output, 'evidence.json'), JSON.stringify(detail.evidence, null, 2), { flag: 'wx' })

    diagnostic.stage = isAnalysis ? 'single-analysis-click' : 'manual-master-decision'
    const receive = page.waitForResponse((res) => res.url() === actionUrl && res.request().method() === method,
      { timeout: isAnalysis ? 25000 : 300000 })
    let response
    if (isAnalysis) {
      [response] = await Promise.all([receive, panel.getByRole('button', { name: 'Запросить анализ', exact: true }).click()])
    } else {
      console.error('The local Edge window is signed in as MASTER. Save BREAKDOWN manually in S01-D0. No analysis can be sent from this window.')
      response = await receive
    }
    diagnostic.local_http_status = response.status()
    const body = await response.text()
    fs.writeFileSync(path.join(output, 'response.json'), body, { flag: 'wx' })
    if (response.status() !== (isAnalysis ? 201 : 200)) throw new Error('Unexpected local HTTP status')
    const result = JSON.parse(body)
    if (isAnalysis) {
      if (typeof result.analysis_id !== 'string' || result.event_id !== eventId || result.reused ||
          result.result_origin !== 'MODEL' || result.actual_provider !== 'groq' ||
          result.model !== 'openai/gpt-oss-20b' || result.error_code !== null ||
          !['SUGGESTED', 'NEEDS_REVIEW'].includes(result.status)) {
        throw new Error('No new validated Groq result was returned')
      }
      if (result.explanation !== null || !Array.isArray(result.cited_evidence) ||
          !result.cited_evidence.length || result.cited_evidence.length !== result.evidence_ids.length) {
        throw new Error('Missing original citations or unexpected explanation')
      }
      const list = panel.getByRole('list', { name: 'Исходные свидетельства анализа' })
      await expect(list.getByRole('listitem')).toHaveCount(result.cited_evidence.length)
      for (const [index, citation] of result.cited_evidence.entries()) {
        const source = detail.evidence.find(row => row.evidence_id === citation.evidence_id)
        if (!source || result.evidence_ids[index] !== citation.evidence_id ||
            citation.text !== source.text || citation.kind !== source.kind) throw new Error('Citation differs from source')
        const quote = list.getByRole('listitem').nth(index).locator('blockquote')
        await expect(quote).toBeVisible()
        if (await quote.textContent() !== source.text) throw new Error('Rendered citation differs from source')
      }
    } else {
      await expect(panel.getByText('Решение сохранено.', { exact: true })).toBeVisible()
    }
    if (diagnostic.permitted_requests !== 1 || diagnostic.blocked_local_writes || diagnostic.page_errors) {
      throw new Error('Unexpected browser errors or writes')
    }
    await page.screenshot({ path: path.join(output, 'browser.png'), fullPage: true, mask: [page.getByLabel('Токен доступа')] })
    diagnostic.stage = 'complete'
    return { analysis_id: result.analysis_id ?? null, http_status: response.status() }
  } catch {
    try {
      if (page) await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true,
        mask: [page.getByLabel('Токен доступа')], timeout: 3500 })
    } catch {}
    throw new Error(`Browser acceptance stopped at ${diagnostic.stage}; see the local artifacts.`)
  } finally {
    fs.writeFileSync(path.join(output, 'browser-diagnostic.json'), JSON.stringify(diagnostic, null, 2), { flag: 'wx' })
    await browser.close()
  }
}

if (require.main === module) {
  Promise.resolve().then(() => drive(JSON.parse(fs.readFileSync(0, 'utf8'))))
    .then((result) => console.log(JSON.stringify(result)))
    .catch((error) => { console.error(error.message); process.exitCode = 2 })
}

module.exports = { browserRequestGuard }
