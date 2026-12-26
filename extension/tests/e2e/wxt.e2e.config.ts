import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "wxt";
import baseConfig from "../../wxt.config";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");

/**
 * E2E-only WXT build config (Fix 2).
 *
 * Uses the exact production entrypoints and CaptureController implementation,
 * exposing ONLY the real event-boundary controller instance in the E2E service
 * worker (so Playwright drives production `handleActionClick` / `handleSaveAll`
 * directly with ZERO duplicated test save engine) and granting loopback-only
 * `http://127.0.0.1/*` (leaving `http://localhost/*` ungranted to exercise the
 * real optional-permission prompt UI). Never used for `pnpm build` or releases.
 */
export default defineConfig({
	...baseConfig,
	root,
	outDirTemplate: "{{browser}}-mv{{manifestVersion}}-e2e",
	vite: () => ({
		build: {
			sourcemap: false,
		},
		plugins: [
			{
				name: "rq-e2e-event-boundary-hook",
				transform(code, id) {
					if (id.endsWith("entrypoints/background/index.ts")) {
						return code.replace(
							"const controller = new CaptureController();",
							"const controller = new CaptureController({ pacingMs: 0 });\nglobalThis.__RQ_E2E_CONTROLLER__ = controller;",
						);
					}
					return null;
				},
			},
		],
	}),
	manifest: {
		...baseConfig.manifest,
		host_permissions: ["http://127.0.0.1/*"],
	},
});
