import { useEffect, useRef } from 'react'
import { graphic, init, use } from 'echarts/core'
import { CustomChart, type CustomSeriesOption } from 'echarts/charts'
import { GridComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import type { Interval, ShiftDetail, StateKind } from './api'
import { minutes, shiftTime } from './format'

use([CustomChart, GridComponent, SVGRenderer])

export const states: Record<StateKind, { label: string; color: string }> = {
  RUN: { label: 'Работа', color: '#0E7C66' },
  STOP: { label: 'Простой', color: '#C2410C' },
  BREAK: { label: 'Перерыв', color: '#9AA5B1' },
  NO_SIGNAL: { label: 'Нет сигнала', color: '#736CBF' },
}

export function Timeline({ shift, intervals, open }: { shift: ShiftDetail; intervals: Interval[]; open?: (id: string) => void }) {
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!host.current) return
    // Оба API /timeline возвращают state_intervals, а event_id связывает только STOP со stop_events.
    // Здесь время переводится в координаты графика. NO_SIGNAL остаётся самостоятельным состоянием.
    const start = Date.parse(shift.start_at)
    const chart = init(host.current, undefined, { renderer: 'svg' })
    const series: CustomSeriesOption = {
      type: 'custom',
      data: intervals.map((item, index) => [
        (Date.parse(item.start_at) - start) / 60_000,
        (Date.parse(item.end_at) - start) / 60_000,
        index,
      ]),
      renderItem: (params, api) => {
        const coords = params.coordSys as typeof params.coordSys & { x: number; y: number; width: number; height: number }
        if (coords.type !== 'cartesian2d') return undefined
        const [left, y] = api.coord([api.value(0), 0])
        const [right] = api.coord([api.value(1), 0])
        const item = intervals[Number(api.value(2))]
        const shape = graphic.clipRectByRect(
          { x: left + 1, y: y - 15, width: Math.max(right - left - 2, 0), height: 30 },
          { x: coords.x, y: coords.y, width: coords.width, height: coords.height },
        )
        return shape ? { type: 'rect', cursor: item.event_id && open ? 'pointer' : 'default', shape: { ...shape, r: 4 }, style: { fill: states[item.kind].color } } : undefined
      },
    }
    chart.setOption({
      animation: false,
      grid: { left: 25, right: 25, top: 7, bottom: 27 },
      xAxis: {
        type: 'value', min: 0, max: shift.time.shift_seconds / 60, interval: 60,
        axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { color: '#4A5663', fontSize: 11, formatter: (value: number) => shiftTime(new Date(start + value * 60_000).toISOString()) },
        splitLine: { lineStyle: { color: '#E1E7EE', type: 'dashed' } },
      },
      yAxis: { type: 'value', show: false, min: -1, max: 1 },
      series: [series],
    })
    chart.on('click', (value) => {
      const id = intervals[value.dataIndex]?.event_id
      if (id) open?.(id)
    })
    const resize = new ResizeObserver(() => chart.resize())
    resize.observe(host.current)
    return () => { resize.disconnect(); chart.dispose() }
  }, [shift, intervals, open])

  return <>
    <div className="timeline-chart" ref={host} aria-hidden="true" />
    <div className="timeline-legend">
      {Object.entries(states).filter(([kind]) => intervals.some((item) => item.kind === kind))
        .map(([kind, state]) => <span key={kind}><i style={{ background: state.color }} />{state.label}</span>)}
    </div>
    <details className="timeline-table">
      <summary>Показать интервалы таблицей</summary>
      <table>
        <thead><tr><th scope="col">Состояние</th><th scope="col">Интервал</th><th scope="col">Время</th></tr></thead>
        <tbody>{intervals.map((item) => <tr key={item.state_interval_id}>
          <th scope="row">{item.event_id && open
            ? <button className="text-button" onClick={() => open(item.event_id!)}
                aria-label={`Открыть интервал простоя ${shiftTime(item.start_at)}–${shiftTime(item.end_at)}`}>{states[item.kind].label}</button>
            : states[item.kind].label}</th>
          <td>{shiftTime(item.start_at)}–{shiftTime(item.end_at)}</td><td>{minutes(item.duration_seconds)}</td>
        </tr>)}</tbody>
      </table>
    </details>
  </>
}
