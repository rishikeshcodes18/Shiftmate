import { readFileSync } from 'node:fs'
import { join, resolve, sep } from 'node:path'
import type { Plugin } from 'vite'

import type { Employee, ShiftData, SourceLine } from '../src/demo/types'

const VIRTUAL_ID = 'virtual:shift-data'
const RESOLVED_ID = '\0' + VIRTUAL_ID

// The only files in data/ the frontend is allowed to read. Add nothing here
// without checking golden rule 2 in CLAUDE.md.
const EVENTS_FILE = 'shift_events.ndjson'
const QUESTIONS_FILE = 'employee_questions.ndjson'
const SEED_FILE = 'seed.sql'

function parseNdjson(text: string): SourceLine[] {
  return text
    .split(/\r?\n/)
    .filter((line) => line.trim() !== '')
    .map((line) => {
      const { author, timestamp, text } = JSON.parse(line) as SourceLine
      return { author, timestamp, text }
    })
}

function parseEmployees(sql: string): Employee[] {
  const row =
    /INSERT INTO employees VALUES \(\d+, '([^']*)', '([^']*)', '([^']*)', '([^']*)'/g
  return Array.from(sql.matchAll(row), ([, name, role, organisation, warehouse]) => ({
    name,
    role,
    organisation,
    warehouse,
  }))
}

/** Serves events, questions and employees to the page as one virtual module. */
export function shiftData(dataDir: string): Plugin {
  return {
    name: 'shiftmate-shift-data',
    resolveId(source) {
      return source === VIRTUAL_ID ? RESOLVED_ID : undefined
    },
    load(id) {
      if (id !== RESOLVED_ID) return undefined
      const read = (file: string) => {
        const path = join(dataDir, file)
        this.addWatchFile(path)
        return readFileSync(path, 'utf-8')
      }
      const data: ShiftData = {
        events: parseNdjson(read(EVENTS_FILE)),
        questions: parseNdjson(read(QUESTIONS_FILE)),
        employees: parseEmployees(read(SEED_FILE)),
      }
      const known = new Set(data.employees.map((employee) => employee.name))
      const unknown = [...data.events, ...data.questions].find((item) => !known.has(item.author))
      if (unknown) this.error(`No employee row in ${SEED_FILE} for author ${unknown.author}`)
      return `export default ${JSON.stringify(data)}`
    },
  }
}

const BLOCKED_NAME = /answer[_-]?key/i
const BLOCKED_CONTENT = /answer_key|expected_answer|expected_action/i

/**
 * Fails the dev server or the build if anything tries to pull the D7 answer key
 * into the page, by file name, by source reference or in the emitted bundle.
 */
export function answerKeyGuard(root: string): Plugin {
  const sourceDir = resolve(root, 'src') + sep
  const message = 'The answer key must never reach the frontend (CLAUDE.md golden rule 2)'
  return {
    name: 'shiftmate-answer-key-guard',
    enforce: 'pre',
    resolveId(source) {
      if (BLOCKED_NAME.test(source)) this.error(`${message}: import of "${source}"`)
      return undefined
    },
    load(id) {
      if (BLOCKED_NAME.test(id)) this.error(`${message}: load of "${id}"`)
      return undefined
    },
    transform(code, id) {
      if (resolve(id).startsWith(sourceDir) && BLOCKED_CONTENT.test(code)) {
        this.error(`${message}: reference in ${id}`)
      }
      return undefined
    },
    generateBundle(_options, bundle) {
      for (const output of Object.values(bundle)) {
        const names =
          output.type === 'chunk'
            ? [output.fileName, ...output.moduleIds]
            : [output.fileName, ...output.originalFileNames]
        const body = output.type === 'chunk' ? output.code : output.source
        if (
          names.some((name) => BLOCKED_NAME.test(name)) ||
          (typeof body === 'string' && BLOCKED_CONTENT.test(body))
        ) {
          this.error(`${message}: found in output ${output.fileName}`)
        }
      }
    },
  }
}
