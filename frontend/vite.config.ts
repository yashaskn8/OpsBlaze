import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/v1": "http://127.0.0.1:8000" } },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/oidc-client-ts")) return "vendor-oidc";
          if (id.includes("node_modules/react")) return "vendor-react";
        },
      },
    },
  },
});
