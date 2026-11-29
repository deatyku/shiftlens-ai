import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, request, type Analysis, type Category, type Downtime, type Interval, type ShiftDetail, type ShiftSummary, type Stop, type StopDetail } from './api'
import { dateLabel, evidenceTime, minutes, parts, percent, shiftTime, timelineOrder } from './format'
import { Timeline } from './Timeline'
import { History } from './History'

type Dashboard = { shift: ShiftDetail; intervals: Interval[]; stops: Stop[] }
const demoAnalysis = import.meta.env.VITE_AI_DEMO_ENABLED === 'true'
const analysisEnabled = demoAnalysis || import.meta.env.VITE_AI_ANALYSIS_ENABLED === 'true'
const demoAnalysisLabel = 'Демонстрационный AI-анализ. Полная квалификация модели не завершена. Решение принимает мастер'
const analysisDisabledMessage = 'ИИ-анализ недоступен. Причину можно указать вручную.'
const analysisForbiddenMessage = 'Для запроса ИИ-анализа нужны права мастера.'
const cloudTransferDeniedMessage = 'Для этой остановки нет разрешения на передачу данных провайдеру.'
const categories: Record<Category, string> = {
  BREAKDOWN: 'Поломка', CHANGEOVER: 'Переналадка', MATERIAL_WAIT: 'Ожидание сырья', OTHER: 'Иное',
}

function Header({ token, onToken, history }: { token: string; onToken: (value: string) => void; history: boolean }) {
  const [input, setInput] = useState('')
  function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!input.trim()) return
    onToken(input.trim())
    setInput('')
  }
  return <header className="bar">
    <div className="bar-inner">
      <a className="brand" href="#overview" aria-label="ShiftLens AI — сменный журнал">
        <span className="brand-icon" aria-hidden><i /><i /><i /></span><span>ShiftLens<span className="brand-ai"> AI</span></span>
      </a>
      <nav aria-label="Разделы">
        <a href="#overview" aria-current={history ? undefined : 'page'}>Разбор смены</a>
        <a href="#stops">Остановки</a>
        <a href="#history" aria-current={history ? 'page' : undefined}>История смен</a>
      </nav>
      <div className="session-access">
        {token
          ? <button className="access-btn" onClick={() => onToken('')}>Завершить сеанс</button>
          : <details className="access"><summary className="access-btn">Доступ по токену</summary><form onSubmit={signIn}>
            <label htmlFor="token">Токен доступа</label>
            <input id="token" type="password" value={input} onChange={(event) => setInput(event.target.value)}
              required autoComplete="off" spellCheck={false} />
            <button className="button">Войти</button>
          </form></details>}
      </div>
    </div>
  </header>
}

function Metrics({ shift }: { shift: ShiftDetail }) {
  const production = shift.production
  return <>
    <section className="shift-hero" aria-label="Общая эффективность смены">
      <div><h2>OEE за смену</h2><strong>{percent(shift.metrics.oee_percent)}</strong></div>
      <div>
        <p>{production.shortfall === null ? 'Итоговый недовыпуск неизвестен.'
          : production.shortfall > 0 ? `${parts(production.shortfall)} шт. до плана в ${parts(production.target_good)} шт.` : 'Сменный план выполнен.'}</p>
        <a href="#stops">Перейти к остановкам</a>
      </div>
      <dl>{([
        ['Доступность', shift.metrics.availability_percent, minutes(shift.time.run_seconds) + ' / ' + minutes(shift.time.planned_seconds)],
        ['Производительность', shift.metrics.performance_percent, parts(shift.standard.ideal_cycle_s) + ' с / цикл · ' + shift.standard.active_cavities + ' гн.'],
        ['Качество', shift.metrics.quality_percent, parts(production.good) + ' из ' + parts(production.produced) + ' шт.'],
      ] as const).map(([label, value, basis]) => <div key={label}><dt>{label}<small>{basis}</small></dt><dd>{percent(value)}</dd></div>)}</dl>
    </section>
    <div className="kpi-strip" aria-label="Показатели смены">
      <section className="kpi"><h2>План годных</h2><strong>{parts(production.target_good)} <small>шт.</small></strong></section>
      <section className="kpi"><h2>Годный выпуск</h2><strong>{parts(production.good)} <small>шт.</small></strong>
        <p>{production.plan_completion_percent == null ? 'Выполнение плана неизвестно' : percent(production.plan_completion_percent) + ' плана'}</p></section>
      <section className="kpi"><h2>Недовыпуск до плана</h2><strong className="warning">
        {production.shortfall === null ? 'Неизвестно' : <>{parts(production.shortfall)} <small>шт.</small></>}
      </strong></section>
      <section className="kpi"><h2>Простой</h2><strong>{minutes(shift.time.stop_seconds)}</strong></section>
      <section className="kpi"><h2>Брак</h2><strong>{parts(production.rejected)} <small>шт.</small></strong></section>
    </div>
  </>
}

function Losses({ shift }: { shift: ShiftDetail }) {
  const rows = [
    { label: 'Простой', value: shift.losses.availability_parts, color: '#d46950' },
    { label: 'Скорость', value: shift.losses.performance_parts, color: '#bd8953' },
    { label: 'Брак', value: shift.losses.quality_parts, color: '#8b736e' },
  ]
  const total = rows.reduce((sum, row) => sum + Math.abs(Number(row.value)), 0)
  return <section className="panel losses" aria-labelledby="losses">
    <div className="panel-heading"><h2 id="losses">Потери выпуска</h2><span>{parts(shift.losses.total_gap_from_theoretical_parts)} шт.</span></div>
    <p className="panel-subtitle">От теоретической мощности в {parts(shift.losses.theoretical_parts)} шт.</p>
    <div className="loss-bar" aria-hidden>{rows.map(({ label, value, color }) =>
      <i key={label} style={{ flexGrow: total ? Math.abs(Number(value)) : 0, background: color }} />)}</div>
    <dl className="loss-list">{rows.map(({ label, value, color }) =>
      <div key={label}><dt><i style={{ background: color }} />{label}</dt><dd>{parts(value)} шт.</dd></div>)}</dl>
    <div className="loss-footer"><span>Годный выпуск <b>{parts(shift.production.good)} шт.</b></span></div>
  </section>
}

function ReasonDistribution({ downtime }: { downtime: Downtime }) {
  const rows = [
    ['Поломка', downtime.breakdown_seconds], ['Переналадка', downtime.changeover_seconds],
    ['Ожидание сырья', downtime.material_wait_seconds], ['Иное', downtime.other_seconds],
    ['Без причины', downtime.unresolved_seconds],
  ] as const
  return <section className="panel distribution" aria-labelledby="reason-distribution">
    <div className="panel-heading"><h2 id="reason-distribution">Простой по причинам</h2><span>Всего {minutes(downtime.total_seconds)}</span></div>
    <dl>{rows.map(([label, seconds]) => <div key={label}><dt>{label}</dt><dd>{minutes(seconds)}</dd></div>)}</dl>
  </section>
}

function AnalysisSummary({ analysis }: { analysis?: Analysis | null }) {
  if (!analysis) return <p>Анализ ещё не запрашивали.</p>
  if (analysis.status === 'PROVIDER_UNAVAILABLE') return <p role="status">
    {analysis.error_code === 'PROVIDER_DISABLED' ? analysisDisabledMessage
      : analysis.error_code === 'CLOUD_TRANSFER_NOT_ALLOWED' ? cloudTransferDeniedMessage
      : 'Временная ошибка ИИ-анализа. Причину можно указать вручную.'}
  </p>
  if (analysis.status === 'INVALID_RESPONSE') return <p role="status">
    Ответ не прошёл проверку. Причину можно указать вручную.
  </p>
  return <>
    <p><b>{analysis.status === 'NEEDS_REVIEW' ? 'Нужна проверка мастера' : 'Предложенная причина'}</b>
      {analysis.suggested_category ? ' · ' + categories[analysis.suggested_category] : ''}</p>
    {analysis.explanation && <p>{analysis.explanation}</p>}
    {!!analysis.cited_evidence?.length && <ul aria-label="Исходные свидетельства анализа">
      {analysis.cited_evidence.map(source => <li key={source.evidence_id} data-evidence-id={source.evidence_id}>
        <span className="evidence-meta">{source.evidence_id}</span>
        <blockquote style={{ whiteSpace: 'pre-wrap' }}>{source.text}</blockquote>
      </li>)}
    </ul>}
    {!analysis.cited_evidence && !!analysis.evidence_ids.length &&
      <p className="evidence-meta">Свидетельства: {analysis.evidence_ids.join(', ')}</p>}
    {analysis.result_origin === 'MODEL' && <p className="evidence-meta">{analysis.model} · {analysis.prompt_version}</p>}
  </>
}

function StopPanel({ id, close, token, onTokenInvalid, onSaved }: {
  id: string; close: () => void; token: string; onTokenInvalid: (message: string) => void; onSaved: () => void
}) {
  const [data, setData] = useState<StopDetail | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [category, setCategory] = useState<Category | ''>('')
  const [comment, setComment] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [analysisNotice, setAnalysisNotice] = useState('')
  const [analysisPending, setAnalysisPending] = useState(false)
  const [analysisBlock, setAnalysisBlock] = useState('')
  const [liveAnalysisId, setLiveAnalysisId] = useState<string | null>(null)
  const savedDemo = data?.latest_demo_analysis
  const latestAnalysis = data?.latest_analysis
  const showingDemo = latestAnalysis?.prompt_version?.endsWith('-demo') && latestAnalysis.result_origin === 'MODEL'
  const shownAnalysis = demoAnalysis && !showingDemo && savedDemo ? savedDemo : latestAnalysis
  const analysisUnavailable = analysisEnabled ? analysisBlock : analysisDisabledMessage
  const mutation = useRef<AbortController | null>(null)
  useEffect(() => () => mutation.current?.abort(), [])
  const retryKey = useRef<string | null>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const commentTouched = useRef(false)
  useEffect(() => { heading.current?.focus() }, [])
  useEffect(() => {
    const abort = new AbortController()
    setData(null)
    setLiveAnalysisId(null)
    setError('')
    request<StopDetail>('/stop-events/' + id, token, { signal: abort.signal }).then((value) => {
      if (abort.signal.aborted) return
      setData(value)
      setCategory(value.current_decision?.category ?? '')
      if (!commentTouched.current) setComment(value.current_decision?.comment ?? '')
    }).catch((issue: unknown) => {
      if (abort.signal.aborted) return
      setError(issue instanceof ApiError ? issue.message : 'Не удалось загрузить остановку.')
      if (issue instanceof ApiError && issue.status === 401) onTokenInvalid(issue.message)
    })
    return () => abort.abort()
  }, [id, token, onTokenInvalid, retry])

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!data || data.decision_version === undefined || !category || mutation.current) return
    const controller = new AbortController()
    mutation.current = controller
    setSaving(true)
    setNotice('')
    try {
      await request('/stop-events/' + id + '/decision', token, {
        signal: controller.signal, method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_version: data.decision_version, category, comment: comment || null }),
      })
      if (controller.signal.aborted) return
      setNotice('Решение сохранено.')
      commentTouched.current = false
      setRetry((value) => value + 1)
      onSaved()
    } catch (issue) {
      if (controller.signal.aborted) return
      if (issue instanceof ApiError && issue.status === 409) {
        setNotice('Другой мастер уже изменил решение. Проверьте актуальную категорию и повторите сохранение.')
        setRetry((value) => value + 1)
      } else {
        setNotice(issue instanceof ApiError ? issue.message : 'Не удалось сохранить решение.')
        if (issue instanceof ApiError && issue.status === 401) onTokenInvalid(issue.message)
      }
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setSaving(false)
    }
  }

  async function analyze() {
    if (!token || data?.decision_version === undefined || analysisUnavailable || mutation.current) return
    const controller = new AbortController()
    mutation.current = controller
    const key = retryKey.current ?? crypto.randomUUID()
    setAnalysisPending(true)
    setAnalysisNotice('')
    try {
      const path = '/stop-events/' + id + '/analyses' + (demoAnalysis ? '?demo=true' : '')
      const result = await request<Analysis>(path, token, {
        signal: controller.signal, method: 'POST', headers: { 'Idempotency-Key': key },
      })
      if (controller.signal.aborted) return
      retryKey.current = null
      setLiveAnalysisId(result.result_origin === 'MODEL' && !result.reused ? result.analysis_id : null)
      if (result.status === 'PROVIDER_UNAVAILABLE') {
        if (result.error_code === 'PROVIDER_DISABLED') setAnalysisBlock(analysisDisabledMessage)
        if (result.error_code === 'CLOUD_TRANSFER_NOT_ALLOWED') setAnalysisBlock(cloudTransferDeniedMessage)
      }
      setData((current) => current ? { ...current, latest_analysis: result,
        latest_demo_analysis: demoAnalysis && result.result_origin === 'MODEL' ? result : current.latest_demo_analysis,
      } : current)
    } catch (issue) {
      if (controller.signal.aborted) return
      if (issue instanceof ApiError && issue.status === 401) {
        onTokenInvalid(issue.message)
      } else if (issue instanceof ApiError && issue.status === 403) {
        setAnalysisBlock(demoAnalysis ? 'Демонстрационный допуск для этой остановки недоступен.' : analysisForbiddenMessage)
      } else if (issue instanceof ApiError && issue.status === 429) {
        setAnalysisNotice('Бесплатная квота или интервал между запросами не позволяют отправить запрос.')
      } else if (!(issue instanceof ApiError) || issue.status === 409 || issue.status >= 500) {
        retryKey.current = key
        try {
          const latest = await request<StopDetail>('/stop-events/' + id, token, { signal: controller.signal })
          if (controller.signal.aborted) return
          setData(latest)
          setLiveAnalysisId(null)
          setAnalysisNotice('Ответ анализа не получен. Карточка перечитана.')
        } catch (refreshIssue) {
          if (controller.signal.aborted) return
          if (refreshIssue instanceof ApiError && refreshIssue.status === 401) onTokenInvalid(refreshIssue.message)
          else {
            setData(null)
            setError('Не удалось перечитать карточку. Загрузите её перед повторным запросом анализа.')
          }
        }
      } else {
        setAnalysisNotice(issue instanceof ApiError ? issue.message : 'Не удалось запросить анализ.')
      }
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setAnalysisPending(false)
    }
  }

  return <section className="panel stop-detail" aria-labelledby="stop-detail">
    <div className="panel-heading"><h2 id="stop-detail" tabIndex={-1} ref={heading}>
      {data ? `Остановка ${shiftTime(data.start_at)}–${shiftTime(data.end_at)}` : 'Карточка остановки'}
    </h2><button className="button button-secondary" onClick={close}>Закрыть</button></div>
    {error ? <p role="alert">{error} <button className="text-button" onClick={() => setRetry((value) => value + 1)}>Повторить</button></p>
      : data ? <>
        <p className="stop-caption">{minutes(data.duration_seconds)} · {data.state_record_id} · UTC+05:00</p>
        <div className="evidence-grid">{data.evidence.length ? data.evidence.map((item) => <article key={item.evidence_id}>
          <h3>{item.kind === 'CONTROLLER_MESSAGE' ? 'Сообщение контроллера' : 'Заметка мастера'}</h3>
          <p className="evidence-meta">{item.evidence_id} · {item.message_at ? evidenceTime(item.message_at) : `${evidenceTime(item.start_at!)}–${evidenceTime(item.end_at!)}`}</p>
          <p>{item.text}</p>
          {item.matched_stop_count > 1 && <p className="warning">Относится к нескольким остановкам</p>}
        </article>) : <p>По этой остановке нет исходных записей.</p>}</div>
        <div className="stop-actions">
          <section><h3>Анализ ИИ</h3>
            {data.decision_version !== undefined ? <>
              {(demoAnalysis || shownAnalysis?.prompt_version?.endsWith('-demo')) &&
                <p className="notice">{demoAnalysisLabel}</p>}
              {shownAnalysis?.prompt_version?.endsWith('-demo') && shownAnalysis.result_origin === 'MODEL' &&
                shownAnalysis.analysis_id !== liveAnalysisId &&
                <p className="evidence-meta">Повторное использование сохранённого ответа Groq.</p>}
              {analysisUnavailable && <p id="analysis-unavailable" role="status">{analysisUnavailable}</p>}
              {(shownAnalysis !== latestAnalysis) && <AnalysisSummary analysis={latestAnalysis} />}
              {(!analysisUnavailable || (shownAnalysis && shownAnalysis.status !== 'PROVIDER_UNAVAILABLE'))
                && <AnalysisSummary analysis={shownAnalysis} />}
              <button className="button button-secondary" disabled={Boolean(analysisUnavailable) || analysisPending || saving}
                aria-describedby={analysisUnavailable ? 'analysis-unavailable' : undefined}
                onClick={analyze}>{analysisPending ? 'Анализ выполняется…' : 'Запросить анализ'}</button>
              {analysisNotice && <p role="status">{analysisNotice}</p>}
            </> : <p>{analysisForbiddenMessage}</p>}
          </section>
          {data.decision_version !== undefined
            ? <form onSubmit={save}>
              <div className="panel-heading"><h3>Решение мастера</h3>
                {!!data.decision_version && <span>Версия {data.decision_version}</span>}</div>
              {data.latest_analysis?.suggested_category && <p>
                <button type="button" className="text-button" onClick={() =>
                  setCategory(data.latest_analysis?.suggested_category ?? '')}>Выбрать предложенную причину</button>
              </p>}
              <label htmlFor="category">Категория</label>
              <select id="category" value={category} onChange={(event) => setCategory(event.target.value as Category | '')} required>
                <option value="">Выберите причину</option>{Object.entries(categories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
              <label htmlFor="comment">Комментарий</label>
              <textarea id="comment" value={comment} onChange={(event) => {
                commentTouched.current = true
                setComment(event.target.value)
              }} maxLength={500} rows={2} />
              <button className="button" disabled={saving || analysisPending || !category}>{saving ? 'Сохранение…' : 'Сохранить решение'}</button>
            </form> : null}
        </div>
      </> : <p role="status">Загрузка остановки…</p>}
    <p role="status">{notice}</p>
  </section>
}

export function App() {
  const [data, setData] = useState<Dashboard | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'empty' | 'error'>('loading')
  const [error, setError] = useState('')
  const [authMessage, setAuthMessage] = useState('')
  const [token, setToken] = useState('')
  const [session, setSession] = useState(0)
  const [hash, setHash] = useState(() => window.location.hash)
  const history = hash === '#history' || hash.startsWith('#history/')
  useEffect(() => {
    const update = () => setHash(window.location.hash)
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(() => {
    if (hash === '#stops' && status === 'ready') document.getElementById('stops')?.scrollIntoView()
  }, [hash, status])
  const [revision, setRevision] = useState(0)
  const [stop, setStop] = useState<string | null>(null)
  const previousFocus = useRef<HTMLElement | null>(null)
  const openStop = useCallback((id: string) => {
    previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setStop(id)
  }, [])
  const closeStop = useCallback(() => { setStop(null); previousFocus.current?.focus() }, [])
  const refresh = useCallback(() => setRevision((previous) => previous + 1), [])
  const changeToken = useCallback((value: string) => {
    setAuthMessage('')
    setToken(value)
    setSession((previous) => previous + 1)
    setStop(null)
    setData(null)
    setStatus('loading')
  }, [])
  const expireToken = useCallback((message: string) => {
    changeToken('')
    setAuthMessage(message)
  }, [changeToken])

  useEffect(() => {
    if (history) return
    const abort = new AbortController()
    const options = { signal: abort.signal }
    async function load() {
      setStatus((before) => before === 'ready' ? 'ready' : 'loading')
      try {
        const requested = new URLSearchParams(location.search).get('shift_id')
        const first = requested ?? (await request<{ items: ShiftSummary[] }>('/shifts', token, options)).items[0]?.shift_id
        if (!first) { if (!abort.signal.aborted) setStatus('empty'); return }
        const path = '/shifts/' + encodeURIComponent(first)
        const [shift, states, stops] = await Promise.all([
          request<ShiftDetail>(path, token, options),
          request<{ items: Interval[] }>(path + '/timeline', token, options),
          request<{ items: Stop[] }>(path + '/stop-events', token, options),
        ])
        if (abort.signal.aborted) return
        setData({ shift, intervals: timelineOrder(states.items), stops: stops.items })
        setStatus('ready')
      } catch (issue) {
        if (abort.signal.aborted) return
        if (issue instanceof ApiError && issue.status === 401 && token) {
          expireToken(issue.message)
        } else {
          setError(issue instanceof ApiError ? issue.message : 'Не удалось связаться с сервисом.')
          setStatus('error')
        }
      }
    }
    void load()
    return () => abort.abort()
  }, [token, revision, expireToken, history])

  const shift = data?.shift
  return <div className="app-shell">
    <Header token={token} onToken={changeToken} history={history} />
    <div className="workspace">
    {authMessage && <p className="notice session-notice" role="alert">{authMessage}</p>}
    {history ? <History key={session} token={token} id={hash.slice('#history/'.length)} onExpire={expireToken} /> : <main id="overview">
      {status !== 'ready' || !shift || !data ? <section className="panel empty">
        <h1>Сменный журнал</h1>
        {status === 'loading' ? <p role="status">Загрузка смены…</p>
          : <><p role={status === 'error' ? 'alert' : 'status'}>{status === 'error' ? error : 'Нет доступной смены. После загрузки комплекта S01 обновите данные.'}</p>
            <button className="button" onClick={refresh}>Обновить данные</button></>}
      </section> : <>
        <div className="page-heading">
          <div><h1>Разбор смены {shift.source_shift_id}</h1><p>{dateLabel(shift.start_at)} · {shiftTime(shift.start_at)}–{shiftTime(shift.end_at)} · UTC+05:00</p><p className="source-label">Синтетические данные участников · завершённая смена</p></div>
          <div className="machine"><span>Станок</span><strong>{shift.machine_id}</strong><span className="machine-divider" /><span>Изделие</span><strong>{shift.product}</strong></div>
        </div>
        <Metrics shift={shift} />
        <div className="dashboard-grid top-grid">
          <section className="panel timeline"><div className="panel-heading"><h2>Хронология смены</h2><span>UTC+05:00</span></div>
            <div className="periods"><span>Плановое время <b>{minutes(shift.time.planned_seconds)}</b></span><span>Работа <b>{minutes(shift.time.run_seconds)}</b></span><span>Перерыв <b>{minutes(shift.time.break_seconds)}</b></span></div>
            <Timeline shift={shift} intervals={data.intervals} open={openStop} />
          </section>
          <Losses shift={shift} />
        </div>
        <div className="dashboard-grid bottom-grid" id="stops">
          <section className="panel stops">
            <div className="panel-heading"><h2>Остановки</h2><span>{data.stops.length} · {minutes(shift.time.stop_seconds)}</span></div>
            {data.stops.length ? <table>
              <thead><tr><th scope="col">Интервал</th><th scope="col">Событие</th><th scope="col">Время</th><th scope="col"><span className="sr-only">Действие</span></th></tr></thead>
              <tbody>{data.stops.map((item) => <tr key={item.event_id}>
                <th scope="row">{shiftTime(item.start_at)}–{shiftTime(item.end_at)}</th>
                <td>{item.state_record_id}</td><td>{minutes(item.duration_seconds)}</td>
                <td><button className="text-button" onClick={() => openStop(item.event_id)}
                  aria-label={`Открыть остановку ${shiftTime(item.start_at)}–${shiftTime(item.end_at)}`}>Открыть</button></td>
              </tr>)}</tbody>
            </table> : <p>Остановок в смене нет.</p>}
          </section>
          {shift.downtime_by_reason && <ReasonDistribution downtime={shift.downtime_by_reason} />}
        </div>
        {stop && <StopPanel key={stop} id={stop} close={closeStop} token={token} onTokenInvalid={expireToken} onSaved={refresh} />}
        {!!shift.warnings.length && <p className="notice" role="status">{shift.warnings.includes('PERFORMANCE_OVER_100') ? 'Производительность превышает 100 %. Проверьте норматив цикла и исходные данные.' : 'Есть предупреждения по исходным данным.'}</p>}
        <footer><span>ShiftLens AI · Сменный журнал</span><span>Покрытие данных {percent(shift.coverage_percent)}</span></footer>
      </>}
    </main>}
    </div>
  </div>
}
