import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'

import { answerKeyGuard, shiftData } from './build/shiftData.ts'

const root = fileURLToPath(new URL('.', import.meta.url))
const dataDir = fileURLToPath(new URL('../data/', import.meta.url))

export default defineConfig({
  root,
  publicDir: false,
  plugins: [answerKeyGuard(root), shiftData(dataDir), react(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    // The backend: `python -m uvicorn backend.api:app --port 8000`.
    proxy: { '/api': process.env.SHIFTMATE_API_URL ?? 'http://127.0.0.1:8000' },
    fs: {
      // data/ is deliberately outside the served folders: the three demo files
      // reach the page only through the shiftData plugin.
      strict: true,
      allow: [root],
      deny: ['.env', '.env.*', '*.{crt,pem}', '**/answer_key*'],
    },
  },
})
