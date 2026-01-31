import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  plugins: [vue()],
  server: {
    proxy: {
      "/api": process.env.VITE_API_BASE || "http://localhost",
      "/ws": {
        target: (process.env.VITE_API_BASE || "http://localhost").replace(/^http/, "ws"),
        ws: true,
      },
    },
  },
});
