import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	buildHubDetailUrl,
	generateRequestId,
	isLoopbackHost,
	parseHubConfigUrl,
} from "../../entrypoints/shared/contract";
import {
	SETTINGS_STORAGE_KEY,
	ensureTrustedStorageAccess,
	forgetSettings,
	loadSettings,
	originsDiffer,
	removeObsoleteOriginPermission,
	saveSettings,
} from "../../entrypoints/shared/storage";
import { createMockChrome } from "../helpers/mock_chrome";

describe("contract URL and request ID helpers", () => {
	it("validates HTTPS hub URLs and rejects insecure or malformed ones", () => {
		const valid = parseHubConfigUrl("https://hub.example.org:8139/");
		expect(valid.ok).toBe(true);
		if (valid.ok) {
			expect(valid.origin).toBe("https://hub.example.org:8139");
			expect(valid.capturesUrl).toBe("https://hub.example.org:8139/api/v1/captures");
			expect(valid.permissionPattern).toBe("https://hub.example.org/*");
			expect(valid.isLoopbackHttp).toBe(false);
		}

		const withBase = parseHubConfigUrl("https://hub.example.org/quarry/");
		expect(withBase.ok).toBe(true);
		if (withBase.ok) {
			expect(withBase.basePath).toBe("/quarry");
			expect(withBase.capturesUrl).toBe("https://hub.example.org/quarry/api/v1/captures");
			expect(buildHubDetailUrl(withBase, "/jobs/cap_123/versions/1")).toBe(
				"https://hub.example.org/quarry/jobs/cap_123/versions/1",
			);
		}

		const loopback = parseHubConfigUrl("http://127.0.0.1:18139");
		expect(loopback.ok).toBe(true);
		if (loopback.ok) {
			expect(loopback.isLoopbackHttp).toBe(true);
			expect(buildHubDetailUrl(loopback, "/jobs/cap_1/versions/1")).toBe(
				"http://127.0.0.1:18139/jobs/cap_1/versions/1",
			);
			expect(buildHubDetailUrl(loopback, "https://evil.example/phish")).toBeNull();
			expect(buildHubDetailUrl(loopback, "//evil.example/phish")).toBeNull();
		}

		expect(parseHubConfigUrl("").ok).toBe(false);
		expect(parseHubConfigUrl("not-a-url").ok).toBe(false);
		expect(parseHubConfigUrl("http://hub.example.org:8139").ok).toBe(false);
		expect(parseHubConfigUrl("https://user:pass@hub.example.org").ok).toBe(false);
		expect(parseHubConfigUrl("https://hub.example.org?foo=bar").ok).toBe(false);
		expect(parseHubConfigUrl("https://hub.example.org/api/v1/captures").ok).toBe(false);
		expect(isLoopbackHost("localhost")).toBe(true);
		expect(isLoopbackHost("hub.example.org")).toBe(false);
	});

	it("generates unique opaque UUID request IDs", () => {
		const a = generateRequestId();
		const b = generateRequestId();
		expect(a).not.toBe(b);
		expect(a).toMatch(/^[0-9a-f-]{36}$/);
	});
});

describe("trusted settings storage", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("sets TRUSTED_CONTEXTS before writing and stores only connection settings", async () => {
		const { mock, store, grantedOrigins } = createMockChrome();
		expect(await loadSettings()).toBeNull();

		await ensureTrustedStorageAccess();
		expect(mock.storage.local.setAccessLevel).toHaveBeenCalledWith({
			accessLevel: "TRUSTED_CONTEXTS",
		});

		const { previousOrigin, settings } = await saveSettings(
			"https://hub.example.org:8139/",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
			"2026-12-25T19:30:00Z",
		);
		expect(previousOrigin).toBeNull();
		expect(settings.hubUrl).toBe("https://hub.example.org:8139");
		expect(Array.from(store.keys())).toEqual([SETTINGS_STORAGE_KEY]);

		const loaded = await loadSettings();
		expect(loaded).toEqual(settings);
		expect(originsDiffer("https://hub.example.org:8139", "https://other.example.org:8139")).toBe(true);
		expect(originsDiffer("https://hub.example.org:8139", "https://hub.example.org:8139")).toBe(false);
		expect(originsDiffer(null, "https://hub.example.org:8139")).toBe(false);

		grantedOrigins.add("https://hub.example.org/*");
		expect(await removeObsoleteOriginPermission("https://hub.example.org:8139", "https://other.example.org")).toBe(true);
		expect(grantedOrigins.has("https://hub.example.org/*")).toBe(false);
		expect(await removeObsoleteOriginPermission("https://same.example", "https://same.example")).toBe(false);

		const forgotten = await forgetSettings();
		expect(forgotten).toBe("https://hub.example.org:8139");
		expect(await loadSettings()).toBeNull();
	});

	it("rejects invalid URLs or short keys", async () => {
		createMockChrome();
		await expect(saveSettings("http://insecure.example", "rqk_1234567890abcdef_123456")).rejects.toThrow();
		await expect(saveSettings("https://hub.example.org", "short")).rejects.toThrow();
	});
});
