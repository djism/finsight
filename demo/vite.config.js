import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Served from https://djism.github.io/finsight/
export default defineConfig({
  plugins: [react()],
  base: process.env.DEMO_BASE ?? '/finsight/',
})
