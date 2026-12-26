import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';

// The built SPA is served by server.py from /opt/dashboard-dist/ (image-baked)
// at the URL prefix /next/ during the migration. `base` makes asset URLs match.
//
// During `yarn dev`, Vite serves on port 5173 and proxies API/health/metrics
// to the running server.py on 6080. Use `dev` for local iteration only —
// production traffic always goes through server.py + the OAuth2 ingress.
export default defineConfig({
  plugins: [preact()],
  base: '/next/',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        manualChunks: undefined,
      },
    },
  },
  // Dep pre-bundling (`yarn dev` only) must target what the build targets:
  // @novnc/novnc 1.7.0 uses top-level await (core/util/browser.js), which
  // esbuild refuses for Vite's es2020/safari14 default, and the failed
  // pre-bundle takes the whole dev server down (#1113).
  optimizeDeps: {
    esbuildOptions: { target: 'es2022' },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': 'http://localhost:6080',
      '/health': 'http://localhost:6080',
      '/metrics': 'http://localhost:6080',
      '/oauth': 'http://localhost:6080',
      // websockify, for the touch VNC viewer (#1113). KC_VNC_WS_TARGET points
      // it at another websockify (e.g. one on the agent display) for testing.
      '/websockify': {
        target: process.env.KC_VNC_WS_TARGET || 'ws://localhost:6081',
        ws: true,
      },
    },
  },
});
