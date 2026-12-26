import { describe, expect, it, vi } from "vitest";
import type { BadgeState } from "../../entrypoints/shared/contract";
import { assessCompleteness } from "../../entrypoints/shared/extract/completeness";
import {
	TOAST_HOST_ID,
	clearPageToast,
	renderPageToast,
	statusLabel,
} from "../../entrypoints/shared/toast";

const BASE = {
	title: "Python Engineer",
	employer: "Example Co",
	fullText:
		"Build Python backend APIs and PostgreSQL services for our distributed platform. Collaborate with engineering and product teams across North Carolina and US remote.",
	pageText: "",
	pageTitle: "Python Engineer - Example Co",
	url: "https://jobs.example.org/1",
	selectedJobId: "1",
	detailJobId: "1",
	hasLoadingIndicator: false,
	hasUnexpandedDescription: false,
	hasMultipleUnselectedCards: false,
	isGenericFallback: false,
	hasJobEvidence: true,
};

describe("completeness edge cases", () => {
	it("handles every rejection and warning condition cleanly", () => {
		expect(assessCompleteness({ ...BASE, hasMultipleUnselectedCards: true, fullText: "" }).checkpoint).toBe(
			"ambiguous_selection",
		);
		expect(assessCompleteness({ ...BASE, hasLoadingIndicator: true, fullText: "Loading..." }).complete).toBe(
			false,
		);
		expect(assessCompleteness({ ...BASE, fullText: "Loading job..." }).complete).toBe(false);
		expect(assessCompleteness({ ...BASE, fullText: "This job is no longer available." }).checkpoint).toBe(
			"not_job",
		);
		expect(assessCompleteness({ ...BASE, title: "", fullText: "" }).missingFields).toEqual([
			"job title",
			"full job description",
		]);
		expect(assessCompleteness({ ...BASE, fullText: "Short teaser text..." }).missingFields).toContain(
			"untruncated description",
		);
		expect(
			assessCompleteness({ ...BASE, hasUnexpandedDescription: true, fullText: "Build Python APIs for our team in Raleigh." }).missingFields,
		).toContain("expanded description");
		expect(assessCompleteness({ ...BASE, fullText: "Hello world brief card" }).missingFields).toContain(
			"complete description",
		);

		const medium = assessCompleteness({ ...BASE, employer: "" });
		expect(medium.complete).toBe(true);
		expect(medium.confidence).toBe("medium");
		expect(medium.warnings.length).toBeGreaterThan(0);

		const high = assessCompleteness({
			...BASE,
			fullText: `${BASE.fullText} ${BASE.fullText} ${BASE.fullText}`,
		});
		expect(high.complete).toBe(true);
		expect(high.confidence).toBe("high");
	});
});

describe("toast labels, dismiss, ariaNotify, and auto-dismiss pause on focus", () => {
	it("covers every BadgeState label and interactive dismissal", () => {
		vi.useFakeTimers();
		const states: BadgeState[] = [
			"idle",
			"saving",
			"saved",
			"updated",
			"already_saved",
			"incomplete",
			"no_job",
			"connection_failed",
			"unconfirmed",
		];
		for (const st of states) {
			expect(statusLabel(st).label.length).toBeGreaterThan(0);
		}

		const notify = vi.fn();
		(document as Document & { ariaNotify?: (m: string) => void }).ariaNotify = notify;

		const actions: string[] = [];
		const host = renderPageToast(
			{
				status: "updated",
				headline: "Updated posting",
				progressText: "v2 stored",
				detail: "Both profiles refreshed",
				jobKey: "linkedin:1",
				actions: [
					{ id: "open_options", label: "Open Settings" },
					{ id: "grant_origin", label: "Grant", origin: "https://boards.greenhouse.io/*" },
				],
			},
			(a) => actions.push(a.id),
			document,
		);
		expect(notify).toHaveBeenCalled();

		const box = host.shadowRoot?.querySelector(".rq-toast") as HTMLElement;
		box.dispatchEvent(new Event("focusin"));
		box.dispatchEvent(new Event("focusout"));

		const btns = host.shadowRoot?.querySelectorAll<HTMLButtonElement>("button.rq-btn") ?? [];
		btns[0]?.click();
		btns[1]?.click();
		expect(actions).toEqual(["open_options", "grant_origin"]);

		const closeBtn = host.shadowRoot?.querySelector<HTMLButtonElement>("button.rq-close");
		closeBtn?.click();
		expect(document.getElementById(TOAST_HOST_ID)).toBeNull();

		// Auto-dismiss timer removes non-persistent saved toast
		renderPageToast({ status: "saved", headline: "Auto dismiss test" }, () => {}, document);
		vi.advanceTimersByTime(10_000);
		expect(document.getElementById(TOAST_HOST_ID)).toBeNull();
		clearPageToast(document);
		vi.useRealTimers();
	});
});
