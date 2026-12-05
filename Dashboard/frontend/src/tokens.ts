/**
 * Design tokens. These are the unslop default values from docs/ui-rules.md: the
 * Android app tokens have not been shared yet. When they are, they win and go here.
 *
 * Design rules: the unslop skill by Damir Sokolovsky (@heydamir),
 * github.com/heydamir/unslop, CC BY 4.0.
 */
export const color = {
  sidebar: '#0f0f10',
  page: '#141415',
  card: '#19191b',
  raised: '#232325',
  textPrimary: '#ededed',
  textSecondary: '#a1a1a6',
  /** Not for text on `raised`: below 4.5:1 there. */
  textTertiary: '#85858b',
  hairline: 'rgb(237 237 237 / 0.08)',
  accent: '#f0a23a',
  onAccent: '#141415',
  positive: '#4cc38a',
  negative: '#e5484d',
} as const

export const radius = {
  /** Smallest inner radius: blocks nested inside a card. */
  inner: '4px',
  /** Rows, inputs and buttons. */
  control: '8px',
  card: '12px',
  panel: '16px',
  /** Panel that holds cards at an 8px inset: 20 = 12 + 8. */
  well: '20px',
} as const

export const font = {
  sans: "'Geist Variable', system-ui, sans-serif",
  mono: "'Geist Mono Variable', ui-monospace, monospace",
} as const

export const motion = {
  ease: 'cubic-bezier(0.22, 1, 0.36, 1)',
  press: '140ms',
} as const

export const icon = { size: 16, strokeWidth: 1.5 } as const

const kebab = (name: string) => name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)

/** Publishes the tokens as the CSS variables that index.css maps into Tailwind. */
export function applyTokens(element: HTMLElement) {
  const groups = { color, radius, font, motion }
  for (const [group, values] of Object.entries(groups)) {
    for (const [name, value] of Object.entries(values)) {
      element.style.setProperty(`--sm-${group}-${kebab(name)}`, value)
    }
  }
}
