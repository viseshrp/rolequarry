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
	getGrantedOrigins?: () => Promise<string[]>;
	removeOriginPermission?: (originPattern: string) => Promise<boolean>;
}

function defaultRequestPermission(originPattern: string): Promise<boolean> {
	if (typeof chrome?.permissions?.request !== "function") {
		return Promise.resolve(true);
	}
	return chrome.permissions.request({ origins: [originPattern] });
}

async function defaultGetGrantedOrigins(): Promise<string[]> {
	if (typeof chrome?.permissions?.getAll !== "function") {
		return [];
	}
	const perms = await chrome.permissions.getAll();
	return [...(perms?.origins ?? [])];
}

async function defaultRemoveOriginPermission(
	originPattern: string,
): Promise<boolean> {
	if (typeof chrome?.permissions?.remove !== "function") {
		return false;
	}
	return chrome.permissions.remove({ origins: [originPattern] });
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
	const optionalListEl = doc.getElementById("optional-origins-list") as HTMLElement | null;
	const optionalEmptyEl = doc.getElementById("optional-origins-empty") as HTMLElement | null;
	const sitePermsStatus = doc.getElementById("site-perms-status") as HTMLElement | null;

	let savedOrigin: string | null = null;
	let savedHubPattern: string | null = null;
	let savedKeyMask = "";
	let importedOrigin: string | null = null;
	let keyDirty = false;
	const requestPerm = deps.requestPermission ?? defaultRequestPermission;
	const getGranted = deps.getGrantedOrigins ?? defaultGetGrantedOrigins;
	const removePerm = deps.removeOriginPermission ?? defaultRemoveOriginPermission;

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

	async function refreshOptionalPermissions(): Promise<void> {
		if (!optionalListEl || !optionalEmptyEl) return;
		const allOrigins = await getGranted();
		const jobOrigins = allOrigins
			.filter((o) => o && o !== savedHubPattern)
			.sort();
		optionalListEl.textContent = "";
		if (jobOrigins.length === 0) {
			optionalListEl.hidden = true;
			optionalEmptyEl.hidden = false;
			return;
		}
		optionalEmptyEl.hidden = true;
		optionalListEl.hidden = false;
		for (const originPattern of jobOrigins) {
			const li = doc.createElement("li");
			li.className = "origin-item";
			const code = doc.createElement("code");
			code.textContent = originPattern;
			const btn = doc.createElement("button");
			btn.type = "button";
			btn.className = "btn-secondary";
			btn.textContent = "Remove";
			btn.setAttribute("aria-label", `Remove site permission for ${originPattern}`);
			btn.addEventListener("click", async () => {
				btn.disabled = true;
				try {
					const removed = await removePerm(originPattern);
					if (sitePermsStatus) {
						sitePermsStatus.dataset.tone = removed ? "ok" : "warn";
						sitePermsStatus.textContent = removed
							? `Removed optional site permission for ${originPattern}.`
							: `Permission for ${originPattern} could not be removed (it may be required by the build).`;
						sitePermsStatus.hidden = false;
					}
					await refreshOptionalPermissions();
				} finally {
					btn.disabled = false;
				}
			});
			li.append(code, btn);
			optionalListEl.append(li);
		}
	}

	async function refresh(): Promise<void> {
		const existing = await loadSettings();
		importedOrigin = null;
		if (existing) {
			const parsed = parseHubConfigUrl(existing.hubUrl);
			savedOrigin = parsed.ok ? parsed.origin : null;
			savedHubPattern = parsed.ok ? parsed.permissionPattern : null;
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
			savedHubPattern = null;
			savedKeyMask = "";
			keyDirty = false;
			summaryBanner.hidden = true;
		}
		await refreshOptionalPermissions();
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
		importedOrigin = null;
		keyDirty = true;
		setFieldError(keyInput, keyError, "");
	});
	const keyFile = doc.querySelector<HTMLInputElement>("#key-file");
	keyFile?.addEventListener("change", async () => {
		const file = keyFile.files?.[0];
		keyFile.value = "";
		if (!file) return;
		const destination = validateUrlField();
		if (!destination.ok) return;
		try {
			if (file.size > 4096) throw new Error();
			const issued = JSON.parse(await file.text());
			if (issued?.scope !== "capture:write" || typeof issued.key !== "string" ||
				!/^rqk_[0-9a-f]{16}_[A-Za-z0-9_-]{32,128}$/.test(issued.key) ||
				(issued.origin !== undefined && issued.origin !== destination.origin)) throw new Error();
			if (keyInput.type === "text") toggleKeyBtn.click();
			keyInput.value = issued.key;
			importedOrigin = destination.origin;
			keyDirty = true;
			setFieldError(keyInput, keyError, "");
			showStatus("ok", "Key loaded locally. Test the connection before saving settings.");
		} catch {
			showStatus("err", "Choose a valid save-only JSON key for this hub.");
		}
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
		importedOrigin = null;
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
			importedOrigin = null;
			await removeObsoleteOriginPermission(oldOrigin, null);
			savedOrigin = null;
			savedHubPattern = null;
			savedKeyMask = "";
			urlInput.value = "";
			keyInput.value = "";
			keyDirty = false;
			summaryBanner.hidden = true;
			setFieldError(urlInput, urlError, "");
			setFieldError(keyInput, keyError, "");
			await refreshOptionalPermissions();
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
		if (importedOrigin && importedOrigin !== parsed.origin) {
			setFieldError(keyInput, keyError, "Import a fresh key for this hub.");
			return;
		}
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
