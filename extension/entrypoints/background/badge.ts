/** Per-tab toolbar badge text, color, and accessible title management. */

import type { BadgeState } from "../shared/contract";

interface BadgeVisual {
	text: string;
	color: string;
	titlePrefix: string;
}

const VISUALS: Record<BadgeState, BadgeVisual> = {
	idle: {
		text: "",
		color: "#00695F",
		titlePrefix: "RoleQuarry for Chrome — Click to save this job",
	},
	saving: {
		text: "...",
		color: "#B45309",
		titlePrefix: "Saving to RoleQuarry",
	},
	saved: {
		text: "OK",
		color: "#0F766E",
		titlePrefix: "Saved to RoleQuarry",
	},
	updated: {
		text: "UPD",
		color: "#047857",
		titlePrefix: "Updated in RoleQuarry",
	},
	already_saved: {
		text: "DUP",
		color: "#1D4ED8",
		titlePrefix: "Already saved in RoleQuarry",
	},
	incomplete: {
		text: "INC",
		color: "#B45309",
		titlePrefix: "Incomplete job posting",
	},
	no_job: {
		text: "?",
		color: "#475569",
		titlePrefix: "No job found on this page",
	},
	connection_failed: {
		text: "ERR",
		color: "#B91C1C",
		titlePrefix: "Connection failed",
	},
	unconfirmed: {
		text: "UNC",
		color: "#9A3412",
		titlePrefix: "Unconfirmed save — check RoleQuarry before retrying",
	},
};

export async function setTabBadge(
	tabId: number,
	state: BadgeState,
	detail?: string,
): Promise<void> {
	const visual = VISUALS[state];
	const title = detail ? `${visual.titlePrefix}: ${detail}` : visual.titlePrefix;
	await chrome.action.setBadgeText({ tabId, text: visual.text });
	if (visual.text && typeof chrome.action.setBadgeBackgroundColor === "function") {
		await chrome.action.setBadgeBackgroundColor({ tabId, color: visual.color });
	}
	if (visual.text && typeof chrome.action.setBadgeTextColor === "function") {
		await chrome.action.setBadgeTextColor({ tabId, color: "#FFFFFF" });
	}
	await chrome.action.setTitle({ tabId, title });
}

export async function clearTabBadge(tabId: number): Promise<void> {
	await setTabBadge(tabId, "idle");
}
