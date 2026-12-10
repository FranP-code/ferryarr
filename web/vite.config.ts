import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app is served by FastAPI, possibly under FERRYARR_URL_BASE. Assets use relative URLs and the
// server injects <base href> into index.html, so one build works under any base path.
export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: process.env.FERRYARR_DEV_API ?? "http://127.0.0.1:8484", changeOrigin: true },
      "/healthz": { target: process.env.FERRYARR_DEV_API ?? "http://127.0.0.1:8484" },
    },
  },
  build: { outDir: "dist", emptyOutDir: true, sourcemap: false },
});
