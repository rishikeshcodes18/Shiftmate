import { useCallback, useEffect, useRef, useState } from 'react'

import { offsetOf } from '../demo/shift'

export const speeds = ['1', '10', '60', '120', '600', 'max'] as const
export type Speed = (typeof speeds)[number]

export const speedLabel = (speed: Speed) => (speed === 'max' ? 'Max' : `${speed}×`)

export interface ClockView {
  /** Seconds since the shift start. */
  offset: number
  state: 'ready' | 'running' | 'paused' | 'finished'
  speed: Speed
}

export interface Run {
  run_id: string
  architecture: string
  label: string
  /** True for backend.mock_arch, which only echoes and is never a result. */
  mock: boolean
  /** From config.yaml; it changes the score. */
  pause_on_escalation: boolean
  phase: 'ready' | 'dispatching' | 'waiting' | 'ended' | 'failed'
  error: string | null
}

export interface Sent {
  kind: 'event' | 'question'
  seq: number | null
  question_no: number | null
  author: string
  sim_time: string
  text: string
  injected: boolean
}

/** One question as the backend recorded it (its answers.ndjson line and why). */
export interface Answer {
  question_no: number
  result: 'answer' | 'invalid' | 'timeout' | 'error'
  /** Why there is no answer. */
  error: string | null
  /** What was noted about a valid answer. */
  notes: string[]
  /** False while the line is still waiting to be written to answers.ndjson. */
  saved: boolean
  round_trip_ms: number
  status: string | null
  answer: string | null
  escalation: { reason: string } | null
  last_event_seq: number | null
  /** Counted by the dashboard; null when they could not be counted. */
  context_tokens: number | null
  recall_tokens: number | null
  recall_calls: number | null
  /** Both reported by the architecture itself. */
  build_ms: number | null
  model_ms: number | null
  /** Budgets this answer broke, as the dashboard flagged them. */
  violations: Violation[]
}

export interface Violation {
  budget: 'context_tokens' | 'recall_calls' | 'recall_tokens' | 'build_ms'
  /** Null when the text could not be counted, which breaks the budget too. */
  value: number | null
  limit: number
}

/** One escalated question, as the supervisor desk of the backend holds it (D6). */
export interface Card {
  run_id: string
  question_no: number
  /** Of the employee who asked; null if they are not in seed.sql. */
  warehouse: string | null
  author: string
  question: string
  reason: string
  /** As the architecture sent them: usually strings, but any JSON. */
  competing_values: unknown[]
  evidence: unknown[]
  raised_sim_time: string
  /** Active supervisors of that warehouse. */
  supervisors: string[]
  status: 'open' | 'sending' | 'replied' | 'unanswered' | 'delivery_unknown'
  reply: string | null
  supervisor: string | null
  seq: number | null
  replied_sim_time: string | null
  /** Why the latest reply did not arrive. */
  error: string | null
}

/** Where the judging of an ended run stands. The page is told nothing it found. */
export interface Evaluation {
  run_id: string
  state: 'judging' | 'report_written' | 'failed'
}

/** One entry of config.yaml with what its latest health check found. */
export interface Target {
  name: string
  label: string
  type: 'arch' | 'baseline'
  mock: boolean
  base_url: string
  state: 'live' | 'down'
  /** Why it is down. */
  detail: string | null
  /** What /health calls its version. */
  version: string | null
}

interface Feed {
  run: Run | null
  /** In send order. */
  sent: Sent[]
  answers: Record<number, Answer>
  /** Events that were not delivered, by seq. */
  failures: Record<number, string>
  /** Escalations, by question number. */
  cards: Record<number, Card>
}

const emptyFeed: Feed = { run: null, sent: [], answers: {}, failures: {}, cards: {} }
const RECONNECT_MS = 2000
/** The clock arrives every second. A proxy can hold a dead stream open, so silence counts too. */
const SILENCE_MS = 4000
/** Between the end of one round of health checks and the next. */
const HEALTH_MS = 5000
const HEALTH_LIMIT_MS = 10_000
const UNREACHABLE = 'The backend did not respond'

/** An error's `detail` as text: a string, or the list FastAPI sends with a 422. */
function detailText(detail: unknown): string | null {
  if (typeof detail === 'string') return detail
  if (!Array.isArray(detail)) return null
  const messages = detail
    .map((fault: { msg?: unknown } | null) => fault?.msg)
    .filter((msg): msg is string => typeof msg === 'string')
  return messages.length > 0 ? messages.join('. ') : null
}

/** The backend's clock and run, followed over /api/stream, plus the run controls. */
export function useLiveRun() {
  const [connected, setConnected] = useState(false)
  const [clock, setClock] = useState<ClockView>({ offset: 0, state: 'ready', speed: '1' })
  const [feed, setFeed] = useState<Feed>(emptyFeed)
  /** Of the latest run that ended. Not part of the feed: a reset does not end it. */
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null)
  /** Null until the backend has listed them, and while it cannot be reached. */
  const [targets, setTargets] = useState<Target[] | null>(null)
  /** Raised to check health again at once. */
  const [recheck, setRecheck] = useState(0)
  /** Starts refused so far, and how many of them a fresh health check has answered. */
  const refusals = useRef(0)
  const refusalsChecked = useRef(0)
  const [problem, setProblem] = useState<string | null>(null)
  /** The start or reset on its way. The run controls are disabled until it returns. */
  const [pending, setPending] = useState<'start' | 'reset' | null>(null)
  const blocked = useRef(false)
  const queue = useRef(Promise.resolve())

  useEffect(() => {
    let source: EventSource
    let retry: number | undefined
    let silence: number | undefined
    const listenForSilence = () => {
      window.clearTimeout(silence)
      silence = window.setTimeout(() => {
        source.close()
        setConnected(false)
        connect()
      }, SILENCE_MS)
    }
    const connect = () => {
      window.clearTimeout(retry)
      source = new EventSource('/api/stream')
      const on = <T,>(name: string, handle: (data: T) => void) =>
        source.addEventListener(name, (message) =>
          handle(JSON.parse((message as MessageEvent<string>).data) as T),
        )
      source.onopen = () => {
        // The server replays the whole run to every new connection.
        setFeed(emptyFeed)
        setEvaluation(null)
        setConnected(true)
        setProblem(null)
      }
      source.onerror = () => {
        window.clearTimeout(silence)
        setConnected(false)
        // The browser retries a dropped stream itself, but gives up on an error status.
        if (source.readyState === EventSource.CLOSED) {
          retry = window.setTimeout(connect, RECONNECT_MS)
        }
      }
      on<{ sim_time: string; state: ClockView['state']; speed: number | 'max' }>('clock', (data) => {
        listenForSilence()
        setClock({
          offset: offsetOf(data.sim_time),
          state: data.state,
          speed: String(data.speed) as Speed,
        })
      })
      on<Run>('run', (run) => setFeed((current) => ({ ...current, run })))
      on<Sent>('sent', (item) =>
        setFeed((current) => ({ ...current, sent: [...current.sent, item] })),
      )
      on<Answer>('answer', (answer) =>
        setFeed((current) => ({
          ...current,
          answers: { ...current.answers, [answer.question_no]: answer },
        })),
      )
      on<Card>('escalation', (card) =>
        setFeed((current) => ({
          ...current,
          cards: { ...current.cards, [card.question_no]: card },
        })),
      )
      on<{ seq: number; error: string }>('event_failed', ({ seq, error }) =>
        setFeed((current) => ({ ...current, failures: { ...current.failures, [seq]: error } })),
      )
      on<Evaluation>('evaluation', setEvaluation)
      on('reset', () => setFeed(emptyFeed))
    }
    connect()
    return () => {
      window.clearTimeout(retry)
      window.clearTimeout(silence)
      source.close()
    }
  }, [])

  useEffect(() => {
    if (!connected) {
      // A state from before the connection dropped could be wrong by now.
      setTargets(null)
      return
    }
    let stopped = false
    let next: number | undefined
    const poll = async () => {
      let listed: Target[] | null = null
      // After a refused start, a round of checks already under way is too old.
      const asked = refusals.current
      const fresh = asked > refusalsChecked.current
      try {
        const response = await fetch(`/api/architectures${fresh ? '?fresh=true' : ''}`, {
          signal: AbortSignal.timeout(HEALTH_LIMIT_MS),
        })
        if (response.ok) listed = (await response.json()) as Target[]
      } catch {
        // Shown as unknown until a later round gets through.
      }
      if (stopped) return
      if (listed) refusalsChecked.current = asked
      setTargets(listed)
      next = window.setTimeout(poll, HEALTH_MS)
    }
    void poll()
    return () => {
      stopped = true
      window.clearTimeout(next)
    }
  }, [connected, recheck])

  /** Sends one control; false if it was not carried out. */
  const send = useCallback(async (path: string, body?: object) => {
    try {
      const response = await fetch(`/api/run/${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: body && JSON.stringify(body),
      })
      if (response.ok) {
        setProblem(null)
      } else {
        const detail = await response
          .json()
          .then((data) => detailText(data.detail))
          .catch(() => null)
        setProblem(detail ?? UNREACHABLE)
      }
      return response.ok
    } catch {
      setProblem(UNREACHABLE)
      return false
    }
  }, [])

  /**
   * Controls are sent one at a time in the order given. Nothing is accepted
   * while a start or reset is on its way, so a double click cannot start two runs.
   */
  const control = useCallback(
    (path: string, body?: object) => {
      if (blocked.current) return
      const slow = path === 'start' || path === 'reset' ? path : null
      if (slow) {
        blocked.current = true
        setPending(slow)
      }
      queue.current = queue.current.then(async () => {
        const done = await send(path, body)
        if (slow) {
          blocked.current = false
          setPending(null)
          if (slow === 'start' && !done) refusals.current += 1
          // A refused start may mean an architecture has just gone down.
          setRecheck((count) => count + 1)
        }
      })
    },
    [send],
  )

  const start = useCallback(
    (architecture: string) => control('start', { architecture }),
    [control],
  )
  const pause = useCallback(() => control('pause'), [control])
  const resume = useCallback(() => control('resume'), [control])
  const reset = useCallback(() => control('reset'), [control])
  const setSpeed = useCallback(
    (speed: Speed) => control('speed', { speed: speed === 'max' ? speed : Number(speed) }),
    [control],
  )

  /**
   * Sends a supervisor's reply at once, outside the queue of run controls.
   * Null if the backend took it, otherwise why not.
   */
  const reply = useCallback(async (card: Card, text: string, supervisor: string) => {
    try {
      const response = await fetch(`/api/run/escalations/${card.question_no}/reply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: card.run_id, text, supervisor }),
      })
      if (response.ok) return null
      return await response
        .json()
        .then((data) => detailText(data.detail) ?? UNREACHABLE)
        .catch(() => UNREACHABLE)
    } catch {
      return `${UNREACHABLE}. The card shows whether the reply was sent`
    }
  }, [])

  // The clock is published once a second, so an item just sent can be ahead of it.
  const latest = feed.sent.at(-1)
  const offset = latest ? Math.max(clock.offset, offsetOf(latest.sim_time)) : clock.offset

  return {
    ...feed,
    clock: { ...clock, offset },
    connected,
    evaluation,
    targets,
    problem,
    pending,
    start,
    pause,
    resume,
    reset,
    setSpeed,
    reply,
  }
}

export type LiveRun = ReturnType<typeof useLiveRun>
