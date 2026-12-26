/**
 * On-demand page script injected ONLY via chrome.scripting.executeScript on user gesture.
 * Never declared under manifest.content_scripts and never holds hub credentials.
 */

import {
	enumerateResultsPage,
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

async function scrollFiniteResultsList(doc: Document): Promise<void> {
	const container =
		doc.querySelector<HTMLElement>(
			".jobs-search-results-list, .scaffold-layout__list, [data-testid='job-results-list']",
		) ?? null;
	if (!container || container.scrollHeight <= container.clientHeight + 20) {
		return;
	}
	const originalTop = container.scrollTop;
	const maxSteps = 12;
	const step = Math.max(container.clientHeight * 0.85, 320);
	for (let i = 0; i < maxSteps; i += 1) {
		const nextTop = Math.min(container.scrollHeight, (i + 1) * step);
		container.scrollTop = nextTop;
		await new Promise((r) => setTimeout(r, 90));
		if (nextTop + container.clientHeight >= container.scrollHeight) {
			break;
		}
	}
	container.scrollTop = originalTop;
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
		if (!message || typeof message !== "object" || typeof message.type !== "string") {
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
			const operationId = typeof message.operationId === "string" ? message.operationId : "";
			window.__RQ_LAST_URL__ = window.location.href;
			renderPageToast(toastState, (action: ToastAction) => {
				if (action.id === "cancel_batch") {
					void chrome.runtime.sendMessage({
						type: "RQ_CANCEL_BATCH",
						operationId,
					});
				} else if (action.id === "open_options") {
					void chrome.runtime.sendMessage({ type: "RQ_OPEN_OPTIONS" });
				} else if (action.id === "grant_origin" && action.origin) {
					void chrome.runtime.sendMessage({
						type: "RQ_GRANT_ORIGIN_RETRY",
						origin: action.origin,
						operationId,
					});
				}
			});
			sendResponse({ ok: true });
			return false;
		}

		if (message.type === "RQ_EXTRACT_CURRENT") {
			(async () => {
				try {
					const result = await runExtractionPipeline(document, window.location.href, {
						expectedJobId:
							typeof message.expectedJobId === "string"
								? message.expectedJobId
								: undefined,
					});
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
							warnings: [err instanceof Error ? err.message : "Extraction error"],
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
				await scrollFiniteResultsList(document);
				const enumeration = enumerateResultsPage(document, window.location.href);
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
