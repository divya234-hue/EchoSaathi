import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // host: true so your phone can reach the dev server over the LAN
    host: true,
    port: 5173,
    proxy: {
      "/ws": { target: "ws://localhost:8080", ws: true },
      // Keep the Host header: the server compares it with Origin.
      "/api": { target: "http://localhost:8080", changeOrigin: false },
    },
  },
  build: { outDir: "dist" },
  test: { environment: "happy-dom", restoreMocks: true, unstubGlobals: true },
});
