import { describe, expect, it } from 'vitest'
import { dateLabel, evidenceTime, minutes, percent, shiftTime, timelineOrder } from './format'

describe('dashboard formats', () => {
  it('shows explicit UTC+05:00 irrespective of browser timezone', () => {
    expect(shiftTime('2026-11-01T03:00:00Z')).toBe('08:00')
    expect(evidenceTime('2026-11-01T04:40:07Z')).toBe('09:40:07')
    expect(dateLabel('2026-10-31T23:00:00Z')).toMatch(/^1 ноября 2026/)
  })

  it('preserves the API display value and distinguishes unknown values', () => {
    expect(percent('76.00')).toBe('76,00 %')
    expect(percent('0.00')).toBe('0,00 %')
    expect(percent(null)).toBe('—')
    expect(minutes(3000)).toBe('50 мин')
  })

  it('sorts events by instant and then ID without mutating the response', () => {
    const rows = [
      { start_at: '2026-11-01T10:00:00+05:00', state_interval_id: 'c' },
      { start_at: '2026-11-01T03:00:00Z', state_interval_id: 'b' },
      { start_at: '2026-11-01T08:00:00+05:00', state_interval_id: 'a' },
    ]
    expect(timelineOrder(rows).map((row) => row.state_interval_id)).toEqual(['a', 'b', 'c'])
    expect(rows[0].state_interval_id).toBe('c')
  })
})
