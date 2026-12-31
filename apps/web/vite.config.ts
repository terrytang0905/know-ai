import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const gatewayTarget = process.env.VITE_GATEWAY_URL || "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/healthz": {
        target: gatewayTarget,
        changeOrigin: true,
      },
      "/v1": {
        target: gatewayTarget,
        changeOrigin: true,
      },
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
    proxy: {
      "/healthz": {
        target: gatewayTarget,
        changeOrigin: true,
      },
      "/v1": {
        target: gatewayTarget,
        changeOrigin: true,
      },
    },
  },
});
