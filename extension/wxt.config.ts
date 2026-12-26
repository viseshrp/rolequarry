import { defineConfig } from "wxt";
import { version } from "./package.json";

const manifestVersion = process.env.RELEASE_VERSION ?? version;
const icons = {
	16: "icon/16.png",
	19: "icon/19.png",
	32: "icon/32.png",
	38: "icon/38.png",
	48: "icon/48.png",
	96: "icon/96.png",
	128: "icon/128.png",
};

export default defineConfig({
	entrypointsDir: "entrypoints",
	outDirTemplate: "{{browser}}-mv{{manifestVersion}}{{modeSuffix}}",
	vite: () => ({
		build: {
			sourcemap: false,
		},
	}),
	manifest: {
		version: manifestVersion,
		name: "RoleQuarry for Chrome",
		description:
			"Save complete job postings from Chrome directly to your self-hosted RoleQuarry hub.",
		homepage_url: "https://github.com/viseshrp/rolequarry",
		minimum_chrome_version: "120",
		permissions: ["activeTab", "scripting", "contextMenus", "storage"],
		optional_host_permissions: [
			"https://*/*",
			"http://127.0.0.1/*",
			"http://localhost/*",
		],
		action: {
			default_title: "RoleQuarry for Chrome — Click to save this job",
			default_icon: icons,
		},
		options_ui: {
			page: "options.html",
			open_in_tab: true,
		},
		icons,
	},
});
