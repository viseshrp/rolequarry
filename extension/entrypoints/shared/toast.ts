/**
 * Compact, nonblocking Shadow DOM status surface rendered inside the active page.
 *
 * Uses popover="manual" where natively supported (with fixed fallback positioning),
 * ariaNotify() / role="status" live region, keyboard focusable dismiss/action controls,
 * dark mode support, and zoom-safe typography. Never auto-switches tabs.
 */

import type { BadgeState } from "./contract";

export const TOAST_HOST_ID = "rolequarry-chrome-status-host";

export interface ToastAction {
	id:
		| "open_hub"
		| "open_direct_link"
		| "open_options"
		| "cancel_batch"
		| "open_permission_prompt";
	label: string;
	href?: string;
	token?: string;
}

export interface ToastState {
	status: BadgeState;
	headline: string;
	detail?: string;
	progressText?: string;
	actions?: ToastAction[];
	jobKey?: string;
	persistent?: boolean;
}

const STYLES = `
:host { all: initial; }
.rq-toast {
	position: fixed;
	inset: auto 16px 16px auto;
	z-index: 2147483646;
	margin: 0;
	padding: 12px 14px;
	max-width: min(360px, calc(100vw - 32px));
	min-width: 240px;
	border-radius: 12px;
	border: 1px solid var(--rq-border);
	background: var(--rq-bg);
	color: var(--rq-fg);
	box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22);
	font: 14px/1.45 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
	overflow-wrap: anywhere;
	--rq-bg: #ffffff;
	--rq-fg: #172d31;
	--rq-muted: #516568;
	--rq-border: #b8c6c3;
	--rq-accent: #00695f;
	--rq-accent-fg: #ffffff;
	--rq-badge-bg: #e6f2ee;
	--rq-badge-fg: #0b5248;
}
@media (prefers-color-scheme: dark) {
	.rq-toast {
		--rq-bg: #152226;
		--rq-fg: #e7f2f0;
		--rq-muted: #a4bcbe;
		--rq-border: #2f494f;
		--rq-accent: #22a898;
		--rq-accent-fg: #081c1a;
		--rq-badge-bg: #1a3d3b;
		--rq-badge-fg: #8ce5d9;
	}
}
.rq-toast[data-tone="warn"] {
	--rq-badge-bg: #fff3dc;
	--rq-badge-fg: #7c4400;
}
.rq-toast[data-tone="bad"] {
	--rq-badge-bg: #fdecec;
	--rq-badge-fg: #8c1d18;
}
@media (prefers-color-scheme: dark) {
	.rq-toast[data-tone="warn"] { --rq-badge-bg: #3e2c11; --rq-badge-fg: #f8ca82; }
	.rq-toast[data-tone="bad"] { --rq-badge-bg: #421a1d; --rq-badge-fg: #f7a7ac; }
}
.rq-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.rq-pill {
	display: inline-block;
	padding: 2px 8px;
	border-radius: 999px;
	font-weight: 650;
	font-size: 12px;
	background: var(--rq-badge-bg);
	color: var(--rq-badge-fg);
}
.rq-title { font-weight: 650; margin: 6px 0 2px; font-size: 14px; }
.rq-detail { margin: 2px 0 0; color: var(--rq-muted); font-size: 13px; }
.rq-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.rq-btn, .rq-link {
	font: inherit;
	font-size: 13px;
	font-weight: 600;
	padding: 6px 10px;
	border-radius: 7px;
	border: 1px solid var(--rq-border);
	background: transparent;
	color: var(--rq-fg);
	cursor: pointer;
	text-decoration: none;
	min-height: 32px;
	display: inline-flex;
	align-items: center;
}
.rq-link.primary, .rq-btn.primary {
	background: var(--rq-accent);
	color: var(--rq-accent-fg);
	border-color: var(--rq-accent);
}
.rq-close {
	font: inherit;
	font-size: 13px;
	padding: 2px 7px;
	border: 1px solid var(--rq-border);
	border-radius: 6px;
	background: transparent;
	color: var(--rq-muted);
	cursor: pointer;
}
.rq-btn:focus-visible, .rq-link:focus-visible, .rq-close:focus-visible {
	outline: 3px solid var(--rq-accent);
	outline-offset: 2px;
}
`;

export function statusLabel(status: BadgeState): { label: string; tone: "ok" | "warn" | "bad" } {
	switch (status) {
		case "saving":
			return { label: "Saving", tone: "warn" };
		case "saved":
			return { label: "Saved", tone: "ok" };
		case "updated":
			return { label: "Updated", tone: "ok" };
		case "already_saved":
			return { label: "Already saved", tone: "ok" };
		case "incomplete":
			return { label: "Incomplete", tone: "warn" };
		case "no_job":
			return { label: "No job found", tone: "warn" };
		case "unconfirmed":
			return { label: "Unconfirmed", tone: "warn" };
		case "connection_failed":
			return { label: "Connection failed", tone: "bad" };
		default:
			return { label: "RoleQuarry", tone: "ok" };
	}
}

export function clearPageToast(doc: Document = document): void {
	const existing = doc.getElementById(TOAST_HOST_ID);
	if (existing) {
		existing.remove();
	}
}

export function renderPageToast(
	state: ToastState,
	onAction: (action: ToastAction) => void,
	doc: Document = document,
): HTMLElement {
	clearPageToast(doc);
	const host = doc.createElement("div");
	host.id = TOAST_HOST_ID;
	if (state.jobKey) {
		host.dataset.jobKey = state.jobKey;
	}
	const shadow = host.attachShadow({ mode: "open" });

	const style = doc.createElement("style");
	style.textContent = STYLES;
	shadow.append(style);

	const { label, tone } = statusLabel(state.status);
	const box = doc.createElement("section");
	box.className = "rq-toast";
	box.dataset.tone = tone;
	box.setAttribute("role", "region");
	box.setAttribute("aria-label", "RoleQuarry capture status");
	if (typeof HTMLElement !== "undefined" && "popover" in HTMLElement.prototype) {
		box.setAttribute("popover", "manual");
	}

	const head = doc.createElement("div");
	head.className = "rq-head";
	const pill = doc.createElement("span");
	pill.className = "rq-pill";
	pill.textContent = label;

	const closeBtn = doc.createElement("button");
	closeBtn.type = "button";
	closeBtn.className = "rq-close";
	closeBtn.textContent = "Dismiss";
	closeBtn.setAttribute("aria-label", "Dismiss RoleQuarry status");
	closeBtn.addEventListener("click", () => {
		clearPageToast(doc);
	});
	head.append(pill, closeBtn);

	const live = doc.createElement("div");
	live.setAttribute("role", "status");
	live.setAttribute("aria-live", "polite");

	const title = doc.createElement("div");
	title.className = "rq-title";
	title.textContent = state.headline;
	live.append(title);

	if (state.progressText) {
		const progress = doc.createElement("div");
		progress.className = "rq-detail";
		progress.textContent = state.progressText;
		live.append(progress);
	}
	if (state.detail) {
		const detail = doc.createElement("div");
		detail.className = "rq-detail";
		detail.textContent = state.detail;
		live.append(detail);
	}

	box.append(head, live);

	if (state.actions && state.actions.length > 0) {
		const row = doc.createElement("div");
		row.className = "rq-actions";
		for (const action of state.actions) {
			if (
				(action.id === "open_hub" || action.id === "open_direct_link") &&
				action.href
			) {
				const link = doc.createElement("a");
				link.className =
					action.id === "open_hub" ? "rq-link primary" : "rq-link";
				link.href = action.href;
				link.target = "_blank";
				link.rel = "noopener noreferrer";
				link.textContent = action.label;
				row.append(link);
			} else {
				const btn = doc.createElement("button");
				btn.type = "button";
				btn.className =
					action.id === "open_permission_prompt" || action.id === "open_options"
						? "rq-btn primary"
						: "rq-btn";
				btn.textContent = action.label;
				btn.addEventListener("click", () => onAction(action));
				row.append(btn);
			}
		}
		box.append(row);
	}

	shadow.append(box);
	(doc.body ?? doc.documentElement).append(host);

	if (typeof (box as HTMLElement & { showPopover?: () => void }).showPopover === "function") {
		try {
			(box as HTMLElement & { showPopover: () => void }).showPopover();
		} catch {
			// Fallback to fixed positioning already defined in CSS.
		}
	}

	const announce = `${label}: ${state.headline}${state.actions?.length ? ". Actions available." : ""}`;
	const docWithNotify = doc as Document & { ariaNotify?: (msg: string) => void };
	if (typeof docWithNotify.ariaNotify === "function") {
		try {
			docWithNotify.ariaNotify(announce);
		} catch {
			// Live region fallback handles announcement.
		}
	}

	if (!state.persistent && state.status !== "saving" && state.status !== "connection_failed" && state.status !== "unconfirmed") {
		let timer = setTimeout(() => {
			if (!box.matches(":focus-within")) {
				clearPageToast(doc);
			}
		}, 9000);
		box.addEventListener("focusin", () => clearTimeout(timer));
		box.addEventListener("focusout", () => {
			timer = setTimeout(() => {
				if (!box.matches(":focus-within")) {
					clearPageToast(doc);
				}
			}, 4000);
		});
	}

	return host;
}
