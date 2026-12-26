/** Accessible Options page controller for RoleQuarry for Chrome. */

import { parseHubConfigUrl } from "../shared/contract";
import { type HubClientDeps, testHubConnection } from "../shared/hub_client";
import {
	forgetSettings,
	loadSettings,
	originsDiffer,
	removeObsoleteOriginPermission,
	saveSettings,
} from "../shared/storage";

export interface OptionsDeps {
	hubDeps?: HubClientDeps;
	requestPermission?: (originPattern: string) => Promise<boolean>;
}

function defaultRequestPermission(originPattern: string): Promise<boolean> {
	if (typeof chrome?.permissions?.request !== "function") {
		return Promise.resolve(true);
	}
	return chrome.permissions.request({ origins: [originPattern] });
}

export function initOptionsPage(doc: Document, deps: OptionsDeps = {}): {
	refresh: () => Promise<void>;
} {
	const form = doc.getElementById("settings-form") as HTMLFormElement;
	const urlInput = doc.getElementById("hub-url") as HTMLInputElement;
	const keyInput = doc.getElementById("api-key") as HTMLInputElement;
	const urlError = doc.getElementById("hub-url-error") as HTMLElement;
	const keyError = doc.getElementById("api-key-error") as HTMLElement;
	const toggleKeyBtn = doc.getElementById("toggle-key-btn") as HTMLButtonElement;
	const testBtn = doc.getElementById("test-btn") as HTMLButtonElement;
	const saveBtn = doc.getElementById("save-btn") as HTMLButtonElement;
	const replaceKeyBtn = doc.getElementById("replace-key-btn") as HTMLButtonElement;
	const forgetBtn = doc.getElementById("forget-btn") as HTMLButtonElement;
	const statusBox = doc.getElementById("status-box") as HTMLElement;
	const summaryBanner = doc.getElementById("connection-summary") as HTMLElement;
	const configuredUrlEl = doc.getElementById("configured-url") as HTMLElement;
	const configuredAtEl = doc.getElementById("configured-at") as HTMLElement;

	let savedOrigin: string | null = null;
	let savedKeyMask = "";
	let keyDirty = false;
	const requestPerm = deps.requestPermission ?? defaultRequestPermission;

	function setFieldError(input: HTMLInputElement, errEl: HTMLElement, message: string): void {
		if (message) {
			input.setAttribute("aria-invalid", "true");
			errEl.textContent = message;
			errEl.hidden = false;
		} else {
			input.removeAttribute("aria-invalid");
			errEl.textContent = "";
			errEl.hidden = true;
		}
	}

	function showStatus(tone: "ok" | "err" | "warn", text: string): void {
		statusBox.dataset.tone = tone;
		statusBox.textContent = text;
		statusBox.hidden = false;
	}

	function validateUrlField(): ReturnType<typeof parseHubConfigUrl> {
		const parsed = parseHubConfigUrl(urlInput.value);
		setFieldError(urlInput, urlError, parsed.ok ? "" : parsed.reason);
		return parsed;
	}

	function validateKeyField(requireFresh: boolean): string | null {
		const raw = keyInput.value.trim();
		if (!raw) {
			const msg = requireFresh
				? "Enter a fresh save-only key for this hub destination."
				: "Enter your save-only API key.";
			setFieldError(keyInput, keyError, msg);
			return null;
		}
		if (raw.length < 16 || /\s/.test(raw)) {
			setFieldError(
				keyInput,
				keyError,
				"Key format looks invalid. Paste the exact save-only key issued by RoleQuarry.",
			);
			return null;
		}
		setFieldError(keyInput, keyError, "");
		return raw;
	}

	async function refresh(): Promise<void> {
		const existing = await loadSettings();
		if (existing) {
			const parsed = parseHubConfigUrl(existing.hubUrl);
			savedOrigin = parsed.ok ? parsed.origin : null;
			savedKeyMask = existing.apiKey;
			urlInput.value = existing.hubUrl;
			keyInput.value = existing.apiKey;
			keyDirty = false;
			configuredUrlEl.textContent = existing.hubUrl;
			configuredAtEl.textContent = existing.configuredAt
				? `Saved ${existing.configuredAt}`
				: "Configured";
			summaryBanner.hidden = false;
		} else {
			savedOrigin = null;
			savedKeyMask = "";
			keyDirty = false;
			summaryBanner.hidden = true;
		}
	}

	urlInput.addEventListener("blur", () => {
		if (urlInput.value.trim()) validateUrlField();
		if (savedOrigin && originsDiffer(savedOrigin, urlInput.value)) {
			// Require a new key whenever destination origin changes.
			if (!keyDirty && keyInput.value === savedKeyMask) {
				keyInput.value = "";
				showStatus(
					"warn",
					"Hub destination changed. Enter a save-only key issued for the new hub.",
				);
			}
		}
	});
	urlInput.addEventListener("input", () => {
		setFieldError(urlInput, urlError, "");
	});

	keyInput.addEventListener("input", () => {
		keyDirty = true;
		setFieldError(keyInput, keyError, "");
	});
	keyInput.addEventListener("blur", () => {
		if (keyInput.value.trim()) validateKeyField(false);
	});

	toggleKeyBtn.addEventListener("click", () => {
		const showing = keyInput.type === "text";
		keyInput.type = showing ? "password" : "text";
		toggleKeyBtn.setAttribute("aria-pressed", String(!showing));
		toggleKeyBtn.textContent = showing ? "Show key" : "Hide key";
		toggleKeyBtn.setAttribute(
			"aria-label",
			showing ? "Show save-only key" : "Hide save-only key",
		);
	});

	replaceKeyBtn.addEventListener("click", () => {
		keyInput.value = "";
		keyDirty = true;
		setFieldError(keyInput, keyError, "");
		showStatus("warn", "Paste the replacement save-only key and click Save Settings.");
		keyInput.focus();
	});

	forgetBtn.addEventListener("click", async () => {
		forgetBtn.disabled = true;
		try {
			const oldOrigin = await forgetSettings();
			await removeObsoleteOriginPermission(oldOrigin, null);
			savedOrigin = null;
			savedKeyMask = "";
			urlInput.value = "";
			keyInput.value = "";
			keyDirty = false;
			summaryBanner.hidden = true;
			setFieldError(urlInput, urlError, "");
			setFieldError(keyInput, keyError, "");
			showStatus("ok", "Connection forgotten and stored save-only key removed.");
		} finally {
			forgetBtn.disabled = false;
		}
	});

	async function verifyAndOptionallySave(shouldSave: boolean): Promise<void> {
		const parsed = validateUrlField();
		if (!parsed.ok) {
			urlInput.focus();
			return;
		}
		const originChanged = originsDiffer(savedOrigin, parsed.normalizedUrl);
		if (originChanged && !keyDirty && keyInput.value === savedKeyMask) {
			keyInput.value = "";
			validateKeyField(true);
			keyInput.focus();
			return;
		}
		const key = validateKeyField(originChanged);
		if (!key) {
			keyInput.focus();
			return;
		}

		// Call permissions.request BEFORE any await so Chrome keeps the user gesture intact!
		const permPromise = requestPerm(parsed.permissionPattern);

		testBtn.disabled = true;
		saveBtn.disabled = true;
		showStatus("warn", "Checking connection and save permission…");

		try {
			const granted = await permPromise;
			if (!granted) {
				showStatus(
					"err",
					`Host access to ${parsed.origin} was not granted. Approve the browser permission prompt to connect.`,
				);
				return;
			}

			const result = await testHubConnection(
				parsed.normalizedUrl,
				key,
				deps.hubDeps,
			);
			if (!result.ok) {
				showStatus("err", result.message);
				return;
			}

			if (!shouldSave) {
				showStatus("ok", `${result.message} (no job was saved during this test)`);
				return;
			}

			const { previousOrigin } = await saveSettings(parsed.normalizedUrl, key);
			if (previousOrigin && previousOrigin !== parsed.origin) {
				await removeObsoleteOriginPermission(previousOrigin, parsed.origin);
			}
			await refresh();
			showStatus(
				"ok",
				`Settings saved for ${parsed.origin}. Return to your job posting tab and click the RoleQuarry toolbar icon once to save it.`,
			);
		} catch (error) {
			showStatus(
				"err",
				error instanceof Error ? error.message : "Could not save settings.",
			);
		} finally {
			testBtn.disabled = false;
			saveBtn.disabled = false;
		}
	}

	testBtn.addEventListener("click", () => {
		void verifyAndOptionallySave(false);
	});

	form.addEventListener("submit", (event) => {
		event.preventDefault();
		void verifyAndOptionallySave(true);
	});

	void refresh();
	return { refresh };
}
