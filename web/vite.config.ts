import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: { manualChunks: { zrender: ["zrender/lib/zrender"] } },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 4173,
    strictPort: true,
    proxy: { "/api": process.env.PREFLIGHT_API_ORIGIN || "http://127.0.0.1:8000" },
  },
});
