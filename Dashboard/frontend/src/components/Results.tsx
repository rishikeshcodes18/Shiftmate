import { useState } from 'react'

import { questions, stages } from '../demo/shift'
import type { Target } from '../live/useLiveRun'

const levels = [100, 75, 50, 25, 0]
/** One neutral step per architecture, by its place in config.yaml so it never shifts with selection. */
const neutral = ['bg-primary/80', 'bg-primary/64', 'bg-primary/48', 'bg-primary/32', 'bg-primary/16']

function AccuracyByStage() {
  return (
    <figure className="xl:col-span-2">
      <figcaption>
        <h3 className="font-medium">Accuracy by shift stage</h3>
        <p className="text-meta text-secondary">
          Question counts come from the {questions.length} questions in data/. Each stage covers the
          time since the one before it
        </p>
      </figcaption>

      <div className="mt-4 grid grid-cols-[40px_minmax(0,1fr)] gap-x-2">
        <div className="figures flex h-72 flex-col justify-between text-right text-meta text-tertiary">
          {levels.map((level) => (
            <span key={level} className="-my-2">
              {level}%
            </span>
          ))}
        </div>
        <div className="relative h-72">
          <div className="absolute inset-0 flex flex-col justify-between">
            {levels.map((level) => (
              <span key={level} className="h-px bg-hairline" />
            ))}
          </div>
          <div className="absolute inset-0 grid grid-cols-5">
            {stages.map((stage) => (
              <div key={stage.percent} className="flex items-end justify-center pb-2">
                {stage.questions === 0 && <span className="figures text-meta text-tertiary">n/a</span>}
              </div>
            ))}
          </div>
          <div className="absolute inset-0 flex items-center justify-center">
            <p className="rounded-control border border-hairline bg-card px-4 py-2 text-secondary">
              No scored runs yet
            </p>
          </div>
        </div>
        <span />
        <div className="figures mt-3 grid grid-cols-5 text-center text-meta text-tertiary">
          {stages.map((stage) => (
            <div key={stage.percent}>
              <div className="text-secondary">
                {stage.percent}% · {stage.until}
              </div>
              <div>
                {stage.questions} {stage.questions === 1 ? 'question' : 'questions'}
              </div>
            </div>
          ))}
        </div>
      </div>
    </figure>
  )
}

function Runs({ targets, selected }: { targets: Target[] | null; selected: string }) {
  // The names stay listed while their states are unknown: the last list is kept.
  const [lastKnown, setLastKnown] = useState(targets)
  if (targets && targets !== lastKnown) setLastKnown(targets)
  const architectures = (targets ?? lastKnown)?.filter((target) => !target.mock)
  return (
    <div>
      <h3 className="font-medium">Comparison</h3>
      <p className="text-meta text-secondary">No scored runs yet · a mock is never scored</p>
      <table className="mt-4 w-full text-left">
        <thead className="text-meta text-secondary">
          <tr className="h-8 border-b border-hairline">
            <th className="px-2 font-medium">Architecture</th>
            <th className="px-2 text-right font-medium">Scored runs</th>
          </tr>
        </thead>
        <tbody>
          {!architectures && (
            <tr className="h-9 border-b border-hairline">
              <td colSpan={2} className="px-2 text-tertiary">
                Not known yet
              </td>
            </tr>
          )}
          {architectures?.map((a, index) => {
            const current = a.name === selected
            return (
              <tr
                key={a.name}
                aria-current={current || undefined}
                className={`h-9 border-b border-hairline ${current ? 'bg-raised' : ''}`}
              >
                <td className="rounded-l-control px-2">
                  <span className="flex items-center gap-2">
                    <span
                      className={`size-2 rounded-full ${current ? 'bg-accent' : neutral[index % neutral.length]}`}
                    />
                    {a.label}
                  </span>
                </td>
                <td className={`rounded-r-control px-2 text-right ${current ? 'text-secondary' : 'text-tertiary'}`}>
                  None
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function Results({ targets, selected }: { targets: Target[] | null; selected: string }) {
  return (
    <section aria-labelledby="results-title" className="rounded-panel border border-hairline bg-card p-4">
      <h2 id="results-title" className="font-medium">
        Results
      </h2>
      <p className="text-secondary">
        Empty until a run has ended and been scored. Scoring is not wired yet
      </p>
      <div className="mt-6 grid grid-cols-1 gap-8 xl:grid-cols-3">
        <AccuracyByStage />
        <Runs targets={targets} selected={selected} />
      </div>
    </section>
  )
}
