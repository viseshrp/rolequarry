/**
 * On-demand page script injected ONLY via chrome.scripting.executeScript on user gesture.
 * Never declared under manifest.content_scripts and never holds hub credentials.
 */

import {
	enumerateResultsIncrementally,
	runExtractionPipeline,
	selectCardAndExtract,
} from "./shared/extract/pipeline";
import {
	type ToastAction,
	type ToastState,
	clearPageToast,
	renderPageToast,
} from "./shared/toast";

declare global {
	interface Window {
		__RQ_CAPTURE_READY__?: boolean;
		__RQ_LAST_URL__?: string;
	}
}

export default defineUnlistedScript(() => {
	if (window.__RQ_CAPTURE_READY__) {
		return;
	}
	window.__RQ_CAPTURE_READY__ = true;
	window.__RQ_LAST_URL__ = window.location.href;

	// Clear stale feedback automatically when SPA URL / selected job changes.
	const clearIfUrlChanged = () => {
		if (window.location.href !== window.__RQ_LAST_URL__) {
			window.__RQ_LAST_URL__ = window.location.href;
			clearPageToast(document);
		}
	};
	window.addEventListener("popstate", clearIfUrlChanged);
	window.addEventListener("hashchange", clearIfUrlChanged);

	chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
		// Accept messages only from this extension's trusted background context.
		if (sender.id !== chrome.runtime.id) {
			return false;
		}
		if (
			!message ||
			typeof message !== "object" ||
			typeof message.type !== "string"
		) {
			return false;
		}

		if (message.type === "RQ_PING") {
			sendResponse({ ok: true });
			return false;
		}

		if (message.type === "RQ_CLEAR_TOAST") {
			clearPageToast(document);
			sendResponse({ ok: true });
			return false;
		}

		if (message.type === "RQ_SHOW_TOAST") {
			const toastState = message.state as ToastState;
			const operationId =
				typeof message.operationId === "string" ? message.operationId : "";
			window.__RQ_LAST_URL__ = window.location.href;
			renderPageToast(toastState, (action: ToastAction) => {
				if (action.id === "cancel_batch") {
					void chrome.runtime.sendMessage({
						type: "RQ_CANCEL_BATCH",
						operationId,
					});
				} else if (action.id === "open_options") {
					void chrome.runtime.sendMessage({ type: "RQ_OPEN_OPTIONS" });
				} else if (action.id === "open_permission_prompt" && action.token) {
					void chrome.runtime.sendMessage({
						type: "RQ_OPEN_PERMISSION_PROMPT",
						token: action.token,
					});
				}
			});
			sendResponse({ ok: true });
			return false;
		}

		if (message.type === "RQ_EXTRACT_CURRENT") {
			(async () => {
				try {
					const result = await runExtractionPipeline(
						document,
						window.location.href,
						{
							expectedJobId:
								typeof message.expectedJobId === "string"
									? message.expectedJobId
									: undefined,
							parentUrl:
								typeof message.parentUrl === "string"
									? message.parentUrl
									: undefined,
						},
					);
					sendResponse(result);
				} catch (err) {
					sendResponse({
						ok: false,
						adapter: "runtime-error",
						completeness: {
							complete: false,
							confidence: "low",
							checkpoint: "none",
							missingFields: ["page extraction"],
							warnings: [
								err instanceof Error ? err.message : "Extraction error",
							],
							failureReason: "Could not read job details from this page.",
							nextAction: "Reload the posting page and try again.",
						},
					});
				}
			})();
			return true;
		}

		if (message.type === "RQ_ENUMERATE_RESULTS") {
			(async () => {
				const enumeration = await enumerateResultsIncrementally(
					document,
					window.location.href,
				);
				sendResponse(enumeration);
			})();
			return true;
		}

		if (message.type === "RQ_SELECT_AND_EXTRACT") {
			(async () => {
				const cardSelector = String(message.cardSelector ?? "");
				const expectedJobId = String(message.expectedJobId ?? "");
				const result = await selectCardAndExtract(
					document,
					window.location.href,
					cardSelector,
					expectedJobId,
				);
				sendResponse(result);
			})();
			return true;
		}

		return false;
	});
});
