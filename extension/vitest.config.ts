/** Vitest configuration for unit and integration tests. */
import { defineConfig } from "vitest/config";

export default defineConfig({
	test: {
		include: ["tests/**/*.test.ts"],
		environment: "jsdom",
		coverage: {
			provider: "v8",
			reporter: ["text", "html", "lcov"],
			reportsDirectory: "coverage",
			thresholds: {
				statements: 90,
				branches: 90,
				functions: 90,
				lines: 90,
			},
			include: ["entrypoints/**/*.ts"],
			exclude: [
				"**/*.d.ts",
				"tests/**/*.ts",
				// Thin WXT bootstrap wrappers whose runtime hooks are exercised in Playwright E2E.
				"entrypoints/background/index.ts",
				"entrypoints/options/index.ts",
				"entrypoints/permission/index.ts",
				"entrypoints/capture.ts",
			],
		},
	},
});
