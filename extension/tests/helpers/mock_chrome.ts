import { vi } from "vitest";

export function makeEvent<T extends (...args: never[]) => unknown>() {
	const listeners: T[] = [];
	return {
		listeners,
		addListener: vi.fn((fn: T) => {
			listeners.push(fn);
		}),
		removeListener: vi.fn((fn: T) => {
			const idx = listeners.indexOf(fn);
			if (idx >= 0) listeners.splice(idx, 1);
		}),
		emit: (...args: Parameters<T>) => listeners.map((fn) => fn(...args)),
	};
}

export function createMockChrome() {
	const store = new Map<string, unknown>();
	const grantedOrigins = new Set<string>(["https://hub.example.org/*"]);
	const tabs: chrome.tabs.Tab[] = [];
	let nextTabId = 100;

	const onUpdated = makeEvent<(tabId: number, changeInfo: { status?: string; url?: string }) => void>();
	const onRemoved = makeEvent<(tabId: number) => void>();

	const mock = {
		runtime: {
			id: "rq-test-ext-id",
			lastError: undefined as { message: string } | undefined,
			openOptionsPage: vi.fn(async () => {}),
			getURL: (p: string) => `chrome-extension://rq-test-ext-id/${p}`,
			onInstalled: makeEvent<() => void>(),
			onStartup: makeEvent<() => void>(),
			onMessage: makeEvent<
				(msg: unknown, sender: chrome.runtime.MessageSender, sendResponse: (r?: unknown) => void) => boolean | undefined
			>(),
			sendMessage: vi.fn(async (_tabId?: number, _msg?: unknown, _opts?: unknown): Promise<unknown> => ({ ok: true })),
		},
		storage: {
			local: {
				setAccessLevel: vi.fn(async () => {}),
				get: vi.fn(async (key?: string | string[] | null) => {
					if (typeof key === "string") {
						return store.has(key) ? { [key]: store.get(key) } : {};
					}
					return Object.fromEntries(store.entries());
				}),
				set: vi.fn(async (items: Record<string, unknown>) => {
					for (const [k, v] of Object.entries(items)) {
						store.set(k, v);
					}
				}),
				remove: vi.fn(async (keys: string | string[]) => {
					for (const k of Array.isArray(keys) ? keys : [keys]) {
						store.delete(k);
					}
				}),
			},
		},
		permissions: {
			contains: vi.fn(async (req: chrome.permissions.Permissions) =>
				(req.origins ?? []).every((o) => grantedOrigins.has(o)),
			),
			request: vi.fn(async (req: chrome.permissions.Permissions) => {
				for (const o of req.origins ?? []) grantedOrigins.add(o);
				return true;
			}),
			remove: vi.fn(async (req: chrome.permissions.Permissions) => {
				for (const o of req.origins ?? []) grantedOrigins.delete(o);
				return true;
			}),
			getAll: vi.fn(async () => ({
				permissions: ["activeTab", "scripting", "contextMenus", "storage"],
				origins: Array.from(grantedOrigins),
			})),
		},
		action: {
			setBadgeText: vi.fn(async () => {}),
			setBadgeBackgroundColor: vi.fn(async () => {}),
			setBadgeTextColor: vi.fn(async () => {}),
			setTitle: vi.fn(async () => {}),
			onClicked: makeEvent<(tab: chrome.tabs.Tab) => void>(),
		},
		contextMenus: {
			removeAll: vi.fn((cb?: () => void) => {
				cb?.();
			}),
			create: vi.fn((_props: unknown, cb?: () => void) => {
				cb?.();
			}),
			onClicked: makeEvent<(info: chrome.contextMenus.OnClickData, tab?: chrome.tabs.Tab) => void>(),
		},
		scripting: {
			executeScript: vi.fn(async (_injection?: unknown): Promise<unknown[]> => []),
		},
		tabs: {
			create: vi.fn(async (props: chrome.tabs.CreateProperties) => {
				const id = nextTabId++;
				const t = { id, url: props.url, active: Boolean(props.active), status: "loading" } as chrome.tabs.Tab;
				tabs.push(t);
				setTimeout(() => {
					t.status = "complete";
					onUpdated.emit(id, { status: "complete" });
				}, 5);
				return t;
			}),
			get: vi.fn(async (id: number) => {
				const found = tabs.find((t) => t.id === id);
				if (!found) {
					return { id, status: "complete", url: "" } as chrome.tabs.Tab;
				}
				return found;
			}),
			update: vi.fn(async (id: number, props: chrome.tabs.UpdateProperties) => {
				const found = tabs.find((t) => t.id === id);
				if (found && props.active !== undefined) found.active = props.active;
				return found ?? ({ id } as chrome.tabs.Tab);
			}),
			remove: vi.fn(async (id: number) => {
				const idx = tabs.findIndex((t) => t.id === id);
				if (idx >= 0) tabs.splice(idx, 1);
				onRemoved.emit(id);
			}),
			sendMessage: vi.fn(async (_tabId?: number, _msg?: unknown, _opts?: unknown): Promise<unknown> => ({ ok: true })),
			onUpdated,
			onRemoved,
		},
	};

	vi.stubGlobal("chrome", mock);
	return { mock, store, grantedOrigins, tabs, onUpdated, onRemoved };
}
