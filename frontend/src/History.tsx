import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, request, type HistoricalShift, type HistoryPage, type Interval, type SlowSeries } from './api'
import { dateLabel, evidenceTime, minutes, parts, percent, shiftTime } from './format'
import { Timeline } from './Timeline'

const historyPath = '/history/shifts'
export const PAGE_SIZE = 5

type Filters = { machine_id: string; product: string; source_shift_id: string; from: string; to: string }
const emptyFilters: Filters = { machine_id: '', product: '', source_shift_id: '', from: '', to: '' }

export function historyQuery(filters: Filters, offset: number) {
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) })
  for (const [field, value] of Object.entries(filters)) {
    if (value.trim()) query.set(field, field === 'from' || field === 'to' ? value + 'T00:00:00+05:00' : value.trim())
  }
  return query.toString()
}

function historyError(error: unknown) {
  if (!(error instanceof ApiError)) return 'Не удалось связаться с сервером. Повторите запрос.'
  switch (error.status) {
    case 401: return 'Сеанс завершён. Введите действующий токен.'
    case 403: return 'Для этого токена не выдан доступ к истории смен.'
    case 404: return 'Смена отсутствует или недоступна.'
    case 422: return 'Проверьте фильтры, диапазон дат или ссылку на смену.'
    case 503: return 'История временно недоступна. Повторите запрос.'
    default: return 'Не удалось загрузить историю. Повторите запрос.'
  }
}

type Result<T> = { data?: T; error?: unknown }
type Session = { token: string; onExpire: (message: string) => void }

function useHistoryLoad<T>(load: (signal: AbortSignal) => Promise<T>, onExpire: Session['onExpire']) {
  const [result, setResult] = useState<Result<T>>({})
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    load(controller.signal).then((data) => {
      if (!controller.signal.aborted) setResult({ data })
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return
      controller.abort()
      if (error instanceof ApiError && error.status === 401) onExpire(historyError(error))
      else setResult({ error })
    })
    return () => controller.abort()
  }, [load, onExpire, revision])
  return { ...result, retry: () => { setResult({}); setRevision((value) => value + 1) } }
}

function LoadState({ error, retry }: { error?: unknown; retry: () => void }) {
  return error ? <section className="panel empty"><p role="alert">{historyError(error)}</p>
    <button className="button button-secondary" onClick={retry}>Повторить</button>
  </section> : <section className="panel empty"><p role="status">Загрузка истории…</p></section>
}

const scopeLabel = (scope: HistoricalShift['metrics']['scope']) =>
  scope === 'OBSERVED_WINDOW' ? 'Наблюдаемое окно' : 'Вся смена'
const knownPercent = (value: string | null) => value === null ? 'неизвестно' : percent(value)
const knownParts = (value: number | null) => value === null ? 'неизвестно' : parts(value) + ' шт.'

function HistoryList({ token, onExpire, query, onPage }: Session & {
  query: string; onPage: (offset: number) => void
}) {
  const load = useCallback((signal: AbortSignal) =>
    request<HistoryPage>(historyPath + '?' + query, token, { signal, cache: 'no-store' }), [query, token])
  const { data, error, retry } = useHistoryLoad(load, onExpire)
  if (!data) return <LoadState error={error} retry={retry} />
  const { limit, offset, total } = data.pagination
  return <section className="panel history-results" aria-label="Результаты истории">
    {!data.items.length ? <p role="status">Смены по выбранным фильтрам не найдены.</p> :
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Таблица истории смен">
        <table>
          <thead><tr><th scope="col">Смена</th><th scope="col">Дата</th><th scope="col">Станок · изделие</th>
            <th scope="col">A</th><th scope="col">P</th><th scope="col">Q</th><th scope="col">OEE</th>
            <th scope="col">Брак</th><th scope="col">Покрытие</th><th scope="col">Область</th>
            <th scope="col" className="history-open"><span className="sr-only">Действие</span></th></tr></thead>
          <tbody>{data.items.map((row) => <tr key={row.shift_id}>
            <th scope="row"><a className="text-button history-shift-number"
              aria-label={`Смена ${row.source_shift_id}, подробности`}
              href={'#history/' + encodeURIComponent(row.shift_id)}>{row.source_shift_id}</a></th>
            <td>{dateLabel(row.start_at)}</td><td>{row.machine_id} · {row.product}</td>
            <td>{knownPercent(row.metrics.availability_percent)}</td><td>{knownPercent(row.metrics.performance_percent)}</td>
            <td>{knownPercent(row.metrics.quality_percent)}</td><td><b>{knownPercent(row.metrics.oee_percent)}</b></td>
            <td>{knownPercent(row.reject_rate_percent)}</td><td>{knownPercent(row.coverage_percent)}</td>
            <td><span className={'scope-tag ' + (row.metrics.scope === 'OBSERVED_WINDOW' ? 'observed' : '')}>{scopeLabel(row.metrics.scope)}</span></td>
            <td className="history-open"><a className="text-button" href={'#history/' + encodeURIComponent(row.shift_id)} aria-label={'Открыть ' + row.source_shift_id}>Открыть</a></td>
          </tr>)}</tbody>
        </table>
      </div>}
    {data.items.some((row) => row.metrics.scope === 'OBSERVED_WINDOW') &&
      <p className="panel-subtitle">Для наблюдаемого окна OEE и доля брака относятся к доступной телеметрии.</p>}
    <div className="pagination">
      <p role="status">{data.items.length ? 'Показано ' + (offset + 1) + '–' + (offset + data.items.length) + ' из ' + total : 'Всего доступно: ' + total}</p>
      <div><button className="button button-secondary" disabled={offset === 0} onClick={() => onPage(Math.max(0, offset - limit))}>Назад</button>
        <button className="button button-secondary" disabled={offset + limit >= total} onClick={() => onPage(offset + limit)}>Далее</button></div>
    </div>
  </section>
}

function Entry({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd className={value === 'неизвестно' ? 'unknown-value' : ''}>{value}</dd></div>
}

// GET /api/v1/history/shifts/{id}/slow-cycles: oee/slow_cycles.py группирует смежные cycles
// длиннее норматива внутри одного RUN из state_intervals. Экв. изделий = превышение в секундах × гнёзда / норматив цикла.
function SlowCycles({ rows }: { rows: SlowSeries[] }) {
  return <section className="panel" id="slow-cycles" aria-labelledby="slow-cycles-heading">
    <h2 id="slow-cycles-heading">Серии замедленных циклов</h2>
    {!rows.length ? <p className="panel-subtitle">В наблюдаемой телеметрии замедленных серий нет.</p> :
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Таблица замедлений">
        <table><thead><tr><th scope="col">Интервал</th><th scope="col">Циклы</th><th scope="col">Норма</th><th scope="col">Длительности</th>
          <th scope="col">Сверх нормы</th><th scope="col">Эквивалент выпуска</th></tr></thead>
          <tbody>{rows.map((row) => <tr key={row.first_cycle_no}>
            <th scope="row">{evidenceTime(row.start_at)}–{evidenceTime(row.end_at)}</th>
            <td>{row.first_cycle_no}–{row.last_cycle_no} · {row.cycle_count} циклов</td>
            <td>{parts(row.ideal_cycle_s)} с</td>
            <td><ul className="duration-list">{Object.entries(row.duration_counts).map(([duration, count]) =>
              <li key={duration}>{duration} с × {count}</li>)}</ul></td>
            <td>{parts(row.excess_seconds)} с</td><td>{parts(row.equivalent_parts)} шт.</td>
          </tr>)}</tbody></table>
      </div>}
  </section>
}

function HistoryDetail({ id, token, onExpire }: Session & { id: string }) {
  const load = useCallback(async (signal: AbortSignal) => {
    const path = historyPath + '/' + encodeURIComponent(id)
    const options = { signal, cache: 'no-store' as const }
    const [shift, timeline, series] = await Promise.all([
      request<HistoricalShift>(path, token, options),
      request<{ items: Interval[] }>(path + '/timeline', token, options),
      request<{ items: SlowSeries[] }>(path + '/slow-cycles', token, options),
    ])
    return { shift, timeline: timeline.items, series: series.items }
  }, [id, token])
  const { data, error, retry } = useHistoryLoad(load, onExpire)
  if (!data) return <><h1>Подробности смены</h1><LoadState error={error} retry={retry} /></>
  const { shift, timeline, series } = data
  const { metrics, production, time, losses } = shift
  // Детали истории: доля брака = rejected / produced из quality_summaries в указанном ею охвате.
  // Наблюдаемое плановое время = плановое время − NO_SIGNAL из state_intervals. OEE для окна
  // приходит в oee_percent, полный OEE при пропусках остаётся null в full_shift_oee_percent.
  const partial = metrics.scope === 'OBSERVED_WINDOW'
  const gaps = timeline.filter((row) => row.kind === 'NO_SIGNAL')
  return <>
    <div className="page-heading history-heading">
      <div><h1>Смена {shift.source_shift_id} · подробности</h1>
        <p>{shift.machine_id} · {shift.product} · {dateLabel(shift.start_at)} · {shiftTime(shift.start_at)}–{shiftTime(shift.end_at)} UTC+05:00</p><p className="source-label">Синтетические данные участников</p></div>
      <span className={'scope-tag ' + (partial ? 'observed' : '')}>{scopeLabel(metrics.scope)}</span>
    </div>
    {partial && <p className="coverage-notice">Телеметрия недоступна {gaps.map((gap) =>
      shiftTime(gap.start_at) + '–' + shiftTime(gap.end_at)).join(', ')}. Показатели рассчитаны за {minutes(time.observed_seconds)} наблюдаемого времени.</p>}
    <dl className="history-kpis">
      <Entry label={partial ? 'Наблюдаемый OEE' : 'OEE за смену'} value={knownPercent(metrics.oee_percent)} />
      {partial && <Entry label="Полный OEE смены" value={knownPercent(metrics.full_shift_oee_percent)} />}
      <Entry label="Покрытие телеметрии" value={knownPercent(shift.coverage_percent)} />
      <Entry label="Простой (STOP)" value={minutes(time.stop_seconds)} />
      <Entry label={partial ? 'Нет сигнала (NO_SIGNAL)' : 'Доля брака'} value={partial ? minutes(time.unknown_seconds) : knownPercent(production.reject_rate_percent)} />
    </dl>
    <section className="panel" aria-label="Хронология смены"><div className="panel-heading"><h2>Хронология смены</h2><span>UTC+05:00</span></div>
      <Timeline shift={shift} intervals={timeline} />
    </section>
    <div className="dashboard-grid history-diagnostics">
      <section className="panel"><h2>Выпуск и план</h2><p className="panel-subtitle">{partial ? 'Факт и брак по наблюдаемым циклам' : 'Выпуск за полную смену'}</p>
        <dl className="history-definition">
          <Entry label="План годных" value={knownParts(production.target_good)} />
          <Entry label="Выпущено" value={knownParts(production.produced)} />
          <Entry label="Годных" value={knownParts(production.good)} />
          <Entry label="Брак" value={knownParts(production.rejected) + ' · ' + knownPercent(production.reject_rate_percent)} />
          <Entry label="Недовыпуск смены" value={knownParts(production.shortfall)} />
          <Entry label="Выполнение плана" value={knownPercent(production.plan_completion_percent ?? null)} />
          {partial && <Entry label="Теоретическая ёмкость окна без связи" value={losses.unknown_capacity_parts === null ? 'неизвестно' : parts(losses.unknown_capacity_parts) + ' шт.'} />}
        </dl>
        {partial && <p className="panel-subtitle">Ёмкость — расчёт по нормативу. Фактический выпуск в окне без связи неизвестен.</p>}
      </section>
      <section className="panel"><h2>{partial ? 'A / P / Q за наблюдаемое окно' : 'Составляющие OEE'}</h2>
        <dl className="history-definition">
          <Entry label="Доступность" value={knownPercent(metrics.availability_percent)} />
          <Entry label="Производительность" value={knownPercent(metrics.performance_percent)} />
          <Entry label="Качество" value={knownPercent(metrics.quality_percent)} />
          <Entry label="Потери скорости" value={losses.performance_seconds === null ? 'неизвестно'
            : parts(losses.performance_seconds) + ' с · ' + parts(losses.performance_parts) + ' экв. шт.'} />
        </dl>
      </section>
    </div>
    <SlowCycles rows={series} />
    <p className="panel-subtitle">Сводка по браку относится к смене или наблюдаемому окну. Данных о браке по отдельным циклам нет.</p>
  </>
}

export function History({ token, id, onExpire }: Session & { id: string }) {
  const [draft, setDraft] = useState(emptyFilters)
  const [filters, setFilters] = useState(emptyFilters)
  const [offset, setOffset] = useState(0)
  const [filterRevision, setFilterRevision] = useState(0)
  const region = useRef<HTMLDivElement>(null)
  useEffect(() => { region.current?.focus() }, [id])
  const query = historyQuery(filters, offset)
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setFilters(draft)
    setOffset(0)
    setFilterRevision((value) => value + 1)
  }
  return <main className="history-main" id="history-content">
    <div ref={region} tabIndex={-1} className="history-focus">
      {id && <a href="#history" className="back-link">← К истории смен</a>}
      {!id && <div className="page-heading history-heading"><div><h1>История смен</h1>
        <p>Синтетические данные участников · журнал завершённых смен · UTC+05:00</p></div></div>}
      {!token ? <section className="panel empty">
        {id && <h1>Подробности смены</h1>}
        <p>Войдите по токену, чтобы открыть историю смен.</p>
      </section> : id ? <HistoryDetail key={id} id={id} token={token} onExpire={onExpire} /> : <>
        <form className="panel history-filters" onSubmit={apply}>
          {([['machine_id', 'Станок'], ['product', 'Изделие'], ['source_shift_id', 'Смена'],
            ['from', 'С даты'], ['to', 'По дату, не включая']] as const).map(([field, label]) =>
            <label key={field}>{label}<input type={field === 'from' || field === 'to' ? 'date' : 'text'}
              value={draft[field]} onChange={(event) => setDraft({ ...draft, [field]: event.target.value })}
              placeholder={field === 'machine_id' ? 'Все станки' : field === 'product' ? 'Все изделия' : field === 'source_shift_id' ? 'Все смены' : undefined} /></label>)}
          <button className="button" type="submit">Применить</button>
        </form>
        <HistoryList key={query + ':' + filterRevision} token={token} query={query} onExpire={onExpire} onPage={setOffset} />
      </>}
    </div>
  </main>
}
