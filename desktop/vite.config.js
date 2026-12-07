import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

// Tauri expects a fixed port in development and the build in dist/.
// `npm run build:web` (mode "web") builds the same UI into ../quark/web_ui/ for `quark web`,
// with stable file names so a rebuild only changes the files whose content changed.
export default defineConfig(({ mode }) => ({
  plugins: [svelte()],
  clearScreen: false,
  server: { port: 1420, strictPort: true },
  build:
    mode === "web"
      ? {
          target: "es2022",
          outDir: "../quark/web_ui",
          emptyOutDir: true,
          chunkSizeWarningLimit: 1200,
          rollupOptions: {
            output: {
              entryFileNames: "assets/[name].js",
              chunkFileNames: "assets/[name].js",
              assetFileNames: "assets/[name][extname]",
            },
          },
        }
      : { target: "es2022", outDir: "dist", chunkSizeWarningLimit: 1200 },
}));
