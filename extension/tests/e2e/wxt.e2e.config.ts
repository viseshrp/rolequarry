import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "wxt";
import baseConfig from "../../wxt.config";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");

/**
 * E2E-only WXT build config.
 *
 * Uses the exact production entrypoints and source code, adding loopback-only
 * host permission strictly for automated Chromium E2E runs where no human can
 * click Chrome's native optional-permission modal dialog. Never used for
 * `pnpm build` or `pnpm package` / release ZIPs.
 */
export default defineConfig({
	...baseConfig,
	root,
	outDirTemplate: "{{browser}}-mv{{manifestVersion}}-e2e",
	manifest: {
		...baseConfig.manifest,
		host_permissions: ["http://127.0.0.1/*"],
	},
});
