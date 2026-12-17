import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: '/minutestrace/',
  plugins: [vue()],
  server: {
    proxy: {
      '/minutestrace/api': {
        // The name deliberately avoids the MINUTESTRACE_ prefix: the
        // backend rejects environment variables it does not know, and
        // this one belongs to the dev server, not to the API.
        target: process.env.API_PROXY_TARGET || 'http://127.0.0.1:8000',
        rewrite: path => path.replace(/^\/minutestrace\/api/, ''),
      },
    },
  },
})
