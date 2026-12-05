import { CircleHelp, Radio, TriangleAlert } from 'lucide-react'
import { memo, useState, type ReactNode } from 'react'

import { clockTime, employee, events, offsetOf, questions, roleLabel, timeline } from '../demo/shift'
import type { Answer, LiveRun, Sent, Violation } from '../live/useLiveRun'
import { icon } from '../tokens'

type Filter = 'all' | Sent['kind']

const filters: ReadonlyArray<{ value: Filter; label: string }> = [
  { value: 'all', label: 'All' },
  { value: 'event', label: 'Events' },
  { value: 'question', label: 'Questions' },
]

const statusLabel: Record<string, string> = {
  answered: 'Answered',
  clarify: 'Asked to clarify',
  not_found: 'Not found',
  escalated: 'Escalated',
}

const count = (value: number) => value.toLocaleString('en-US')
const ms = (value: number) => `${value < 10 ? value.toFixed(1) : count(Math.round(value))} ms`
/**
 * Build time, in one format wherever it appears: up to three decimals, so that a
 * value just over its limit does not read as the limit.
 */
const buildMs = (value: number) => `${value.toLocaleString('en-US', { maximumFractionDigits: 3 })} ms`
const tokens = (value: number) => `${count(value)} ${value === 1 ? 'token' : 'tokens'}`

const budgetName = {
  context_tokens: 'context',
  recall_calls: 'recall calls',
  recall_tokens: 'recall',
  build_ms: 'build',
}

function overBudget({ budget, value, limit }: Violation) {
  // A text that cannot be counted breaks its budget; there is no figure to show.
  if (value === null) {
    return `${budgetName[budget]} tokens could not be counted, limit ${count(limit)}`
  }
  const said = {
    context_tokens: `context ${tokens(value)}, limit ${count(limit)}`,
    recall_calls: `${count(value)} recall calls, limit ${count(limit)}`,
    recall_tokens: `recall ${tokens(value)}, limit ${count(limit)}`,
    build_ms: `build ${buildMs(value)} (self-reported), limit ${count(limit)} ms`,
  }
  return said[budget]
}

/** The icon carries the colour: red text on a raised row would fall below 4.5:1. */
function Problem({ children }: { children: ReactNode }) {
  return (
    <p className="flex gap-2 text-meta">
      <TriangleAlert {...icon} aria-hidden className="shrink-0 text-negative" />
      <span className="min-w-0 break-words">{children}</span>
    </p>
  )
}

const failureLabel = { invalid: 'Invalid answer', timeout: 'Timed out', error: 'Failed' }

function AnswerBlock({ answer }: { answer: Answer | undefined }) {
  const frame = 'mt-2 border-t border-hairline pt-2'
  if (!answer) return <p className={`${frame} text-meta text-secondary`}>Waiting for an answer</p>
  const notes = [
    ...answer.notes.map((note) => `Noted: ${note}`),
    ...(answer.saved ? [] : ['Not yet written to answers.ndjson']),
  ].map((note) => <Problem key={note}>{note}</Problem>)
  const roundTrip = `Round trip ${ms(answer.round_trip_ms)}`
  if (answer.result !== 'answer') {
    return (
      <div className={frame}>
        <Problem>
          {failureLabel[answer.result]}: {answer.error}
        </Problem>
        <p className="figures mt-1 text-meta text-secondary">{roundTrip}</p>
        {notes}
      </div>
    )
  }
  const figures = [
    roundTrip,
    answer.build_ms !== null && `build ${buildMs(answer.build_ms)} (self-reported)`,
    answer.model_ms !== null && `model ${ms(answer.model_ms)} (self-reported)`,
    answer.last_event_seq !== null && `events up to seq ${answer.last_event_seq}`,
    answer.recall_calls !== null &&
      `${answer.recall_calls} recall ${answer.recall_calls === 1 ? 'call' : 'calls'}`,
    answer.context_tokens !== null && `context ${tokens(answer.context_tokens)}`,
    answer.recall_tokens !== null && `recall ${tokens(answer.recall_tokens)}`,
  ].filter(Boolean)
  return (
    <div className={frame}>
      <p className="text-meta text-secondary">
        {answer.status ? (statusLabel[answer.status] ?? answer.status) : 'No status'}
      </p>
      {answer.answer && <p className="break-words">{answer.answer}</p>}
      {answer.escalation && <p className="break-words">Reason: {answer.escalation.reason}</p>}
      <p className="figures mt-1 text-meta text-secondary">{figures.join(' · ')}</p>
      {(answer.context_tokens === null || answer.recall_tokens === null) && (
        <p className="text-meta text-secondary">Some tokens were not counted</p>
      )}
      {answer.violations.map((violation) => (
        <Problem key={violation.budget}>Over budget: {overBudget(violation)}</Problem>
      ))}
      {notes}
    </div>
  )
}

const Row = memo(function Row({
  item,
  answer,
  failure,
}: {
  item: Sent
  answer?: Answer
  failure?: string
}) {
  const author = employee(item.author)
  const isQuestion = item.kind === 'question'
  const Icon = isQuestion ? CircleHelp : Radio
  return (
    <li
      className={`grid grid-cols-[48px_16px_minmax(0,1fr)_72px] gap-x-2 rounded-control px-2 py-2 ${
        isQuestion ? 'bg-raised' : ''
      }`}
    >
      <time className="figures text-caption text-secondary">{clockTime(offsetOf(item.sim_time))}</time>
      <span className="flex h-5 items-center">
        <Icon
          {...icon}
          aria-label={isQuestion ? 'Question' : 'Event'}
          className={isQuestion ? 'text-primary' : 'text-secondary'}
        />
      </span>
      <div>
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="font-medium">{author.name}</span>
          {author.role && (
            <span className="text-meta text-secondary">
              {roleLabel(author.role)} · <span className="figures">{author.warehouse}</span>
            </span>
          )}
        </div>
        {item.injected && <p className="text-meta text-secondary">Supervisor reply</p>}
        <p className={`break-words ${isQuestion ? 'text-primary' : 'text-secondary'}`}>{item.text}</p>
        {isQuestion && <AnswerBlock answer={answer} />}
        {failure && (
          <div className="mt-1">
            <Problem>Not delivered: {failure}</Problem>
          </div>
        )}
      </div>
      <span className="figures text-right text-meta leading-5 text-secondary">
        {isQuestion ? `Q${item.question_no}` : `Seq ${item.seq}`}
      </span>
    </li>
  )
})

type Props = Pick<LiveRun, 'sent' | 'answers' | 'failures'>

/** Newest first, exactly what the backend reports as sent. */
export const LiveFeed = memo(function LiveFeed({ sent, answers, failures }: Props) {
  const [filter, setFilter] = useState<Filter>('all')
  const sentEvents = sent.filter((item) => item.kind === 'event' && !item.injected).length
  const sentQuestions = sent.filter((item) => item.kind === 'question').length
  const answered = Object.values(answers).filter((answer) => answer.result === 'answer').length
  const visible = sent.filter((item) => filter === 'all' || item.kind === filter).reverse()
  const first = timeline.find((item) => filter === 'all' || item.kind === filter)

  return (
    <section
      aria-labelledby="feed-title"
      className="flex h-160 flex-col rounded-panel border border-hairline bg-card"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline p-4">
        <div>
          <h2 id="feed-title" className="font-medium">
            Live feed
          </h2>
          <p className="figures text-meta text-tertiary">
            Sent {sentEvents} of {events.length} events · {sentQuestions} of {questions.length}{' '}
            questions · {answered} answered
          </p>
        </div>
        <div role="group" aria-label="Show" className="flex gap-1">
          {filters.map((option) => (
            <button
              key={option.value}
              type="button"
              aria-pressed={filter === option.value}
              onClick={() => setFilter(option.value)}
              className={`control ${
                filter === option.value ? 'bg-raised! text-accent' : 'text-secondary'
              }`}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>

      {visible.length === 0 ? (
        <p className="p-4 text-secondary">
          Nothing sent yet.
          {sent.length === 0 &&
            first &&
            ` First up: ${first.kind === 'event' ? `event ${first.line}` : `Q${first.line}`} at ${clockTime(first.offset)} from ${first.author}`}
        </p>
      ) : (
        <ol
          tabIndex={0}
          aria-label="Sent items, newest first"
          className="m-1 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto p-1"
        >
          {visible.map((item) => (
            <Row
              key={`${item.kind}-${item.seq ?? item.question_no}`}
              item={item}
              answer={item.question_no !== null ? answers[item.question_no] : undefined}
              failure={item.seq !== null ? failures[item.seq] : undefined}
            />
          ))}
        </ol>
      )}
    </section>
  )
})
