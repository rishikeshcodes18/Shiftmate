import { useEffect, useState } from 'react'

import { ArchitectureList } from './components/ArchitectureList'
import { LiveFeed } from './components/LiveFeed'
import { Results } from './components/Results'
import { SupervisorPanel } from './components/SupervisorPanel'
import { TopBar } from './components/TopBar'
import { speedLabel, useLiveRun } from './live/useLiveRun'

export function App() {
  const live = useLiveRun()
  const [chosen, setChosen] = useState<string | null>(null)
  const { run, clock, targets } = live

  // Until one is picked, take a live architecture, a real one before a mock. It
  // then stays picked, so a change of state never swaps it under the Play button.
  const firstLive =
    targets?.find((t) => t.state === 'live' && !t.mock) ?? targets?.find((t) => t.state === 'live')
  const known = targets?.some((t) => t.name === chosen)
  const selected = (known ? chosen : (firstLive ?? targets?.[0])?.name) ?? chosen ?? ''
  const target = targets?.find((t) => t.name === selected)
  const label = run?.label ?? target?.label ?? 'No architecture'
  const mock = run ? run.mock : (target?.mock ?? false)

  useEffect(() => {
    if (!known && firstLive) setChosen(firstLive.name)
  }, [known, firstLive])

  const problem = !live.connected
    ? 'Not connected to the backend, retrying'
    : (run?.error ?? live.problem)

  return (
    <div className="min-h-screen">
      <TopBar live={live} selected={selected} onSelect={setChosen} />

      {/* The escalations stay pinned beside everything else on wide screens. */}
      <main className="mx-auto grid max-w-360 grid-cols-1 gap-4 px-6 pt-4 pb-8 lg:grid-cols-[minmax(0,1fr)_320px]">
        <header className="lg:col-span-2">
          <h1 className="text-title font-medium">
            {run ? `Run ${run.run_id}` : 'No run yet'} · {label} · {speedLabel(clock.speed)}
          </h1>
          <p className="text-body text-secondary">
            {mock
              ? 'Sends events and questions from data/ to a mock architecture that only echoes them back. Its answers are not a result'
              : 'Sends events and questions from data/ to the picked architecture at their timestamps. Scores are not shown here yet'}
          </p>
          {problem && (
            <p role="alert" className="mt-1 text-body text-negative">
              {problem}
            </p>
          )}
        </header>

        <div className="flex min-w-0 flex-col gap-4">
          <ArchitectureList
            targets={targets}
            selected={run?.architecture ?? selected}
            run={run}
            quiet={problem !== null}
          />
          <LiveFeed sent={live.sent} answers={live.answers} failures={live.failures} />
        </div>

        {/* Second in the page, so that on narrow screens it follows the feed. */}
        <div className="min-w-0 lg:row-span-2">
          <SupervisorPanel
            run={run}
            clockState={clock.state}
            cards={live.cards}
            connected={live.connected}
            onReply={live.reply}
          />
        </div>

        <div className="min-w-0">
          <Results targets={targets} selected={run?.architecture ?? selected} />
        </div>

        <footer className="text-meta text-tertiary lg:col-span-2">
          Design rules from unslop by Damir Sokolovsky, github.com/heydamir/unslop, CC BY 4.0
        </footer>
      </main>
    </div>
  )
}
