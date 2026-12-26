import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

const requiredFiles = [
	"package.json",
	"wxt.config.ts",
	"README.md",
	"entrypoints/background/index.ts",
	"entrypoints/options/index.html",
	"entrypoints/options/index.ts",
	"entrypoints/permission/index.html",
	"entrypoints/permission/index.ts",
	"entrypoints/capture.ts",
	"public/icon/16.png",
	"public/icon/19.png",
	"public/icon/32.png",
	"public/icon/38.png",
	"public/icon/48.png",
	"public/icon/96.png",
	"public/icon/128.png",
];

const missing = requiredFiles.filter(
	(file) => !existsSync(resolve(process.cwd(), file)),
);
if (missing.length > 0) {
	console.error("Smoke check failed. Missing files:");
	for (const file of missing) console.error(`- ${file}`);
	process.exit(1);
}

const manifestPath = resolve(process.cwd(), ".output/chrome-mv3/manifest.json");
if (!existsSync(manifestPath)) {
	console.error(
		"Smoke check failed: .output/chrome-mv3/manifest.json not found. Run `pnpm build` first.",
	);
	process.exit(1);
}

const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
if (manifest.manifest_version !== 3) {
	console.error("Expected manifest_version 3");
	process.exit(1);
}
if (manifest.name !== "RoleQuarry for Chrome") {
	console.error(`Unexpected manifest name: ${manifest.name}`);
	process.exit(1);
}
if (manifest.action?.default_popup) {
	console.error(
		"Production manifest must not define action.default_popup (one-click save).",
	);
	process.exit(1);
}
if (manifest.content_scripts && manifest.content_scripts.length > 0) {
	console.error("Production manifest must not define always-on content_scripts.");
	process.exit(1);
}
if (manifest.host_permissions && manifest.host_permissions.length > 0) {
	console.error(
		"Production manifest must use optional_host_permissions instead of install-time host_permissions.",
	);
	process.exit(1);
}
const expectedPerms = ["activeTab", "contextMenus", "scripting", "storage"];
const actualPerms = [...(manifest.permissions ?? [])].sort();
if (JSON.stringify(actualPerms) !== JSON.stringify(expectedPerms)) {
	console.error(
		`Unexpected permissions: ${JSON.stringify(actualPerms)} (expected ${JSON.stringify(expectedPerms)})`,
	);
	process.exit(1);
}
for (const [size, iconRel] of Object.entries(manifest.icons ?? {})) {
	const fullIconPath = resolve(process.cwd(), ".output/chrome-mv3", iconRel);
	if (!existsSync(fullIconPath)) {
		console.error(`Missing built icon for size ${size}: ${fullIconPath}`);
		process.exit(1);
	}
}
if (!existsSync(resolve(process.cwd(), ".output/chrome-mv3/capture.js"))) {
	console.error("Missing on-demand capture.js script in build output.");
	process.exit(1);
}
if (!existsSync(resolve(process.cwd(), ".output/chrome-mv3/permission.html"))) {
	console.error("Missing trusted permission.html page in build output.");
	process.exit(1);
}
const prodBgJs = readFileSync(
	resolve(process.cwd(), ".output/chrome-mv3/background.js"),
	"utf8",
);
if (prodBgJs.includes("__RQ_E2E_CONTROLLER__")) {
	console.error("Production background.js must not include E2E test hooks.");
	process.exit(1);
}

console.log("Smoke check passed.");
