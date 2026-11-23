import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 前端开发服务器；/api 代理到本地 FastAPI（Backend/pc 的鹏程后端），
// 后端未启动时前端各 API 调用自动降级为本地 mock，不影响演示。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
  },
});
