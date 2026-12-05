import { Pause, Play, RotateCcw } from 'lucide-react'
import { useEffect, useRef } from 'react'

import { clockTime } from '../demo/shift'
import { speedLabel, speeds, type LiveRun } from '../live/useLiveRun'
import { icon } from '../tokens'
import { Select } from './Select'
import { ShiftTimeline } from './ShiftTimeline'

interface Props {
  live: LiveRun
  /** The architecture a new run would use. */
  selected: string
  onSelect: (name: string) => void
}

const datasets = [{ value: 'night-shift', label: 'Night shift, 3 Dec' }]

const evaluationText = {
  judging: 'Judging answers',
  report_written: 'Report written',
  failed: 'Evaluation failed',
}

interface Status {
  text: string
  strong: boolean
  /** Of the evaluation the text is about. */
  runId?: string
}

function clockStatus({ clock, run, connected, pending, evaluation }: LiveRun): Status {
  if (!connected) return { text: 'Offline', strong: true }
  if (pending === 'start') return { text: 'Starting', strong: true }
  if (pending === 'reset') return { text: 'Resetting', strong: true }
  // Of the run on the page, or of the one before a reset; never beside another run.
  if (evaluation && (!run || run.run_id === evaluation.run_id)) {
    return { text: evaluationText[evaluation.state], strong: true, runId: evaluation.run_id }
  }
  if (run?.phase === 'failed') return { text: 'Run failed', strong: true }
  if (run?.phase === 'waiting') return { text: 'Awaiting answers', strong: true }
  if (clock.state === 'finished') return { text: 'Shift ended', strong: true }
  if (clock.state === 'paused') return { text: 'Paused', strong: true }
  return { text: 'Simulated clock', strong: false }
}

export function TopBar({ live, selected, onSelect }: Props) {
  const { clock, run, connected, targets, pending } = live
  const busy = pending !== null
  const playing = clock.state === 'running' && run?.phase !== 'failed'
  const over = clock.state === 'finished' || run?.phase === 'failed'
  const target = targets?.find((t) => t.name === selected)
  const canStart = target?.state === 'live'
  const mock = run ? run.mock : target?.mock
  const status = clockStatus(live)
  const toggle = () => {
    if (playing) live.pause()
    else if (run) live.resume()
    else live.start(selected)
  }
  const options = targets?.map((t) => ({
    value: t.name,
    label: t.state === 'live' ? t.label : `${t.label}, down`,
    disabled: t.state === 'down',
  })) ?? [{ value: run?.architecture ?? selected, label: run?.label ?? 'Not checked yet' }]

  // Published for whatever is pinned under the bar, which grows when it wraps.
  const bar = useRef<HTMLElement>(null)
  useEffect(() => {
    const element = bar.current
    if (!element) return
    const observer = new ResizeObserver(() =>
      document.documentElement.style.setProperty('--topbar-height', `${element.offsetHeight}px`),
    )
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  return (
    <header ref={bar} className="sticky top-0 z-10 border-b border-hairline bg-sidebar">
      <div className="mx-auto flex min-h-16 max-w-360 flex-wrap items-center gap-x-4 gap-y-2 px-6 py-1">
        <div className="mr-2">
          <div className="font-medium">ShiftMate</div>
          <div className="text-meta text-tertiary">{mock ? 'Mock replay' : 'Shift replay'}</div>
        </div>

        <Select label="Dataset" value="night-shift" options={datasets} onChange={() => {}} />
        <div className="w-64">
          <Select
            label="Architecture"
            value={run?.architecture ?? selected}
            options={options}
            onChange={onSelect}
            disabled={run !== null || busy || !targets}
          />
        </div>
        <Select
          label="Speed"
          value={clock.speed}
          options={speeds.map((s) => ({ value: s, label: speedLabel(s) }))}
          onChange={live.setSpeed}
          disabled={!connected || busy}
        />

        <div className="flex gap-2 self-end pb-1">
          <button
            type="button"
            className="control control-primary w-24 justify-center"
            onClick={toggle}
            disabled={!connected || over || (!run && !canStart)}
            // Not `disabled`, which would drop keyboard focus for the wait.
            aria-disabled={busy}
          >
            {playing ? <Pause {...icon} aria-hidden /> : <Play {...icon} aria-hidden />}
            {playing ? 'Pause' : 'Play'}
          </button>
          <button
            type="button"
            className="control"
            onClick={live.reset}
            disabled={!connected}
            aria-disabled={busy}
          >
            <RotateCcw {...icon} aria-hidden className="text-secondary" />
            Reset
          </button>
        </div>

        <div className="w-28">
          {/* The run id of an evaluation is on hover: after a reset it is nowhere else. */}
          <div className="text-meta text-secondary" title={status.runId}>
            {/* Stays mounted while empty so screen readers announce the text when it appears. */}
            <span role="status" className="text-primary">
              {status.strong ? status.text : ''}
            </span>
            {!status.strong && status.text}
          </div>
          <time className="figures block text-figure font-medium">{clockTime(clock.offset)}</time>
        </div>

        <div className="min-w-64 flex-1">
          <ShiftTimeline offset={clock.offset} playing={playing} />
        </div>
      </div>
    </header>
  )
}
