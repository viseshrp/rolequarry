/**
 * Extension-owned host permission prompt controller (Fixes 4 & 7).
 *
 * Calls chrome.permissions.request() synchronously inside the Grant button click
 * handler (zero preceding awaits!) so Chrome always honors the user gesture, then
 * reports the validated decision back to the active background operation.
 */

import type {
	PendingPermissionView,
	PermissionDecision,
} from "../shared/contract";

export interface PermissionPageDeps {
	getToken?: () => string;
	sendMessage?: (msg: Record<string, unknown>) => Promise<unknown>;
	requestPermission?: (originPattern: string) => Promise<boolean>;
	closeWindow?: () => void;
}

function defaultGetToken(doc: Document): string {
	try {
		const href = doc.defaultView?.location?.href ?? "";
		return new URL(href).searchParams.get("token")?.trim() ?? "";
	} catch {
		return "";
	}
}

function defaultSendMessage(msg: Record<string, unknown>): Promise<unknown> {
	return chrome.runtime.sendMessage(msg);
}

function defaultRequestPermission(originPattern: string): Promise<boolean> {
	if (typeof chrome?.permissions?.request !== "function") {
		return Promise.resolve(false);
	}
	return chrome.permissions.request({ origins: [originPattern] });
}

export function initPermissionPage(
	doc: Document,
	deps: PermissionPageDeps = {},
): { load: () => Promise<void> } {
	const requestCard = doc.getElementById("request-card") as HTMLElement;
	const expiredCard = doc.getElementById("expired-card") as HTMLElement;
	const expiredDetail = doc.getElementById("expired-detail") as HTMLElement;
	const reasonEl = doc.getElementById("perm-reason") as HTMLElement;
	const hostEl = doc.getElementById("perm-host") as HTMLElement;
	const originEl = doc.getElementById("perm-origin") as HTMLElement;
	const sourceEl = doc.getElementById("perm-source") as HTMLElement;
	const jobRow = doc.getElementById("perm-job-row") as HTMLElement;
	const jobTitleEl = doc.getElementById("perm-job-title") as HTMLElement;
	const grantBtn = doc.getElementById("grant-btn") as HTMLButtonElement;
	const skipBtn = doc.getElementById("skip-btn") as HTMLButtonElement;
	const cancelBtn = doc.getElementById("cancel-btn") as HTMLButtonElement;
	const directLink = doc.getElementById("direct-link") as HTMLAnchorElement;
	const statusBox = doc.getElementById("status-box") as HTMLElement;
	const closeBtn = doc.getElementById("close-btn") as HTMLButtonElement;

	const sendMsg = deps.sendMessage ?? defaultSendMessage;
	const reqPerm = deps.requestPermission ?? defaultRequestPermission;
	const closeWin =
		deps.closeWindow ?? (() => doc.defaultView?.close?.());

	let currentReq: PendingPermissionView | null = null;
	let decided = false;

	function showStatus(tone: "ok" | "err" | "warn", text: string): void {
		statusBox.dataset.tone = tone;
		statusBox.textContent = text;
		statusBox.hidden = false;
	}

	function setButtonsDisabled(disabled: boolean): void {
		grantBtn.disabled = disabled;
		skipBtn.disabled = disabled;
		cancelBtn.disabled = disabled;
	}

	function showExpired(message?: string): void {
		requestCard.hidden = true;
		expiredCard.hidden = false;
		if (message) {
			expiredDetail.textContent = message;
		}
	}

	async function submitDecision(decision: PermissionDecision): Promise<void> {
		if (!currentReq || decided) return;
		decided = true;
		setButtonsDisabled(true);
		try {
			const reply = (await sendMsg({
				type: "RQ_PERMISSION_DECISION",
				token: currentReq.token,
				decision,
			})) as { ok?: boolean; expired?: boolean } | undefined;
			if (!reply?.ok) {
				showExpired(
					"The background save operation expired before your response arrived. Return to your job page and retry manually.",
				);
				return;
			}
			closeWin();
		} catch {
			showExpired(
				"Could not notify the background worker because it restarted. Return to your job page and retry manually.",
			);
		}
	}

	grantBtn.addEventListener("click", () => {
		const req = currentReq;
		if (!req || decided) return;
		if (Date.now() > req.expiresAt) {
			showExpired();
			return;
		}
		// CRITICAL: invoke chrome.permissions.request synchronously BEFORE any await!
		const permPromise = reqPerm(req.targetOrigin);
		setButtonsDisabled(true);
		showStatus("warn", `Waiting for browser permission approval for ${req.targetHost}…`);

		void permPromise
			.then(async (granted) => {
				if (granted) {
					showStatus("ok", `Access granted for ${req.targetHost}. Returning to your capture…`);
					await submitDecision("granted");
				} else {
					showStatus(
						"err",
						`Access to ${req.targetHost} was denied. Skipping items on this host.`,
					);
					await submitDecision("denied");
				}
			})
			.catch(async () => {
				showStatus(
					"err",
					`Could not request browser permission for ${req.targetHost}.`,
				);
				await submitDecision("denied");
			});
	});

	skipBtn.addEventListener("click", () => {
		void submitDecision("skipped");
	});

	cancelBtn.addEventListener("click", () => {
		void submitDecision("cancelled");
	});

	closeBtn.addEventListener("click", () => {
		closeWin();
	});

	async function load(): Promise<void> {
		const token = deps.getToken ? deps.getToken() : defaultGetToken(doc);
		if (!token) {
			showExpired("Missing permission request token. Return to your job tab and retry.");
			return;
		}
		try {
			const res = (await sendMsg({
				type: "RQ_GET_PERMISSION_REQUEST",
				token,
			})) as { ok?: boolean; request?: PendingPermissionView } | undefined;

			if (!res?.ok || !res.request) {
				showExpired();
				return;
			}
			const req = res.request;
			if (Date.now() > req.expiresAt) {
				showExpired();
				return;
			}
			currentReq = req;
			reasonEl.textContent = req.reason;
			hostEl.textContent = req.targetHost;
			originEl.textContent = req.targetOrigin;
			sourceEl.textContent = req.sourceHost || "Current tab";
			if (req.jobTitle) {
				jobTitleEl.textContent = req.jobTitle;
				jobRow.hidden = false;
			} else {
				jobRow.hidden = true;
			}
			if (req.kind === "iframe_capture") {
				skipBtn.hidden = true;
				if (req.targetUrl) {
					directLink.href = req.targetUrl;
					directLink.hidden = false;
				}
			} else {
				skipBtn.hidden = false;
				directLink.hidden = true;
			}
			expiredCard.hidden = true;
			requestCard.hidden = false;
		} catch {
			showExpired();
		}
	}

	void load();
	return { load };
}
