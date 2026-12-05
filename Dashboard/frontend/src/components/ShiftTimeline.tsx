import { memo } from 'react'

import { clockTime, countUpTo, SHIFT_SECONDS, timeline } from '../demo/shift'

const at = (offset: number) => `${(offset / SHIFT_SECONDS) * 100}%`
const hours = Array.from({ length: 13 }, (_, hour) => hour * 3600)
const labelled = hours.filter((offset) => offset % (3 * 3600) === 0)

/** Events are short dock lights, questions tall ones; they light up once passed. */
const Marks = memo(function Marks({ passed }: { passed: number }) {
  return timeline.map((item, index) => {
    const lit = index < passed
    const shape = item.kind === 'question' ? 'top-1 h-4 w-0.5' : 'top-2 h-2 w-px'
    const tone = lit ? (item.kind === 'question' ? 'bg-primary' : 'bg-secondary') : 'bg-primary/24'
    return (
      <span
        key={`${item.kind}-${item.line}`}
        className={`absolute -translate-x-1/2 ${shape} ${tone}`}
        style={{ left: at(item.offset) }}
      />
    )
  })
})

/** The signature of the dashboard: the night from 21:00 to 09:00 with its playhead. */
export function ShiftTimeline({ offset, playing }: { offset: number; playing: boolean }) {
  return (
    <div
      role="img"
      aria-label={`Shift timeline, 21:00 to 09:00, playhead at ${clockTime(offset)}. Short marks are events, tall marks are questions`}
      className="px-4"
    >
      <div className="relative h-6">
        <span className="absolute inset-x-0 top-3 h-px bg-hairline" />
        {hours.map((hour) => (
          <span key={hour} className="absolute top-0 h-6 w-px bg-hairline" style={{ left: at(hour) }} />
        ))}
        <Marks passed={countUpTo(timeline, offset)} />
        <span className="absolute -inset-y-1 w-0" style={{ left: at(offset) }}>
          {playing && (
            <span className="playhead-live absolute inset-y-0 -left-1 w-2 rounded-inner bg-accent" />
          )}
          <span className="absolute inset-y-0 -left-px w-0.5 bg-accent" />
          <span className="absolute -top-1 -left-1 size-2 rounded-full bg-accent" />
        </span>
      </div>
      <div className="figures relative mt-1 h-4 text-meta text-tertiary">
        {labelled.map((hour) => (
          <span key={hour} className="absolute -translate-x-1/2" style={{ left: at(hour) }}>
            {clockTime(hour)}
          </span>
        ))}
      </div>
    </div>
  )
}
