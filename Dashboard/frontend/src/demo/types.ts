export interface SourceLine {
  author: string
  timestamp: string
  text: string
}

export interface Employee {
  name: string
  role: string
  organisation: string
  warehouse: string
}

export interface ShiftData {
  events: SourceLine[]
  questions: SourceLine[]
  employees: Employee[]
}
