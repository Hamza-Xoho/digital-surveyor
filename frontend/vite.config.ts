import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import { tanstackRouter } from "@tanstack/router-plugin/vite"
import react from "@vitejs/plugin-react-swc"
import { defineConfig } from "vite"

// https://vitejs.dev/config/
export default defineConfig({
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    proxy: {
      // SSE streaming endpoint — needs long timeout and no buffering
      "/api/v1/trace/ai-insights/stream": {
        target: "http://backend:8000",
        changeOrigin: true,
        timeout: 600000,
        proxyTimeout: 600000,
        headers: { "X-Accel-Buffering": "no" },
      },
      "/api": {
        target: "http://backend:8000",
        changeOrigin: true,
      },
    },
  },
  plugins: [
    tanstackRouter({
      target: "react",
      autoCodeSplitting: true,
    }),
    react(),
    tailwindcss(),
  ],
})
