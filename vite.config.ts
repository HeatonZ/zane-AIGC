import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import { mkdirSync, readFileSync } from "node:fs";
import path from "node:path";

// esbuild hands inputs larger than 1 MiB to its Go helper through a temp file,
// and on this Windows host the helper's own deletion of that file fails:
//
//   C:\...\Temp\esbuild-<hash>: Access is denied.
//
// The failure is inside the esbuild helper process, not in the file system: the
// leaked file is writable/deletable by Node and PowerShell immediately after the
// call, and relocating TEMP to F: does not help for esbuild 0.25.12 (measured:
// 4/4 attempts failed on C:, F:\temp and .local/tmp alike). `vite build` passes
// each rendered chunk to esbuild for minification, so any chunk over 1 MiB breaks
// the build. The durable fix is to keep every rendered chunk below that threshold
// by splitting the React runtime into its own vendor chunk; no system-level
// security or antivirus policy is changed.
const projectTemp = path.join(process.cwd(), ".local", "tmp");
try {
  mkdirSync(projectTemp, { recursive: true });
  process.env.TEMP = projectTemp;
  process.env.TMP = projectTemp;
} catch {
  // Fall back to the system default rather than failing the build.
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiProxyTarget = env.VITE_API_PROXY_TARGET ?? `http://127.0.0.1:${env.API_PORT ?? "8798"}`;
  const workbenchRelease = env.VITE_WORKBENCH_RELEASE?.trim() || env.ZANE_RELEASE_ID?.trim() || "unversioned";
  // UI 版本号直接读 package.json，避免侧边栏手写版本和发布版本脱节。
  const packageVersion = JSON.parse(readFileSync(path.resolve(process.cwd(), "package.json"), "utf8")).version as string;

  return {
    plugins: [react()],
    define: { __WORKBENCH_RELEASE__: JSON.stringify(workbenchRelease), __APP_VERSION__: JSON.stringify(packageVersion) },
    build: {
      outDir: env.DIST_DIR ?? "dist",
      rollupOptions: {
        output: {
          // Keep the rendered entry chunk below esbuild's 1 MiB temp-file threshold.
          manualChunks(id) {
            if (id.includes("node_modules") && /[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return "react-vendor";
          },
        },
      },
    },
    server: {
      host: env.VITE_DEV_HOST ?? "127.0.0.1",
      port: Number(env.VITE_DEV_PORT ?? 5174),
      proxy: {
        "/api": apiProxyTarget,
      },
    },
  };
});
