import { TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'

import { clockTime, employee, offsetOf, roleLabel } from '../demo/shift'
import type { Card, ClockView, Run } from '../live/useLiveRun'
import { icon } from '../tokens'

interface Props {
  run: Run | null
  clockState: ClockView['state']
  cards: Record<number, Card>
  connected: boolean
  /** Null if the reply was taken, otherwise why not. */
  onReply: (card: Card, text: string, supervisor: string) => Promise<string | null>
}

/** What has been typed into a card and not yet settled. */
interface Draft {
  text?: string
  supervisor?: string
  busy?: boolean
  /** A reply the backend took, until the card shows it: the card's error when it was sent. */
  taken?: { error: string | null }
  refused?: string
}

/** How long a taken reply keeps its card busy if the stream never says more. */
const TAKEN_MS = 5000

const time = (timestamp: string) => clockTime(offsetOf(timestamp))
const said = (value: unknown) => (typeof value === 'string' ? value : JSON.stringify(value))
const isOpen = (card: Card) => card.status === 'open' || card.status === 'sending'
const field =
  'mt-1 block h-8 w-full rounded-control border border-hairline bg-card px-3 text-body'

function Values({ title, values }: { title: string; values: unknown[] }) {
  return (
    <div className="mt-3">
      <h4 className="text-meta text-secondary">{title}</h4>
      {values.length === 0 ? (
        <p className="text-caption text-secondary">None given</p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1">
          {values.map((value, index) => (
            <li key={index} className="rounded-inner bg-card px-3 py-2 text-caption break-words">
              {said(value)}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function Note({ problem, children }: { problem?: boolean; children: React.ReactNode }) {
  return (
    <p className="mt-3 flex gap-2 text-meta">
      {problem && <TriangleAlert {...icon} aria-hidden className="shrink-0 text-negative" />}
      <span className="min-w-0 break-words">{children}</span>
    </p>
  )
}

function CardView({
  card,
  over,
  connected,
  draft,
  onDraft,
  onReply,
}: {
  card: Card
  /** 09:00 has been reached, or the run has failed. */
  over: boolean
  connected: boolean
  draft: Draft
  onDraft: (change: Draft) => void
  onReply: Props['onReply']
}) {
  const author = employee(card.author)
  const chosen = card.supervisors.includes(draft.supervisor ?? '')
    ? draft.supervisor!
    : (card.supervisors[0] ?? '')
  const text = draft.text ?? ''
  const id = `reply-${card.question_no}`
  // The response can arrive before the stream says "sending". A reply that failed
  // leaves the card open too, but with a new error.
  const awaiting = card.status === 'open' && draft.taken?.error === card.error
  const busy = draft.busy || awaiting

  useEffect(() => {
    if (!awaiting) return
    const timer = window.setTimeout(() => onDraft({ taken: undefined }), TAKEN_MS)
    return () => window.clearTimeout(timer)
    // onDraft is new on every render, which must not restart the wait.
  }, [awaiting])

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!text.trim() || busy || !connected) return
    onDraft({ busy: true, taken: undefined, refused: undefined })
    const refused = await onReply(card, text.trim(), chosen)
    onDraft({
      busy: false,
      taken: refused === null ? { error: card.error } : undefined,
      refused: refused ?? undefined,
    })
  }

  return (
    <li className="rounded-card border border-hairline bg-raised p-5">
      <p className="figures text-meta text-secondary">
        {card.warehouse ?? 'Unknown warehouse'} · Q{card.question_no} · raised{' '}
        {time(card.raised_sim_time)}
      </p>
      <p className="text-meta text-secondary">
        {[card.author, roleLabel(author.role)].filter(Boolean).join(' · ')}
      </p>
      <h3 className="mt-2 font-medium break-words">{card.question}</h3>
      <p className="mt-1 text-caption break-words text-secondary">{card.reason}</p>
      <Values title="Competing values" values={card.competing_values} />
      <Values title="Evidence" values={card.evidence} />

      {card.error && <Note problem>{card.error}</Note>}
      {card.status === 'sending' && (
        <Note>
          Sending the reply from {card.supervisor} as <span className="figures">seq {card.seq}</span>
        </Note>
      )}
      {card.status === 'unanswered' && (
        <Note>Unanswered when the run was over. A reply is no longer sent</Note>
      )}
      {card.status === 'delivery_unknown' && (
        <Note>
          {card.supervisor}: {card.reply}
        </Note>
      )}
      {card.status === 'open' && card.supervisors.length === 0 && (
        <Note problem>
          No active supervisor for {card.warehouse ?? 'this author'} in seed.sql, so no reply can be
          sent
        </Note>
      )}
      {card.status === 'open' && over && (
        <Note>The shift is over, so a reply can no longer be sent</Note>
      )}

      {card.status === 'open' && !over && card.supervisors.length > 0 && (
        <form className="mt-3" onSubmit={submit}>
          {card.supervisors.length > 1 && (
            <>
              <label className="block text-meta text-secondary" htmlFor={`${id}-as`}>
                Replying supervisor
              </label>
              <select
                id={`${id}-as`}
                value={chosen}
                onChange={(event) => onDraft({ supervisor: event.target.value })}
                className={`${field} mb-2`}
              >
                {card.supervisors.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </>
          )}
          <label className="block text-meta text-secondary" htmlFor={id}>
            Reply as {chosen}
          </label>
          <input
            id={id}
            type="text"
            autoComplete="off"
            maxLength={10000}
            value={text}
            onChange={(event) => onDraft({ text: event.target.value, refused: undefined })}
            className={field}
          />
          <button
            type="submit"
            className="control mt-2 w-full justify-center"
            disabled={!connected || !text.trim()}
            // Not `disabled`, which would drop keyboard focus for the wait.
            aria-disabled={busy}
          >
            Send reply
          </button>
        </form>
      )}
      {draft.refused && card.status === 'open' && (
        <div role="alert">
          <Note problem>{draft.refused}</Note>
        </div>
      )}
    </li>
  )
}

/** The D6 supervisor panel: a card per escalated question, until it is replied to. */
export function SupervisorPanel({ run, clockState, cards, connected, onReply }: Props) {
  // Kept here, by run and question, so that a card redrawn keeps what was typed.
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const all = Object.values(cards).sort(
    (a, b) => a.raised_sim_time.localeCompare(b.raised_sim_time) || a.question_no - b.question_no,
  )
  const waiting = all.filter((card) => card.status !== 'replied')
  const replied = all.filter((card) => card.status === 'replied')
  const open = all.filter(isOpen).length
  const unanswered = waiting.length - open
  const over = clockState === 'finished' || (run !== null && run.phase !== 'dispatching' && run.phase !== 'ready')

  return (
    <aside
      aria-labelledby="supervisor-title"
      className="flex max-h-160 flex-col rounded-well border border-hairline bg-card lg:sticky lg:top-[calc(var(--topbar-height,64px)+16px)] lg:max-h-[min(640px,calc(100vh-var(--topbar-height,64px)-32px))]"
    >
      <div className="flex items-baseline justify-between gap-2 p-4">
        <h2 id="supervisor-title" className="font-medium">
          Escalations
        </h2>
        <span role="status" className="figures text-meta">
          {open > 0 && <span className="text-accent">{open} open</span>}
          {unanswered > 0 && <span className="text-secondary">{unanswered} unanswered</span>}
        </span>
      </div>

      <div
        tabIndex={all.length > 0 ? 0 : undefined}
        aria-label="Escalation cards"
        role="region"
        className="min-h-0 flex-1 overflow-y-auto px-2 pb-2"
      >
        {waiting.length === 0 && (
          <p className="px-2 pb-2 text-secondary">
            {replied.length > 0
              ? 'No open escalations'
              : 'No open escalations. A card appears when an answer comes back escalated'}
          </p>
        )}
        <ul className="flex flex-col gap-2">
          {waiting.map((card) => {
            const key = `${card.run_id}:${card.question_no}`
            return (
              <CardView
                key={key}
                card={card}
                over={over}
                connected={connected}
                draft={drafts[key] ?? {}}
                onDraft={(change) =>
                  setDrafts((current) => ({ ...current, [key]: { ...current[key], ...change } }))
                }
                onReply={onReply}
              />
            )
          })}
        </ul>
        {replied.length > 0 && (
          <section className="mt-2 px-2">
            <h3 className="text-meta text-secondary">Replied</h3>
            <ul>
              {replied.map((card) => (
                <li key={card.question_no} className="border-t border-hairline py-2 first:border-t-0">
                  <p className="figures text-meta text-secondary">
                    Q{card.question_no} · {card.warehouse} · seq {card.seq} at{' '}
                    {card.replied_sim_time && time(card.replied_sim_time)}
                  </p>
                  <p className="text-caption break-words">
                    {card.supervisor}: {card.reply}
                  </p>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      {run && (
        <p className="border-t border-hairline px-4 py-3 text-meta text-tertiary">
          {run.pause_on_escalation
            ? 'The clock pauses while a card that can be answered is open. Play runs on without a reply until the next card'
            : 'The clock keeps running while a card is open'}
        </p>
      )}
    </aside>
  )
}
