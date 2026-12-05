import type { Run, Target } from '../live/useLiveRun'

interface Props {
  /** Null while the states are not known. */
  targets: Target[] | null
  /** The architecture of the run, or the one a new run would use. */
  selected: string
  run: Run | null
  /** True while an error is already on screen, such as a refused start. */
  quiet: boolean
}

/** Every architecture in config.yaml with the state its latest health check found. */
export function ArchitectureList({ targets, selected, run, quiet }: Props) {
  const picked = targets?.find((target) => target.name === selected)
  return (
    <section aria-labelledby="architectures-title">
      <h2 id="architectures-title" className="sr-only">
        Architectures
      </h2>
      {targets ? (
        <ul className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
          {targets.map((target) => {
            const live = target.state === 'live'
            const current = target.name === selected
            return (
              <li
                key={target.name}
                aria-current={current || undefined}
                title={`${target.base_url}${target.detail ? ` · ${target.detail}` : ''}`}
                className={`grid grid-cols-[8px_minmax(0,1fr)] content-start gap-x-2 rounded-control border border-hairline px-3 py-2 ${
                  current ? 'bg-raised' : 'bg-card'
                }`}
              >
                <span aria-hidden className="flex h-5 items-center">
                  <span className={`size-2 rounded-full ${live ? 'bg-positive' : 'bg-negative'}`} />
                </span>
                <span className="break-words text-caption font-medium">{target.label}</span>
                <span className="col-start-2 break-words text-meta text-secondary">
                  {live ? (
                    <>
                      Live · <span className="figures">{target.version}</span>
                    </>
                  ) : (
                    `Down · ${target.detail}`
                  )}
                </span>
              </li>
            )
          })}
        </ul>
      ) : (
        <p className="text-body text-secondary">Architecture states are not known yet</p>
      )}
      {!run && !quiet && picked?.state === 'down' && (
        <p role="status" className="mt-2 text-body">
          {picked.label} at <span className="figures">{picked.base_url}</span> is down, so a run
          cannot start
        </p>
      )}
    </section>
  )
}
