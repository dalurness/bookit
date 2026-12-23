import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { VitePWA } from "vite-plugin-pwa";

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    VitePWA({
      registerType: "autoUpdate",
      includeAssets: ["icon.svg", "apple-touch-icon.png"],
      manifest: {
        name: "Bookit",
        short_name: "Bookit",
        description: "Articles, narrated.",
        theme_color: "#0c0a09",
        background_color: "#0c0a09",
        display: "standalone",
        start_url: "/",
        icons: [
          { src: "icon-192.png", sizes: "192x192", type: "image/png" },
          { src: "icon-512.png", sizes: "512x512", type: "image/png" },
          { src: "icon-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
        ],
      },
      workbox: {
        navigateFallbackDenylist: [/^\/api\//],
        // Audio and covers come from the downloads on this device when they are
        // there (src/downloads.ts puts them there; nothing is added here).
        // Everything else under /api goes to the network.
        runtimeCaching: [
          {
            urlPattern: ({ url, sameOrigin }) => sameOrigin && !url.search && /^\/api\/articles\/[^/]+\/(audio|cover)$/.test(url.pathname),
            handler: "CacheFirst",
            options: {
              cacheName: "bookit-downloads",
              rangeRequests: true, // players seek with Range requests
              plugins: [{ cacheWillUpdate: async () => null }],
            },
          },
        ],
      },
    }),
  ],
  server: {
    proxy: { "/api": "http://localhost:8000" },
  },
});
