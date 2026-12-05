import { ChevronDown } from 'lucide-react'

import { icon } from '../tokens'

interface Props<T extends string> {
  label: string
  value: T
  options: ReadonlyArray<{ value: T; label: string; disabled?: boolean }>
  onChange: (value: T) => void
  disabled?: boolean
}

export function Select<T extends string>({ label, value, options, onChange, disabled }: Props<T>) {
  return (
    <label className="flex flex-col">
      <span className="text-meta text-secondary">{label}</span>
      <span className="relative mt-1 flex">
        <select
          className="control w-full appearance-none pr-10!"
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value as T)}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value} disabled={option.disabled}>
              {option.label}
            </option>
          ))}
        </select>
        <ChevronDown
          {...icon}
          aria-hidden
          className="pointer-events-none absolute top-2 right-3 text-secondary"
        />
      </span>
    </label>
  )
}
