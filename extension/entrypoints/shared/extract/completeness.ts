/** Multi-signal completeness, checkpoint, login-wall and anti-card validation. */

export interface CompletenessInput {
	title: string;
	employer: string;
	fullText: string;
	pageText: string;
	pageTitle: string;
	url: string;
	selectedJobId: string;
	detailJobId: string;
	hasLoadingIndicator: boolean;
	hasUnexpandedDescription: boolean;
	hasMultipleUnselectedCards: boolean;
	isGenericFallback: boolean;
	hasJobEvidence: boolean;
}

export interface CompletenessResult {
	complete: boolean;
	confidence: "high" | "medium" | "low";
	checkpoint: "none" | "login_wall" | "challenge" | "not_job" | "ambiguous_selection" | "id_mismatch";
	missingFields: string[];
	warnings: string[];
	failureReason: string;
	nextAction: string;
}

const CHALLENGE_RE =
	/\b(?:verify you are human|complete the security check|captcha|cloudflare|attention required|unusual traffic|access denied|request blocked|bot detection|security verification)\b/i;

const LOGIN_WALL_RE =
	/\b(?:sign in to view|log in to continue|join now to see|please sign in|sign in to your account|create an account to view this job)\b/i;

const LOADING_PLACEHOLDER_RE =
	/^(?:loading(?:\s+job)?(?:\.{3}|…)?|please wait(?:\.{3}|…)?|fetching job details(?:\.{3}|…)?)$/i;

const EXPIRED_ONLY_RE =
	/^(?:this job (?:is no longer available|has expired|was removed)|no longer accepting applications|job not found|404 page not found)[.!\s]*$/i;

const TEASER_ENDING_RE = /(?:\.{3}|…|read more|show more|see full description)\s*$/i;

export function assessCompleteness(input: CompletenessInput): CompletenessResult {
	const warnings: string[] = [];
	const missingFields: string[] = [];
	const text = input.fullText.trim();
	const title = input.title.trim();

	// 1. Check for ID mismatch (e.g. user clicked job B while job A was loading)
	if (
		input.selectedJobId &&
		input.detailJobId &&
		input.selectedJobId !== input.detailJobId
	) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "id_mismatch",
			missingFields: ["matching detail panel"],
			warnings: [
				`Selected job (${input.selectedJobId}) did not match rendered detail (${input.detailJobId}).`,
			],
			failureReason:
				"The selected job changed while the detail pane was updating.",
			nextAction: "Wait for the selected job panel to finish loading, then click Save again.",
		};
	}

	// 2. Check for bot challenge / verification checkpoint
	const headerSample = `${input.pageTitle}\n${input.pageText.slice(0, 1200)}`;
	if (CHALLENGE_RE.test(headerSample) && text.length < 300) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "challenge",
			missingFields: ["authorized job page"],
			warnings: ["Site verification or access block detected."],
			failureReason: "A site verification or access checkpoint blocked the job details.",
			nextAction: "Complete the checkpoint in your browser if authorized, then retry.",
		};
	}

	// 3. Check for login wall
	if (LOGIN_WALL_RE.test(headerSample) && text.length < 260) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "login_wall",
			missingFields: ["signed-in job description"],
			warnings: ["Sign-in wall detected."],
			failureReason: "This job page requires signing in before the full description is visible.",
			nextAction: "Sign in to the site in Chrome, reopen the job, and click Save again.",
		};
	}

	// 4. Multiple cards with no unambiguous selection
	if (input.hasMultipleUnselectedCards && !text) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "ambiguous_selection",
			missingFields: ["selected posting"],
			warnings: ["Multiple job cards found with no single selected job detail."],
			failureReason: "Multiple jobs are listed here with no single job selected.",
			nextAction:
				"Select one job posting to save it, or right-click the extension icon and choose Save All.",
		};
	}

	// 5. Loading placeholders
	if (input.hasLoadingIndicator && text.length < 200) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "none",
			missingFields: ["loaded description"],
			warnings: ["Loading placeholder detected inside job detail panel."],
			failureReason: "The job description is still loading.",
			nextAction: "Wait a moment for the posting details to render, then click Save again.",
		};
	}
	if (LOADING_PLACEHOLDER_RE.test(text)) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "none",
			missingFields: ["loaded description"],
			warnings: ["Job description contains only a loading placeholder."],
			failureReason: "Only a loading placeholder was visible instead of the job description.",
			nextAction: "Wait for the full job description to finish loading and click Save again.",
		};
	}

	// 6. Expired/404 stub with no actual job text
	if (EXPIRED_ONLY_RE.test(text)) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "not_job",
			missingFields: ["job description"],
			warnings: ["Posting appears removed or expired with no description text."],
			failureReason: "This page only shows an expired or unavailable job notice.",
			nextAction: "Open an available job posting before saving.",
		};
	}

	// 7. Generic fallback on unrelated non-job pages
	if (input.isGenericFallback && !input.hasJobEvidence) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "not_job",
			missingFields: ["job posting content"],
			warnings: ["Page does not contain recognizable job posting structure."],
			failureReason: "No complete job posting was detected on this page.",
			nextAction: "Open a specific job detail page and try again.",
		};
	}

	if (!title) missingFields.push("job title");
	if (!text) missingFields.push("full job description");

	// 8. Truncated teaser / card detection (not a single char-count threshold!)
	const wordCount = text.split(/\s+/).filter(Boolean).length;
	const looksTruncated = TEASER_ENDING_RE.test(text) && wordCount < 140;
	if (looksTruncated) {
		missingFields.push("untruncated description");
		warnings.push("Description ends with a truncation marker (teaser/card).");
	}
	if (input.hasUnexpandedDescription) {
		warnings.push("Description may still have collapsed text.");
		if (wordCount < 60) {
			missingFields.push("expanded description");
		}
	}

	// Short valid postings are permitted when they contain real duties/requirements,
	// whereas a tiny 1-line summary card without job substance is incomplete.
	const hasSubstantiveSentence =
		wordCount >= 12 &&
		/(?:responsibilit|qualif|require|experience|build|develop|manage|support|design|analy|team|role|position|apply|skills|duties|salary|hour|year|remote|hybrid|onsite|full[- ]time|part[- ]time)/i.test(
			text,
		);
	if (text && !hasSubstantiveSentence && wordCount < 30) {
		missingFields.push("complete description");
		warnings.push("Extracted text looks like a brief summary card rather than a full posting.");
	}

	if (!input.employer.trim()) {
		warnings.push("Employer name was not explicitly detected.");
	}

	if (missingFields.length > 0) {
		return {
			complete: false,
			confidence: "low",
			checkpoint: "none",
			missingFields,
			warnings,
			failureReason: `Incomplete posting: missing ${missingFields.join(", ")}.`,
			nextAction:
				"Open the full job posting, expand the complete description, and click Save again.",
		};
	}

	const confidence: "high" | "medium" =
		input.employer.trim() && wordCount >= 40 && warnings.length === 0
			? "high"
			: "medium";

	return {
		complete: true,
		confidence,
		checkpoint: "none",
		missingFields: [],
		warnings,
		failureReason: "",
		nextAction: "",
	};
}
