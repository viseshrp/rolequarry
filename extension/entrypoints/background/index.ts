/**
 * MV3 service worker bootstrap.
 * Registers all listeners synchronously at top level so Chrome replays wake events reliably.
 */

import { CaptureController, SAVE_ALL_MENU_ID } from "./controller";

const controller = new CaptureController();

export default defineBackground(() => {
	chrome.runtime.onInstalled.addListener(() => {
		void controller.registerContextMenus();
	});

	chrome.runtime.onStartup.addListener(() => {
		void controller.registerContextMenus();
	});

	chrome.action.onClicked.addListener((tab) => {
		void controller.handleActionClick(tab);
	});

	chrome.contextMenus.onClicked.addListener((info, tab) => {
		if (info.menuItemId === SAVE_ALL_MENU_ID && tab) {
			void controller.handleSaveAll(tab);
		}
	});

	chrome.tabs.onRemoved.addListener((tabId) => {
		controller.handleTabRemoved(tabId);
	});

	chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
		controller.handleTabUpdated(tabId, changeInfo);
	});

	chrome.runtime.onMessage.addListener((message, sender, sendResponse) =>
		controller.handleRuntimeMessage(message, sender, sendResponse),
	);
});
