import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import {
	cpSync,
	existsSync,
	mkdtempSync,
	readFileSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { type Worker, chromium, expect, test } from "@playwright/test";

const PROD_EXTENSION_DIR = resolve(process.cwd(), ".output", "chrome-mv3");
const E2E_EXTENSION_DIR = resolve(process.cwd(), ".output", "chrome-mv3-e2e");
const REPO_ROOT = resolve(process.cwd(), "..");

function findPython(): string {
	const envPy = process.env.RQ_PYTHON;
	if (envPy && existsSync(envPy)) return envPy;
	for (const candidate of [
		resolve(REPO_ROOT, ".venv/bin/python"),
		"python3.12",
		"python3",
	]) {
		if (candidate.startsWith("/") && existsSync(candidate)) return candidate;
	}
	return "python3";
}

async function getFreePort(): Promise<number> {
	return new Promise((resolvePort, reject) => {
		const srv = http.createServer();
		srv.listen(0, "127.0.0.1", () => {
			const addr = srv.address();
			const port = typeof addr === "object" && addr ? addr.port : 0;
			srv.close(() => resolvePort(port));
		});
		srv.on("error", reject);
	});
}

async function waitForHealth(url: string, timeoutMs = 15_000): Promise<void> {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		try {
			const res = await fetch(url);
			if (res.ok) return;
		} catch {
			// Server still booting.
		}
		await new Promise((r) => setTimeout(r, 150));
	}
	throw new Error(`Timed out waiting for ${url}`);
}

type ProxyFault =
	| { mode: "forward" }
	| { mode: "drop_on_19_before_commit" }
	| { mode: "drop_on_19_after_commit" }
	| { mode: "offline" }
	| { mode: "status"; status: number; body?: unknown; headers?: Record<string, string> }
	| { mode: "html_200" }
	| { mode: "bad_receipt"; mutate: "request_id" | "schema_version" | "detail_path" }
	| { mode: "receipt_assessment_state"; state: "pending" | "partial" | "failed" | "unavailable" };

interface DisposableHubEnv {
	tempRoot: string;
	storeDir: string;
	privateDir: string;
	hubPort: number;
	proxyPort: number;
	apiKey: string;
	setFault: (f: ProxyFault) => void;
	resetCounters: () => void;
	getCounters: () => { postCount: number; totalRequests: number; seenJobIds: string[] };
	queryDb: () => {
		postings: number;
		versions: number;
		max_ver: number | null;
		assessments: number;
		non_empty_explanations: number;
	};
	close: () => Promise<void>;
}

async function startDisposableHub(): Promise<DisposableHubEnv> {
	const python = findPython();
	const tempRoot = mkdtempSync(join(tmpdir(), "rq-e2e-hub-"));
	const storeDir = join(tempRoot, "store");
	const privateDir = join(tempRoot, "private");
	execFileSync(python, [join(REPO_ROOT, "app/quarry.py"), "--store", storeDir, "init"]);
	const keyJson = execFileSync(python, [
		join(REPO_ROOT, "app/capture_auth.py"),
		"--private",
		privateDir,
		"issue",
		"--label",
		"E2E Disposable Key",
	]).toString("utf8");
	const apiKey = (JSON.parse(keyJson) as { key: string }).key;

	// Provision two clean synthetic profiles so assessments exercise configured preferences cleanly.
	writeFileSync(
		join(privateDir, "profiles.json"),
		JSON.stringify({
			profiles: [
				{
					id: "engineer",
					label: "Engineer",
					track: "engineering",
					enabled: true,
					preferences: {
						locations: ["Raleigh, NC", "North Carolina"],
						remote_ok: true,
						require_remote_includes_nc: true,
						sponsorship_policy: "h1b_transfer_or_sponsorship",
						preferred_skills: ["python", "fastapi", "postgresql"],
					},
				},
				{
					id: "product",
					label: "Product",
					track: "product",
					enabled: true,
					preferences: {
						locations: ["Raleigh, NC", "North Carolina"],
						remote_ok: true,
						sponsorship_policy: "not_required",
						preferred_skills: ["roadmap", "uat", "onboarding", "sql"],
					},
				},
			],
		}),
	);

	const hubPort = await getFreePort();
	const hubProc: ChildProcess = spawn(
		python,
		[
			join(REPO_ROOT, "app/quarry.py"),
			"--store",
			storeDir,
			"serve",
			"--port",
			String(hubPort),
			"--enable-captures",
			"--private",
			privateDir,
		],
		{ stdio: "pipe" },
	);
	await waitForHealth(`http://127.0.0.1:${hubPort}/health`);

	let fault: ProxyFault = { mode: "forward" };
	let postCount = 0;
	let totalRequests = 0;
	const seenJobIds = new Set<string>();

	const proxyPort = await getFreePort();
	const proxyServer = http.createServer((req, res) => {
		totalRequests += 1;
		const chunks: Buffer[] = [];
		req.on("data", (c: Buffer) => chunks.push(c));
		req.on("end", () => {
			const body = Buffer.concat(chunks);
			if (fault.mode === "offline") {
				req.socket.destroy();
				return;
			}
			const isPost = req.method === "POST" && req.url === "/api/v1/captures";
			if (isPost) {
				postCount += 1;
				try {
					const parsed = JSON.parse(body.toString("utf8")) as {
						source?: { job_id?: string };
					};
					if (parsed.source?.job_id) {
						seenJobIds.add(parsed.source.job_id);
					}
				} catch {
					// Non-JSON payload.
				}
				if (fault.mode === "drop_on_19_before_commit" && seenJobIds.size >= 19) {
					req.socket.destroy();
					return;
				}
				if (fault.mode === "status") {
					res.writeHead(fault.status, {
						"content-type": "application/json",
						...(fault.headers ?? {}),
					});
					res.end(
						JSON.stringify(
							fault.body ?? {
								error: {
									code: `http_${fault.status}`,
									message: `Injected HTTP ${fault.status}`,
									recovery: "Retry manually",
									retryable: fault.status >= 500 || fault.status === 429,
								},
							},
						),
					);
					return;
				}
				if (fault.mode === "html_200") {
					res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
					res.end("<html><body><h1>Proxy Sign In Required</h1></body></html>");
					return;
				}
				if (fault.mode === "bad_receipt") {
					const parsed = JSON.parse(body.toString("utf8")) as { request_id: string };
					const receipt: Record<string, unknown> = {
						schema_version: fault.mutate === "schema_version" ? 99 : 1,
						request_id: fault.mutate === "request_id" ? "wrong-id" : parsed.request_id,
						result: "saved",
						posting_id: "cap_bad1",
						version: 1,
						detail_path:
							fault.mutate === "detail_path"
								? "https://evil.example/phish"
								: "/jobs/cap_bad1/versions/1",
						assessment_state: "ready",
					};
					res.writeHead(200, { "content-type": "application/json" });
					res.end(JSON.stringify(receipt));
					return;
				}
				if (fault.mode === "receipt_assessment_state") {
					const parsed = JSON.parse(body.toString("utf8")) as { request_id: string };
					res.writeHead(201, { "content-type": "application/json" });
					res.end(
						JSON.stringify({
							schema_version: 1,
							request_id: parsed.request_id,
							result: "saved",
							posting_id: "cap_state1",
							version: 1,
							detail_path: "/jobs/cap_state1/versions/1",
							assessment_state: fault.state,
						}),
					);
					return;
				}
			}

			const forwardReq = http.request(
				{
					hostname: "127.0.0.1",
					port: hubPort,
					path: req.url,
					method: req.method,
					headers: { ...req.headers, host: `127.0.0.1:${hubPort}` },
				},
				(hubRes) => {
					const resChunks: Buffer[] = [];
					hubRes.on("data", (c: Buffer) => resChunks.push(c));
					hubRes.on("end", () => {
						if (
							isPost &&
							fault.mode === "drop_on_19_after_commit" &&
							seenJobIds.size >= 19
						) {
							req.socket.destroy();
							return;
						}
						res.writeHead(hubRes.statusCode ?? 502, hubRes.headers);
						res.end(Buffer.concat(resChunks));
					});
				},
			);
			forwardReq.on("error", () => res.destroy());
			forwardReq.end(body);
		});
	});
	await new Promise<void>((r) => proxyServer.listen(proxyPort, "127.0.0.1", () => r()));

	const queryDb = () =>
		JSON.parse(
			execFileSync(python, [
				"-c",
				`import json, sqlite3; db = sqlite3.connect(${JSON.stringify(join(storeDir, "history.sqlite"))}); ` +
					"print(json.dumps({" +
					"'postings': db.execute('SELECT COUNT(*) FROM capture_postings').fetchone()[0], " +
					"'versions': db.execute('SELECT COUNT(*) FROM capture_versions').fetchone()[0], " +
					"'max_ver': db.execute('SELECT MAX(current_version) FROM capture_postings').fetchone()[0], " +
					"'assessments': db.execute('SELECT COUNT(*) FROM capture_assessments').fetchone()[0], " +
					"'non_empty_explanations': db.execute(\"SELECT COUNT(*) FROM capture_assessments WHERE status='ready' AND length(trim(summary)) > 10 AND length(trim(details_json)) > 20\").fetchone()[0]" +
					"}))",
			]).toString("utf8"),
		) as {
			postings: number;
			versions: number;
			max_ver: number | null;
			assessments: number;
			non_empty_explanations: number;
		};

	return {
		tempRoot,
		storeDir,
		privateDir,
		hubPort,
		proxyPort,
		apiKey,
		setFault: (f) => {
			fault = f;
		},
		resetCounters: () => {
			postCount = 0;
			seenJobIds.clear();
		},
		getCounters: () => ({
			postCount,
			totalRequests,
			seenJobIds: Array.from(seenJobIds),
		}),
		queryDb,
		close: async () => {
			proxyServer.closeAllConnections?.();
			await new Promise<void>((r) => proxyServer.close(() => r()));
			hubProc.kill("SIGTERM");
			rmSync(tempRoot, { recursive: true, force: true });
		},
	};
}

interface SyntheticJob {
	id: string;
	title: string;
	employer: string;
	location: string;
	body: string;
}

function makeSyntheticJobs(count: number, idPrefix = 7100000000): SyntheticJob[] {
	return Array.from({ length: count }, (_, i) => {
		const id = String(idPrefix + i + 1);
		const isDev = i % 2 === 0;
		return {
			id,
			title: isDev
				? `Senior Python Backend Engineer #${i + 1}`
				: `Product Manager Payments #${i + 1}`,
			employer: `Fixture Corp ${i + 1}`,
			location: "Raleigh, NC",
			body: isDev
				? `Responsibilities: Build Python FastAPI services and PostgreSQL APIs for distributed systems in Raleigh, NC. Qualifications: 4+ years Python experience. H-1B transfers considered. Final paragraph sentinel: rq-e2e-tail-${id}.`
				: `Responsibilities: Own the B2B SaaS payments roadmap, backlog, user stories, acceptance criteria, and merchant onboarding UAT in Raleigh, NC. Qualifications: 4+ years product management experience. Final paragraph sentinel: rq-e2e-tail-${id}.`,
		};
	});
}

function renderRichFix5PostingPage(): string {
	const postedIso = new Date(Date.now() - 2 * 86_400_000).toISOString().slice(0, 10);
	return `<!doctype html><html lang="en"><head><meta charset="utf-8">
	<title>Senior Python Backend Engineer — Fix 5 Round-Trip</title>
	<meta property="og:site_name" content="Piedmont Forge">
	<script type="application/ld+json">${JSON.stringify({
		"@context": "https://schema.org",
		"@type": "JobPosting",
		title: "Senior Python Backend Engineer — Core APIs",
		hiringOrganization: { name: "Piedmont Forge" },
		jobLocation: [
			{ address: { addressLocality: "Raleigh", addressRegion: "NC", addressCountry: "US" } },
			{ address: { addressLocality: "Durham", addressRegion: "NC", addressCountry: "US" } },
		],
		jobLocationType: "TELECOMMUTE",
		applicantLocationRequirements: { name: "United States (NC, VA)" },
		datePosted: postedIso,
		employmentType: "FULL_TIME",
		identifier: { value: "fix5-905" },
		requisitionId: "REQ-905",
		url: "https://jobs.piedmont-forge.example.org/openings/fix5-905",
		baseSalary: {
			currency: "USD",
			value: { minValue: 155000, maxValue: 185000, unitText: "YEAR" },
		},
	})}</script>
	</head><body><main><article>
		<h1>Senior Python Backend Engineer — Core APIs</h1>
		<div class="employer-name">Piedmont Forge</div>
		<div class="job-location">Raleigh, NC; Durham, NC</div>
		<dl>
			<dt>Staffing Agency</dt><dd>Oak City Recruiting</dd>
			<dt>Department</dt><dd>Platform Engineering</dd>
			<dt>Team</dt><dd>Core APIs</dd>
			<dt>Job Family</dt><dd>Software Engineering</dd>
			<dt>Seniority</dt><dd>Senior (L5)</dd>
			<dt>Contract Duration</dt><dd>12-month contract-to-hire</dd>
			<dt>Schedule</dt><dd>Monday–Friday, 40 hours/week</dd>
			<dt>Work Model</dt><dd>Remote</dd>
			<dt>Time Zones</dt><dd>EST – CST</dd>
		</dl>
		<div hidden data-account-info="true">hidden-user-secret@example.com</div>
		<form action="/apply"><input value="hidden-form-value-999"></form>
		<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services. Although tagged remote, team works 3 days per week in office in Raleigh, NC.</p>
		<table><tr><th>Base</th><td>$155,000 to $185,000 per year</td></tr><tr><th>Bonus</th><td>15% annual performance bonus</td></tr><tr><th>Equity</th><td>0.15% RSU equity grant</td></tr></table>
		<h2>Benefits</h2>
		<ul><li>401(k) with 5% match</li><li>Full medical, dental, and vision</li></ul>
		<p>Must be legally authorized to work in the United States. H-1B transfers supported; U.S. citizenship not required. Unicode: café — résumé. Final paragraph sentinel: rq-e2e-fix5-tail-905.</p>
		<script>window.__evilExecuted = true;</script>
		<img src="https://tracker.invalid/pixel.gif" alt="">
		<a href="https://jobs.piedmont-forge.example.org/openings/fix5-905/apply">Apply now</a>
	</article></main></body></html>`;
}

function renderResultsPage(jobs: SyntheticJob[], baseOrigin: string): string {
	const listHtml = jobs
		.map(
			(j) =>
				`<li><a href="${baseOrigin}/jobs/view/${j.id}">${j.title} — ${j.employer}</a></li>`,
		)
		.join("");
	return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Synthetic 25-Job Results</title></head>
	<body><main><section aria-label="Results list"><ul>${listHtml}</ul></section></main></body></html>`;
}

function renderJobDetailPage(job: SyntheticJob): string {
	const postedIso = new Date(Date.now() - 2 * 86_400_000).toISOString().slice(0, 10);
	return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${job.title}</title>
	<script type="application/ld+json">${JSON.stringify({
		"@context": "https://schema.org",
		"@type": "JobPosting",
		title: job.title,
		hiringOrganization: { name: job.employer },
		jobLocation: [{ address: { addressLocality: "Raleigh", addressRegion: "NC" } }],
		datePosted: postedIso,
		identifier: { value: job.id },
		url: `https://jobs.example.org/openings/${job.id}`,
		description: `<p>${job.body}</p>`,
	})}</script>
	</head><body><main><article>
		<h1>${job.title}</h1>
		<div class="employer-name">${job.employer}</div>
		<div class="job-location">${job.location} · Hybrid</div>
		<p>${job.body}</p>
		<a href="https://jobs.example.org/openings/${job.id}/apply">Apply now</a>
	</article></main></body></html>`;
}

/**
 * Trigger the REAL production CaptureController event handler inside the E2E service worker.
 * ZERO duplicated fetch, toast, receipt, or batch accounting code exists in tests!
 */
async function triggerRealActionClick(sw: Worker, targetUrl: string): Promise<void> {
	await sw.evaluate(async (urlToFind) => {
		const ctrl = (
			globalThis as Record<string, unknown>
		).__RQ_E2E_CONTROLLER__ as {
			handleActionClick: (tab: chrome.tabs.Tab) => Promise<void>;
		};
		if (!ctrl) throw new Error("Real CaptureController not attached in E2E SW");
		const allTabs = await chrome.tabs.query({});
		const tab = allTabs.find((t) => t.url === urlToFind);
		if (!tab?.id) throw new Error(`Tab not found for ${urlToFind}`);
		await ctrl.handleActionClick(tab);
	}, targetUrl);
}

async function triggerRealSaveAll(
	sw: Worker,
	targetUrl: string,
): Promise<Record<string, unknown> | null> {
	return sw.evaluate(async (urlToFind) => {
		const ctrl = (
			globalThis as Record<string, unknown>
		).__RQ_E2E_CONTROLLER__ as {
			handleSaveAll: (
				tab: chrome.tabs.Tab,
			) => Promise<Record<string, unknown> | null>;
		};
		if (!ctrl) throw new Error("Real CaptureController not attached in E2E SW");
		const allTabs = await chrome.tabs.query({});
		const tab = allTabs.find((t) => t.url === urlToFind);
		if (!tab?.id) throw new Error(`Tab not found for ${urlToFind}`);
		return ctrl.handleSaveAll(tab);
	}, targetUrl);
}

async function readToastText(page: import("@playwright/test").Page): Promise<string> {
	return page.evaluate(() => {
		const host = document.getElementById("rolequarry-chrome-status-host");
		return host?.shadowRoot?.textContent?.replace(/\s+/g, " ").trim() ?? "";
	});
}

async function waitForAssessments(
	hub: DisposableHubEnv,
	expectedAssessments: number,
	timeoutMs = 15_000,
): Promise<ReturnType<DisposableHubEnv["queryDb"]>> {
	const deadline = Date.now() + timeoutMs;
	let latest = hub.queryDb();
	while (Date.now() < deadline) {
		latest = hub.queryDb();
		if (
			latest.assessments >= expectedAssessments &&
			latest.non_empty_explanations >= expectedAssessments
		) {
			return latest;
		}
		await new Promise((r) => setTimeout(r, 150));
	}
	return latest;
}

test.describe("RoleQuarry for Chrome real-path E2E (Fix 2, Fix 4, Fix 5, Fix 7)", () => {
	test.beforeAll(() => {
		if (!existsSync(PROD_EXTENSION_DIR) || !existsSync(E2E_EXTENSION_DIR)) {
			throw new Error("Run `pnpm build && pnpm build:e2e` before E2E tests.");
		}
	});

	test("1. production build manifest has zero E2E hooks/permissions, registers real action & contextMenu listeners, and boots cleanly", async () => {
		const manifest = JSON.parse(
			readFileSync(join(PROD_EXTENSION_DIR, "manifest.json"), "utf8"),
		) as Record<string, unknown>;
		expect(manifest.manifest_version).toBe(3);
		expect(manifest.name).toBe("RoleQuarry for Chrome");
		expect(
			(manifest.action as Record<string, unknown>)?.default_popup,
		).toBeUndefined();
		expect(manifest.content_scripts).toBeUndefined();
		expect(manifest.host_permissions).toBeUndefined();
		expect(existsSync(join(PROD_EXTENSION_DIR, "permission.html"))).toBe(true);

		const prodBg = readFileSync(
			join(PROD_EXTENSION_DIR, "background.js"),
			"utf8",
		);
		expect(prodBg).not.toContain("__RQ_E2E_CONTROLLER__");

		const prodProfile = mkdtempSync(join(tmpdir(), "rq-prod-chrome-"));
		try {
			const ctx = await chromium.launchPersistentContext(prodProfile, {
				headless: false,
				args: [
					`--disable-extensions-except=${PROD_EXTENSION_DIR}`,
					`--load-extension=${PROD_EXTENSION_DIR}`,
					"--no-first-run",
					"--no-default-browser-check",
				],
			});
			const sw =
				ctx.serviceWorkers()[0] ?? (await ctx.waitForEvent("serviceworker"));
			const extId = new URL(sw.url()).host;

			// Verify REAL production action & contextMenus listener registration!
			const listenerState = await sw.evaluate(() => ({
				hasActionListener: chrome.action.onClicked.hasListeners(),
				hasContextMenuListener: chrome.contextMenus.onClicked.hasListeners(),
			}));
			expect(listenerState).toEqual({
				hasActionListener: true,
				hasContextMenuListener: true,
			});

			const optPage = await ctx.newPage();
			await optPage.goto(`chrome-extension://${extId}/options.html`);
			await expect(optPage.locator("h1")).toContainText("RoleQuarry for Chrome");
			await expect(optPage.locator("#site-perms-heading")).toContainText(
				"Optional job-site permissions",
			);

			const permPage = await ctx.newPage();
			await permPage.goto(`chrome-extension://${extId}/permission.html`);
			await expect(permPage.locator("#expired-heading")).toBeVisible();
			await ctx.close();
		} finally {
			rmSync(prodProfile, { recursive: true, force: true });
		}
	});

	test("2. real production controller: Options setup, Fix 5 full-field single save, dead-source hub readback, and full error + assessment-state matrix", async () => {
		const hub = await startDisposableHub();
		const boardPort = await getFreePort();
		const boardOrigin = `http://127.0.0.1:${boardPort}`;
		let boardServer = http.createServer((_req, res) => {
			res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
			res.end(renderRichFix5PostingPage());
		});
		await new Promise<void>((r) => boardServer.listen(boardPort, "127.0.0.1", () => r()));
		const profileDir = mkdtempSync(join(tmpdir(), "rq-e2e-single-"));

		try {
			const ctx = await chromium.launchPersistentContext(profileDir, {
				headless: false,
				args: [
					`--disable-extensions-except=${E2E_EXTENSION_DIR}`,
					`--load-extension=${E2E_EXTENSION_DIR}`,
					"--no-first-run",
					"--no-default-browser-check",
				],
			});
			const sw =
				ctx.serviceWorkers()[0] ?? (await ctx.waitForEvent("serviceworker"));
			const extId = new URL(sw.url()).host;

			// Configure through real Options UI (HEAD check adds 0 rows)
			const optPage = await ctx.newPage();
			await optPage.goto(`chrome-extension://${extId}/options.html`);
			await optPage.fill("#hub-url", `http://127.0.0.1:${hub.proxyPort}`);
			await optPage.fill("#api-key", hub.apiKey);
			await optPage.click("#test-btn");
			await expect(optPage.locator("#status-box")).toContainText("no job was saved");
			expect(hub.queryDb().postings).toBe(0);

			await optPage.click("#save-btn");
			await expect(optPage.locator("#status-box")).toContainText("Settings saved");
			await optPage.reload();
			await expect(optPage.locator("#api-key")).toHaveAttribute("type", "password");
			await expect(optPage.locator("#configured-url")).toContainText(
				`http://127.0.0.1:${hub.proxyPort}`,
			);

			// Single save via REAL production CaptureController.handleActionClick!
			const jobUrl = `${boardOrigin}/openings/fix5-905`;
			const jobPage = await ctx.newPage();
			await jobPage.goto(jobUrl);
			await triggerRealActionClick(sw, jobUrl);

			await expect(jobPage.locator("#rolequarry-chrome-status-host")).toBeAttached();
			const savedToast = await readToastText(jobPage);
			expect(savedToast).toContain("Saved");
			expect(savedToast).toContain("Senior Python Backend Engineer");
			expect(hub.queryDb().postings).toBe(1);

			// Shut down job board server (source is completely GONE!)
			boardServer.closeAllConnections?.();
			await new Promise<void>((r) => boardServer.close(() => r()));

			// Verify archived posting, ALL Fix 5 fields, BOTH profile assessments, and ZERO external requests!
			await waitForAssessments(hub, 2);
			const hubPage = await ctx.newPage();
			const externalRequests: string[] = [];
			hubPage.on("request", (req) => {
				const u = req.url();
				if (
					!u.startsWith(`http://127.0.0.1:${hub.hubPort}`) &&
					!u.startsWith("data:") &&
					!u.startsWith("blob:")
				) {
					externalRequests.push(u);
				}
			});
			await hubPage.goto(`http://127.0.0.1:${hub.hubPort}/`);
			await hubPage.fill('input[name="q"]', "rq-e2e-fix5-tail-905");
			await hubPage.click('button[type="submit"]');
			await expect(hubPage.locator("#list article")).toHaveCount(1);
			await hubPage.locator("#list article .title").click();
			await expect(hubPage.locator("#detail")).toBeVisible();
			await expect(hubPage.locator("#formatted")).toContainText("rq-e2e-fix5-tail-905");
			await expect(hubPage.locator("#capture-meta")).toContainText("Oak City Recruiting");
			await expect(hubPage.locator("#capture-meta")).toContainText("Core APIs");
			await expect(hubPage.locator("#capture-meta")).toContainText("12-month contract-to-hire");
			await expect(hubPage.locator("#capture-meta")).toContainText("15% annual performance bonus");
			await expect(hubPage.locator("#capture-meta")).toContainText("RSU equity grant");
			await expect(hubPage.locator("#capture-meta")).not.toContainText("hidden-user-secret");
			await expect(hubPage.locator("#formatted")).not.toContainText("hidden-user-secret");
			await expect(hubPage.locator("#capture-fit .assess-card")).toHaveCount(2);
			expect(externalRequests).toEqual([]);

			// Controlled fault matrix via REAL production CaptureController.handleActionClick!
			boardServer = http.createServer((_req, res) => {
				res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
				res.end(renderRichFix5PostingPage());
			});
			await new Promise<void>((r) => boardServer.listen(boardPort, "127.0.0.1", () => r()));
			await jobPage.reload();

			// Negative HTTP errors must NEVER create DB rows or show "Saved"
			for (const fault of [
				{ mode: "status", status: 401 } as ProxyFault,
				{ mode: "status", status: 403 } as ProxyFault,
				{ mode: "status", status: 413 } as ProxyFault,
				{ mode: "status", status: 422, body: { error: { code: "incomplete_capture", message: "Incomplete", recovery: "Retry" } } } as ProxyFault,
				{ mode: "status", status: 429 } as ProxyFault,
				{ mode: "status", status: 503 } as ProxyFault,
				{ mode: "html_200" } as ProxyFault,
				{ mode: "bad_receipt", mutate: "request_id" } as ProxyFault,
				{ mode: "bad_receipt", mutate: "schema_version" } as ProxyFault,
				{ mode: "bad_receipt", mutate: "detail_path" } as ProxyFault,
			]) {
				hub.setFault(fault);
				await triggerRealActionClick(sw, jobUrl);
				const toast = await readToastText(jobPage);
				expect(toast).not.toContain("Saved “");
				expect(hub.queryDb().postings).toBe(1);
			}

			// Non-ready assessment_state receipts MUST NOT say "both profile assessments complete"!
			for (const state of ["pending", "partial", "failed", "unavailable"] as const) {
				hub.setFault({ mode: "receipt_assessment_state", state });
				await triggerRealActionClick(sw, jobUrl);
				const toast = await readToastText(jobPage);
				expect(toast).not.toContain("both profile assessments complete");
			}

			// Offline-before-start Save All opens ZERO temp tabs!
			hub.setFault({ mode: "offline" });
			const tabsBefore = ctx.pages().length;
			const offlineSummary = await triggerRealSaveAll(sw, jobUrl);
			expect(offlineSummary).toBeNull();
			expect(ctx.pages().length).toBe(tabsBefore);
			expect(await readToastText(jobPage)).toContain("hub unavailable");

			await ctx.close();
		} finally {
			boardServer.closeAllConnections?.();
			boardServer.close();
			await hub.close();
			rmSync(profileDir, { recursive: true, force: true });
		}
	});

	for (const scenario of [
		{
			name: "3. mandatory 25-job interruption on fresh hub: drop #19 BEFORE commit -> 18 rows -> Chrome restart -> manual retry -> 25/25/50",
			fault: "drop_on_19_before_commit" as const,
			expectedRowsBeforeRetry: 18,
			idPrefix: 7200000000,
		},
		{
			name: "4. mandatory 25-job interruption on fresh hub: drop #19 AFTER commit -> 19 rows -> Chrome restart -> manual retry -> 25/25/50",
			fault: "drop_on_19_after_commit" as const,
			expectedRowsBeforeRetry: 19,
			idPrefix: 7300000000,
		},
	]) {
		test(scenario.name, async () => {
			// Fresh isolated 0-row disposable hub for EACH interruption run!
			const hub = await startDisposableHub();
			expect(hub.queryDb().postings).toBe(0);

			const jobs = makeSyntheticJobs(25, scenario.idPrefix);
			const boardPort = await getFreePort();
			const boardOrigin = `http://127.0.0.1:${boardPort}`;
			const boardServer = http.createServer((req, res) => {
				const u = req.url ?? "/";
				const m = /^\/jobs\/view\/(\d+)/.exec(u);
				res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
				if (m?.[1]) {
					const found = jobs.find((j) => j.id === m[1]);
					res.end(found ? renderJobDetailPage(found) : "<h1>Not Found</h1>");
					return;
				}
				res.end(renderResultsPage(jobs, boardOrigin));
			});
			await new Promise<void>((r) => boardServer.listen(boardPort, "127.0.0.1", () => r()));
			const profileDir = mkdtempSync(join(tmpdir(), `rq-e2e-${scenario.fault}-`));
			const launchArgs = [
				`--disable-extensions-except=${E2E_EXTENSION_DIR}`,
				`--load-extension=${E2E_EXTENSION_DIR}`,
				"--no-first-run",
				"--no-default-browser-check",
			];

			try {
				const ctx = await chromium.launchPersistentContext(profileDir, {
					headless: false,
					args: launchArgs,
				});
				const sw =
					ctx.serviceWorkers()[0] ?? (await ctx.waitForEvent("serviceworker"));
				const extId = new URL(sw.url()).host;

				// Setup via Options UI
				const optPage = await ctx.newPage();
				await optPage.goto(`chrome-extension://${extId}/options.html`);
				await optPage.fill("#hub-url", `http://127.0.0.1:${hub.proxyPort}`);
				await optPage.fill("#api-key", hub.apiKey);
				await optPage.click("#save-btn");
				await expect(optPage.locator("#status-box")).toContainText("Settings saved");
				await optPage.close();

				// Run REAL production CaptureController.handleSaveAll with fault on #19!
				const resultsUrl = `${boardOrigin}/jobs/search/?keywords=python`;
				const resultsPage = await ctx.newPage();
				await resultsPage.goto(resultsUrl);

				hub.resetCounters();
				hub.setFault({ mode: scenario.fault });
				const summary = await triggerRealSaveAll(sw, resultsUrl);

				expect(summary).toMatchObject({
					total: 25,
					saved: 18,
					updated: 0,
					alreadySaved: 0,
					unconfirmed: 1,
					unattempted: 6,
				});
				// Jobs 20-25 were NEVER submitted!
				const seenBeforeRetry = hub.getCounters().seenJobIds;
				expect(seenBeforeRetry).toHaveLength(19);
				for (const skippedJob of jobs.slice(19)) {
					expect(seenBeforeRetry).not.toContain(skippedJob.id);
				}
				// Exact DB rows before retry: 18 (drop before commit) or 19 (drop after commit)!
				expect(hub.queryDb().postings).toBe(scenario.expectedRowsBeforeRetry);

				// Verify visible Shadow DOM summary toast & zero stranded temp tabs & zero cached postings in storage!
				const toastText = await readToastText(resultsPage);
				expect(toastText).toContain("18/25 confirmed");
				expect(toastText).toContain("1 unconfirmed");
				expect(toastText).toContain("6 unattempted");
				const openTabs = await sw.evaluate(() => chrome.tabs.query({}));
				expect(openTabs.filter((t) => t.url?.includes("/jobs/view/"))).toHaveLength(0);
				const storageKeys = await sw.evaluate(async () =>
					Object.keys(await chrome.storage.local.get(null)),
				);
				expect(storageKeys).toEqual(["rq_connection_settings"]);

				// Restore connectivity -> ZERO automatic uploads!
				hub.setFault({ mode: "forward" });
				const reqsBeforeReconnect = hub.getCounters().totalRequests;
				await new Promise((r) => setTimeout(r, 800));
				expect(hub.getCounters().totalRequests).toBe(reqsBeforeReconnect);

				// Restart Chrome on same profile -> ZERO automatic uploads!
				await ctx.close();
				const restarted = await chromium.launchPersistentContext(profileDir, {
					headless: false,
					args: launchArgs,
				});
				const sw2 =
					restarted.serviceWorkers()[0] ??
					(await restarted.waitForEvent("serviceworker"));
				await new Promise((r) => setTimeout(r, 1200));
				expect(hub.getCounters().totalRequests).toBe(reqsBeforeReconnect);

				// Explicit manual rerun via REAL production CaptureController.handleSaveAll!
				const retryPage = await restarted.newPage();
				await retryPage.goto(resultsUrl);
				const retrySummary = await triggerRealSaveAll(sw2, resultsUrl);
				const confirmedAfterRetry =
					Number(retrySummary?.saved ?? 0) +
					Number(retrySummary?.alreadySaved ?? 0);
				expect(confirmedAfterRetry).toBe(25);
				expect(retrySummary?.unconfirmed).toBe(0);
				expect(retrySummary?.unattempted).toBe(0);

				// Verify exact SQLite counts + non-empty assessment contents for ALL 50 version/profile rows!
				const finalDb = await waitForAssessments(hub, 50);
				expect(finalDb).toEqual({
					postings: 25,
					versions: 25,
					max_ver: 1,
					assessments: 50,
					non_empty_explanations: 50,
				});

				await restarted.close();
			} finally {
				boardServer.closeAllConnections?.();
				boardServer.close();
				await hub.close();
				rmSync(profileDir, { recursive: true, force: true });
			}
		});
	}

	test("5. Fix 7 embedded iframe E2E: same-origin child capture with decoys, clean-profile cross-origin permission prompt & cancel, and two-origin post-grant child extraction", async () => {
		const hub = await startDisposableHub();
		const parentPort = await getFreePort();
		const childPort = await getFreePort();
		const parentOrigin = `http://127.0.0.1:${parentPort}`;
		const crossOrigin = `http://localhost:${childPort}`;
		const postedIso = new Date(Date.now() - 1 * 86_400_000).toISOString().slice(0, 10);

		const makeIframeJobHtml = (id: string, sentinel: string) => `<!doctype html>
		<html lang="en"><head><meta charset="utf-8"><title>Embedded Role ${id}</title>
		<script type="application/ld+json">${JSON.stringify({
			"@context": "https://schema.org",
			"@type": "JobPosting",
			title: `Embedded Python Engineer ${id}`,
			hiringOrganization: { name: "Embedded ATS Corp" },
			jobLocation: [{ address: { addressLocality: "Raleigh", addressRegion: "NC" } }],
			datePosted: postedIso,
			identifier: { value: id },
			url: `https://jobs.embedded-ats.example.org/openings/${id}`,
			description: `<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services inside embedded frame. Qualifications: 4+ years Python. Child-only sentinel: ${sentinel}.</p>`,
		})}</script>
		</head><body><main>
			<h1>Embedded Python Engineer ${id}</h1>
			<div class="company-name">Embedded ATS Corp</div>
			<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services inside embedded frame. Qualifications: 4+ years Python. Child-only sentinel: ${sentinel}.</p>
		</main></body></html>`;

		const parentServer = http.createServer((req, res) => {
			res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
			if (req.url === "/decoy-analytics") {
				res.end("<html><body><p>Analytics pixel widget</p></body></html>");
				return;
			}
			if (req.url === "/embed/same-origin-job") {
				res.end(makeIframeJobHtml("so-701", "rq-iframe-same-origin-701"));
				return;
			}
			if (req.url === "/careers/same-origin") {
				res.end(`<!doctype html><html><body>
					<h1>Careers Wrapper</h1>
					<iframe title="Analytics" src="${parentOrigin}/decoy-analytics"></iframe>
					<iframe title="Job Application Board" src="${parentOrigin}/embed/same-origin-job" width="800" height="600"></iframe>
				</body></html>`);
				return;
			}
			// Cross-origin wrapper pointing to http://localhost:<childPort>
			res.end(`<!doctype html><html><body>
				<h1>Employer Careers Portal</h1>
				<iframe title="Analytics" src="${parentOrigin}/decoy-analytics"></iframe>
				<iframe title="Embedded ATS Job" src="${crossOrigin}/embed/job-702" width="800" height="600"></iframe>
			</body></html>`);
		});
		const childServer = http.createServer((_req, res) => {
			res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
			res.end(makeIframeJobHtml("xo-702", "rq-iframe-cross-origin-702"));
		});
		await new Promise<void>((r) => parentServer.listen(parentPort, "127.0.0.1", () => r()));
		await new Promise<void>((r) => childServer.listen(childPort, "127.0.0.1", () => r()));

		const profile1 = mkdtempSync(join(tmpdir(), "rq-e2e-iframe-clean-"));
		const profile2 = mkdtempSync(join(tmpdir(), "rq-e2e-iframe-granted-"));
		const xOriginExtDir = mkdtempSync(join(tmpdir(), "rq-e2e-ext-xorigin-"));

		try {
			// Part A: Clean profile where http://localhost/* is NOT granted!
			const ctx1 = await chromium.launchPersistentContext(profile1, {
				headless: false,
				args: [
					`--disable-extensions-except=${E2E_EXTENSION_DIR}`,
					`--load-extension=${E2E_EXTENSION_DIR}`,
					"--no-first-run",
					"--no-default-browser-check",
				],
			});
			const sw1 =
				ctx1.serviceWorkers()[0] ?? (await ctx1.waitForEvent("serviceworker"));
			const extId1 = new URL(sw1.url()).host;

			const opt1 = await ctx1.newPage();
			await opt1.goto(`chrome-extension://${extId1}/options.html`);
			await opt1.fill("#hub-url", `http://127.0.0.1:${hub.proxyPort}`);
			await opt1.fill("#api-key", hub.apiKey);
			await opt1.click("#save-btn");
			await expect(opt1.locator("#status-box")).toContainText("Settings saved");

			// A1: Same-origin embedded iframe with decoy -> ONE click extracts child-only text, 1 POST!
			const sameOriginUrl = `${parentOrigin}/careers/same-origin`;
			const soPage = await ctx1.newPage();
			await soPage.goto(sameOriginUrl);
			hub.resetCounters();
			await triggerRealActionClick(sw1, sameOriginUrl);
			expect(hub.getCounters().postCount).toBe(1);
			expect(hub.queryDb().postings).toBe(1);
			expect(await readToastText(soPage)).toContain("Saved");

			// A2: Cross-origin iframe (http://localhost) with permission ABSENT -> real permission.html opens -> Cancel -> 0 new POSTs & direct link shown!
			const crossOriginUrl = `${parentOrigin}/careers/cross-origin`;
			const xoPage = await ctx1.newPage();
			await xoPage.goto(crossOriginUrl);
			hub.resetCounters();

			const permTabPromise = ctx1.waitForEvent("page", (p) =>
				p.url().includes("permission.html?token="),
			);
			const clickPromise = triggerRealActionClick(sw1, crossOriginUrl);
			const permTab = await permTabPromise;
			await expect(permTab.locator("#perm-host")).toContainText("localhost");
			await expect(permTab.locator("#perm-origin")).toContainText("http://localhost/*");
			await expect(permTab.locator("#direct-link")).toHaveAttribute(
				"href",
				`${crossOrigin}/embed/job-702`,
			);
			await permTab.click("#cancel-btn");
			await clickPromise;

			expect(hub.getCounters().postCount).toBe(0);
			expect(hub.queryDb().postings).toBe(1);
			expect(await readToastText(xoPage)).toContain("Cancelled");
			await ctx1.close();

			// Part B: Two-origin post-grant extraction (127.0.0.1 parent + localhost child + decoy)
			// Clone E2E build to temp dir with http://localhost/* granted strictly to verify real Chromium cross-origin frame extraction.
			cpSync(E2E_EXTENSION_DIR, xOriginExtDir, { recursive: true });
			const mPath = join(xOriginExtDir, "manifest.json");
			const mObj = JSON.parse(readFileSync(mPath, "utf8")) as {
				host_permissions: string[];
			};
			mObj.host_permissions = ["http://127.0.0.1/*", "http://localhost/*"];
			writeFileSync(mPath, JSON.stringify(mObj, null, 2));

			const ctx2 = await chromium.launchPersistentContext(profile2, {
				headless: false,
				args: [
					`--disable-extensions-except=${xOriginExtDir}`,
					`--load-extension=${xOriginExtDir}`,
					"--no-first-run",
					"--no-default-browser-check",
				],
			});
			const sw2 =
				ctx2.serviceWorkers()[0] ?? (await ctx2.waitForEvent("serviceworker"));
			const extId2 = new URL(sw2.url()).host;

			const opt2 = await ctx2.newPage();
			await opt2.goto(`chrome-extension://${extId2}/options.html`);
			await opt2.fill("#hub-url", `http://127.0.0.1:${hub.proxyPort}`);
			await opt2.fill("#api-key", hub.apiKey);
			await opt2.click("#save-btn");
			await expect(opt2.locator("#status-box")).toContainText("Settings saved");

			const xoPage2 = await ctx2.newPage();
			await xoPage2.goto(crossOriginUrl);
			hub.resetCounters();
			await triggerRealActionClick(sw2, crossOriginUrl);

			// Exactly ONE POST with child-only cross-origin sentinel & parent wrapper provenance!
			expect(hub.getCounters().postCount).toBe(1);
			expect(hub.queryDb().postings).toBe(2);
			expect(await readToastText(xoPage2)).toContain("Saved");

			// Confirm child-only sentinel is searchable in RoleQuarry hub!
			const searchRes = (await (
				await fetch(
					`http://127.0.0.1:${hub.hubPort}/api/search?q=rq-iframe-cross-origin-702`,
				)
			).json()) as Array<{ title?: string; layer?: string }>;
			expect(searchRes).toHaveLength(1);
			expect(searchRes[0]?.title).toContain("Embedded Python Engineer xo-702");
			expect(searchRes[0]?.layer).toBe("Browser");
			await ctx2.close();
		} finally {
			parentServer.closeAllConnections?.();
			parentServer.close();
			childServer.closeAllConnections?.();
			childServer.close();
			await hub.close();
			rmSync(profile1, { recursive: true, force: true });
			rmSync(profile2, { recursive: true, force: true });
			rmSync(xOriginExtDir, { recursive: true, force: true });
		}
	});
});
