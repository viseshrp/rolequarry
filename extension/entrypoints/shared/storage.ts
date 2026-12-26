/**
 * Trusted-context-only settings storage.
 *
 * Stores ONLY the configured hub URL and save-only API key in chrome.storage.local
 * after enforcing TRUSTED_CONTEXTS access level. Never persists postings, HTML,
 * descriptions, screenshots, retry queues, or job lists on disk.
 */

import { parseHubConfigUrl } from "./contract";

export const SETTINGS_STORAGE_KEY = "rq_connection_settings";

export interface HubSettings {
	hubUrl: string;
	apiKey: string;
	configuredAt: string;
}

export async function ensureTrustedStorageAccess(): Promise<void> {
	if (typeof chrome?.storage?.local?.setAccessLevel === "function") {
		await chrome.storage.local.setAccessLevel({
			accessLevel: "TRUSTED_CONTEXTS",
		});
	}
}

export async function loadSettings(): Promise<HubSettings | null> {
	await ensureTrustedStorageAccess();
	const stored = await chrome.storage.local.get(SETTINGS_STORAGE_KEY);
	const raw = stored?.[SETTINGS_STORAGE_KEY] as Partial<HubSettings> | undefined;
	if (!raw || typeof raw.hubUrl !== "string" || typeof raw.apiKey !== "string") {
		return null;
	}
	const hubUrl = raw.hubUrl.trim();
	const apiKey = raw.apiKey.trim();
	if (!hubUrl || !apiKey) {
		return null;
	}
	const parsed = parseHubConfigUrl(hubUrl);
	if (!parsed.ok) {
		return null;
	}
	return {
		hubUrl: parsed.normalizedUrl,
		apiKey,
		configuredAt:
			typeof raw.configuredAt === "string" ? raw.configuredAt : "",
	};
}

export async function saveSettings(
	hubUrl: string,
	apiKey: string,
	nowIso = new Date().toISOString(),
): Promise<{ previousOrigin: string | null; settings: HubSettings }> {
	const parsed = parseHubConfigUrl(hubUrl);
	if (!parsed.ok) {
		throw new Error(parsed.reason);
	}
	const trimmedKey = apiKey.trim();
	if (!trimmedKey || trimmedKey.length < 16 || /\s/.test(trimmedKey)) {
		throw new Error("Enter a valid save-only API key from your RoleQuarry hub.");
	}
	await ensureTrustedStorageAccess();
	const existing = await loadSettings();
	const previousParsed = existing ? parseHubConfigUrl(existing.hubUrl) : null;
	const previousOrigin = previousParsed?.ok ? previousParsed.origin : null;

	const settings: HubSettings = {
		hubUrl: parsed.normalizedUrl,
		apiKey: trimmedKey,
		configuredAt: nowIso,
	};
	await chrome.storage.local.set({ [SETTINGS_STORAGE_KEY]: settings });
	return { previousOrigin, settings };
}

export async function forgetSettings(): Promise<string | null> {
	await ensureTrustedStorageAccess();
	const existing = await loadSettings();
	const previousParsed = existing ? parseHubConfigUrl(existing.hubUrl) : null;
	await chrome.storage.local.remove(SETTINGS_STORAGE_KEY);
	return previousParsed?.ok ? previousParsed.origin : null;
}

export function originsDiffer(
	previousOrigin: string | null,
	nextHubUrl: string,
): boolean {
	if (!previousOrigin) return false;
	const parsed = parseHubConfigUrl(nextHubUrl);
	if (!parsed.ok) return true;
	return parsed.origin !== previousOrigin;
}

export async function removeObsoleteOriginPermission(
	oldOrigin: string | null,
	keepOrigin?: string | null,
): Promise<boolean> {
	if (!oldOrigin || oldOrigin === keepOrigin) {
		return false;
	}
	if (typeof chrome?.permissions?.remove !== "function") {
		return false;
	}
	try {
		const oldParsed = new URL(oldOrigin);
		if (keepOrigin) {
			const keepParsed = new URL(keepOrigin);
			if (
				oldParsed.protocol === keepParsed.protocol &&
				oldParsed.hostname === keepParsed.hostname
			) {
				return false;
			}
		}
		return await chrome.permissions.remove({
			origins: [`${oldParsed.protocol}//${oldParsed.hostname}/*`],
		});
	} catch {
		return false;
	}
}
