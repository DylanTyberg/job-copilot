import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // Local development talks to the deployed API. Sign-in works because
    // http://localhost:5173/auth/callback is registered on the Cognito client.
    proxy: {
      '/api': { target: 'https://jobs.htytun.com', changeOrigin: true },
    },
  },
})
