const zone = 'Asia/Qyzylorda'
const integer = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 })
const time = new Intl.DateTimeFormat('ru-RU', { timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const evidenceClock = new Intl.DateTimeFormat('ru-RU', { timeZone: zone, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
const date = new Intl.DateTimeFormat('ru-RU', { timeZone: zone, day: 'numeric', month: 'long', year: 'numeric' })

export const shiftTime = (value: string) => time.format(new Date(value))
export const evidenceTime = (value: string) => evidenceClock.format(new Date(value))
export const dateLabel = (value: string) => date.format(new Date(value))
export const parts = (value: string | number | null) =>
  value === null ? '—' : typeof value === 'string' && !Number.isInteger(Number(value))
    ? value.replace('.', ',')
    : integer.format(Number(value))
export const percent = (value: string | null) => value === null ? '—' : value.replace('.', ',') + ' %'
export const minutes = (seconds: number) => seconds % 60 === 0
  ? `${integer.format(seconds / 60)} мин`
  : `${integer.format(Math.floor(seconds / 60))} мин ${seconds % 60} с`
export const timelineOrder = <T extends { start_at: string; state_interval_id: string }>(rows: T[]) =>
  [...rows].sort((a, b) => Date.parse(a.start_at) - Date.parse(b.start_at) || a.state_interval_id.localeCompare(b.state_interval_id))
