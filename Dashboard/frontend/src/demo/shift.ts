import data from 'virtual:shift-data'

import type { Employee } from './types'

const SHIFT_START = '2026-12-03T21:00:00'
/** 21:00 to 09:00, in seconds. */
export const SHIFT_SECONDS = 12 * 60 * 60

/** Seconds since the shift start. Both ends are read as UTC so no time zone applies. */
export function offsetOf(timestamp: string): number {
  return (Date.parse(`${timestamp}Z`) - Date.parse(`${SHIFT_START}Z`)) / 1000
}

/** Shift offset as 24 h HH:mm. */
export function clockTime(offset: number): string {
  const minutes = (21 * 60 + Math.floor(offset / 60)) % (24 * 60)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`
}

const employees = new Map<string, Employee>(data.employees.map((e) => [e.name, e]))

/** An author with no employee row keeps their name, with no role or warehouse. */
export function employee(name: string): Employee {
  return employees.get(name) ?? { name, role: '', organisation: '', warehouse: '' }
}

export function roleLabel(role: string): string {
  return role.replace(/_/g, ' ')
}

export interface ShiftItem {
  kind: 'event' | 'question'
  /** 1-based line number in its own file. For questions this is question_no. */
  line: number
  offset: number
  author: string
  text: string
}

const toItems = (kind: ShiftItem['kind'], lines: typeof data.events): ShiftItem[] =>
  lines.map((source, index) => ({
    kind,
    line: index + 1,
    offset: offsetOf(source.timestamp),
    author: source.author,
    text: source.text,
  }))

export const events = toItems('event', data.events)
export const questions = toItems('question', data.questions)

/** One timeline: by time; on a tie events come first, then file order. */
export const timeline: ShiftItem[] = [...events, ...questions].sort(
  (a, b) =>
    a.offset - b.offset ||
    Number(a.kind === 'question') - Number(b.kind === 'question') ||
    a.line - b.line,
)

/** How many entries of a time-ordered list are at or before `offset`. */
export function countUpTo(items: ShiftItem[], offset: number): number {
  let count = 0
  while (count < items.length && items[count].offset <= offset) count++
  return count
}

/** Questions per shift stage. Each stage covers the time since the previous one. */
export const stages = [10, 25, 50, 75, 100].map((percent, index, all) => {
  const from = ((all[index - 1] ?? 0) / 100) * SHIFT_SECONDS
  const to = (percent / 100) * SHIFT_SECONDS
  return {
    percent,
    until: clockTime(to),
    questions: questions.filter((q) => q.offset > from && q.offset <= to).length,
  }
})
