import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发期把 /api 与 /ui-assets 反代到现有 FastAPI（127.0.0.1:8013），
// 这样前端工程不必自带一套后端，也不用跨域。
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5174,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8013', changeOrigin: true },
      '/ui-assets': { target: 'http://127.0.0.1:8013', changeOrigin: true },
    },
  },
})
