import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': { target: process.env.SHIFTLENS_API_TARGET ?? 'http://127.0.0.1:8000' },
    },
  },
  build: {
    rollupOptions: { output: { manualChunks(id) {
      if (/[\\/]node_modules[\\/](echarts|zrender)[\\/]/.test(id)) return 'charts'
    } } },
  },
  test: { include: ['src/**/*.test.ts'] },
})
