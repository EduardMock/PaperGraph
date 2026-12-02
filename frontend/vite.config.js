import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The build lands inside the Python package, which serves it as static files.
export default defineConfig({
  plugins: [react()],
  base: "./",
  build: { outDir: "../src/papergraph/web", emptyOutDir: true, assetsDir: "assets", chunkSizeWarningLimit: 900 },
  server: { proxy: { "/api": "http://127.0.0.1:8770" } },
});
