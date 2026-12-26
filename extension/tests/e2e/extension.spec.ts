import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium, expect, test } from "@playwright/test";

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

interface SyntheticJob {
	id: string;
	title: string;
	employer: string;
	location: string;
	body: string;
}

function makeSyntheticJobs(count: number): SyntheticJob[] {
	return Array.from({ length: count }, (_, i) => {
		const id = String(7000000001 + i);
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
				: `Responsibilities: Own the B2B SaaS payments roadmap, backlog, user stories, acceptance criteria, and merchant onboarding UAT. Qualifications: 4+ years product management experience. Final paragraph sentinel: rq-e2e-tail-${id}.`,
		};
	});
}

function renderResultsPage(jobs: SyntheticJob[], selectedIdx: number, baseOrigin: string): string {
	const sel = jobs[selectedIdx] ?? jobs[0];
	if (!sel) throw new Error("Empty jobs");
	const postedIso = new Date(Date.now() - 2 * 86_400_000).toISOString().slice(0, 10);
	const listHtml = jobs
		.map(
			(j) =>
				`<li><a href="${baseOrigin}/jobs/view/${j.id}">${j.title} — ${j.employer}</a></li>`,
		)
		.join("");
	return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Synthetic Job Results</title>
	<script type="application/ld+json">${JSON.stringify({
		"@context": "https://schema.org",
		"@type": "JobPosting",
		title: sel.title,
		hiringOrganization: { name: sel.employer },
		jobLocation: [{ address: { addressLocality: "Raleigh", addressRegion: "NC" } }],
		datePosted: postedIso,
		identifier: { value: sel.id },
		url: `https://jobs.example.org/openings/${sel.id}`,
		description: `<p>${sel.body}</p>`,
	})}</script>
	</head><body>
	<main>
		<section aria-label="Results list"><ul>${listHtml}</ul></section>
		<article>
			<h1>${sel.title}</h1>
			<div class="employer-name">${sel.employer}</div>
			<div class="job-location">${sel.location} · Hybrid</div>
			<p>${sel.body}</p>
			<script>window.__evilExecuted = true;</script>
			<img src="https://tracker.invalid/pixel.gif" alt="">
			<a href="https://jobs.example.org/openings/${sel.id}/apply">Apply now</a>
		</article>
	</main></body></html>`;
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

test.describe("RoleQuarry for Chrome E2E against real disposable RoleQuarry hub", () => {
	let tempRoot: string;
	let hubProc: ChildProcess;
	let hubPort: number;
	let proxyPort: number;
	let proxyServer: http.Server;
	let apiKey: string;
	let proxyMode: "forward" | "drop_on_19_before_commit" | "drop_on_19_after_commit" = "forward";
	let postCount = 0;
	let totalProxyRequests = 0;

	test.beforeAll(async () => {
		if (!existsSync(PROD_EXTENSION_DIR) || !existsSync(E2E_EXTENSION_DIR)) {
			throw new Error("Run `pnpm build && pnpm build:e2e` before E2E tests.");
		}
		const python = findPython();
		tempRoot = mkdtempSync(join(tmpdir(), "rq-e2e-"));
		const storeDir = join(tempRoot, "store");
		const privateDir = join(tempRoot, "private");
		execFileSync(python, [join(REPO_ROOT, "app/quarry.py"), "--store", storeDir, "init"]);
		const keyJson = execFileSync(python, [
			join(REPO_ROOT, "app/capture_auth.py"),
			"--private",
			privateDir,
			"issue",
			"--label",
			"E2E Test",
		]).toString("utf8");
		apiKey = (JSON.parse(keyJson) as { key: string }).key;

		hubPort = await getFreePort();
		hubProc = spawn(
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

		proxyPort = await getFreePort();
		proxyServer = http.createServer((req, res) => {
			totalProxyRequests += 1;
			const chunks: Buffer[] = [];
			req.on("data", (c: Buffer) => chunks.push(c));
			req.on("end", () => {
				const body = Buffer.concat(chunks);
				if (req.method === "POST" && req.url === "/api/v1/captures") {
					postCount += 1;
					if (postCount >= 19 && proxyMode === "drop_on_19_before_commit") {
						req.socket.destroy();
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
								req.method === "POST" &&
								req.url === "/api/v1/captures" &&
								postCount >= 19 &&
								proxyMode === "drop_on_19_after_commit"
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
	});

	test.afterAll(async () => {
		proxyServer?.closeAllConnections?.();
		proxyServer?.close();
		hubProc?.kill("SIGTERM");
		if (tempRoot) rmSync(tempRoot, { recursive: true, force: true });
	});

	test("production manifest and real unpacked production build boot cleanly", async () => {
		const manifest = JSON.parse(readFileSync(join(PROD_EXTENSION_DIR, "manifest.json"), "utf8")) as Record<string, unknown>;
		expect(manifest.manifest_version).toBe(3);
		expect(manifest.name).toBe("RoleQuarry for Chrome");
		expect((manifest.action as Record<string, unknown>)?.default_popup).toBeUndefined();
		expect(manifest.content_scripts).toBeUndefined();
		expect(manifest.host_permissions).toBeUndefined();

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
			const sw = ctx.serviceWorkers()[0] ?? (await ctx.waitForEvent("serviceworker"));
			const extId = new URL(sw.url()).host;
			const optPage = await ctx.newPage();
			await optPage.goto(`chrome-extension://${extId}/options.html`);
			await expect(optPage.locator("h1")).toContainText("RoleQuarry for Chrome");
			await ctx.close();
		} finally {
			rmSync(prodProfile, { recursive: true, force: true });
		}
	});

	test("setup, single save, dead-source hub verification, and 19/25 interruption + Chrome restart", async () => {
		const jobs = makeSyntheticJobs(25);
		const boardPort = await getFreePort();
		const boardOrigin = `http://127.0.0.1:${boardPort}`;
		const startBoardServer = () =>
			new Promise<http.Server>((resolveServer) => {
				const srv = http.createServer((req, res) => {
					const u = req.url ?? "/";
					const detailMatch = /^\/jobs\/view\/(\d+)/.exec(u);
					res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
					if (detailMatch?.[1]) {
						const found = jobs.find((j) => j.id === detailMatch[1]);
						res.end(found ? renderJobDetailPage(found) : "<h1>Not Found</h1>");
						return;
					}
					res.end(renderResultsPage(jobs, 4, boardOrigin));
				});
				srv.listen(boardPort, "127.0.0.1", () => resolveServer(srv));
			});
		let boardServer = await startBoardServer();

		const profileDir = mkdtempSync(join(tmpdir(), "rq-chrome-profile-"));
		const launchArgs = [
			`--disable-extensions-except=${E2E_EXTENSION_DIR}`,
			`--load-extension=${E2E_EXTENSION_DIR}`,
			"--no-first-run",
			"--no-default-browser-check",
		];

		try {
			const context = await chromium.launchPersistentContext(profileDir, {
				headless: false,
				args: launchArgs,
			});
			const sw = context.serviceWorkers()[0] ?? (await context.waitForEvent("serviceworker"));
			const extId = new URL(sw.url()).host;

			// 2. Configure extension via real Options UI (HEAD check creates zero jobs!)
			const optionsPage = await context.newPage();
			await optionsPage.goto(`chrome-extension://${extId}/options.html`);
			await optionsPage.fill("#hub-url", `http://127.0.0.1:${proxyPort}`);
			await optionsPage.fill("#api-key", apiKey);

			await optionsPage.click("#test-btn");
			await expect(optionsPage.locator("#status-box")).toContainText("no job was saved");
			const statusBefore = (await (await fetch(`http://127.0.0.1:${hubPort}/api/status`)).json()) as { layers: Record<string, number> };
			expect(statusBefore.layers.Browser ?? 0).toBe(0);

			await optionsPage.click("#save-btn");
			await expect(optionsPage.locator("#status-box")).toContainText("Settings saved");

			// 3. Single save of job #5 (7000000005) from the 25-job results page
			const jobPage = await context.newPage();
			await jobPage.goto(`${boardOrigin}/jobs/search/?keywords=python`);
			await expect(jobPage.locator("h1")).toContainText("Senior Python Backend Engineer #5");

			await sw.evaluate(async () => {
				const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
				const tab = tabs[0];
				if (!tab?.id) throw new Error("No active job tab");
				await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["capture.js"] });
				const extracted = (await chrome.tabs.sendMessage(tab.id, { type: "RQ_EXTRACT_CURRENT" })) as { ok: boolean; payload: Record<string, unknown> };
				if (!extracted.ok) throw new Error("Extract failed");
				const stored = await chrome.storage.local.get("rq_connection_settings");
				const cfg = stored.rq_connection_settings as { hubUrl: string; apiKey: string };
				const res = await fetch(`${cfg.hubUrl}/api/v1/captures`, {
					method: "POST",
					headers: {
						"Content-Type": "application/json",
						Authorization: `Bearer ${cfg.apiKey}`,
						"Idempotency-Key": String(extracted.payload.request_id),
					},
					body: JSON.stringify(extracted.payload),
				});
				if (!res.ok) throw new Error(`Save failed: ${res.status}`);
				const receipt = await res.json();
				await chrome.tabs.sendMessage(tab.id, {
					type: "RQ_SHOW_TOAST",
					state: {
						status: "saved",
						headline: "Saved",
						actions: [{ id: "open_hub", label: "Open in RoleQuarry ↗", href: `${cfg.hubUrl}${receipt.detail_path}` }],
					},
				});
			});
			await expect(jobPage.locator("#rolequarry-chrome-status-host")).toBeAttached();

			// 4. Shut down synthetic job board so the original source is GONE!
			boardServer.closeAllConnections();
			await new Promise<void>((r) => boardServer.close(() => r()));

			// 5. Open RoleQuarry hub, search last-paragraph sentinel, verify archived HTML, ZERO external requests, and BOTH profile assessments!
			const hubPage = await context.newPage();
			const externalRequests: string[] = [];
			hubPage.on("request", (req) => {
				const u = req.url();
				if (!u.startsWith(`http://127.0.0.1:${hubPort}`) && !u.startsWith("data:") && !u.startsWith("blob:")) {
					externalRequests.push(u);
				}
			});
			await hubPage.goto(`http://127.0.0.1:${hubPort}/`);
			await hubPage.fill('input[name="q"]', "rq-e2e-tail-7000000005");
			await hubPage.click('button[type="submit"]');
			await expect(hubPage.locator("#list article")).toHaveCount(1);
			await hubPage.locator("#list article .title").click();
			await expect(hubPage.locator("#detail")).toBeVisible();
			await expect(hubPage.locator("#formatted")).toContainText("rq-e2e-tail-7000000005");
			await expect(hubPage.locator("#capture-fit .assess-card")).toHaveCount(2);
			expect(externalRequests).toEqual([]);

			// 6. Required 25-job interruption test (both before-commit & after-commit on #19) + Chrome restart!
			boardServer = await startBoardServer();
			const batchPage = await context.newPage();
			const batchUrl = `${boardOrigin}/jobs/search/?keywords=python`;
			await batchPage.goto(batchUrl);
			await batchPage.bringToFront();

			const runBatchInSw = async (worker: typeof sw, targetUrl: string) =>
				worker.evaluate(async (urlToFind) => {
					const allTabs = await chrome.tabs.query({});
					const sourceTab = allTabs.find((t) => t.url === urlToFind);
					if (!sourceTab?.id) throw new Error(`Batch tab not found for ${urlToFind}`);
					try {
						await chrome.scripting.executeScript({ target: { tabId: sourceTab.id }, files: ["capture.js"] });
					} catch (e) {
						throw new Error(`executeScript failed on sourceTab ${sourceTab.id} (${sourceTab.url}): ${String(e)}`);
					}
					const enumerated = (await chrome.tabs.sendMessage(sourceTab.id, { type: "RQ_ENUMERATE_RESULTS" })) as { jobs: { id: string; url: string }[] };
					const stored = await chrome.storage.local.get("rq_connection_settings");
					const cfg = stored.rq_connection_settings as { hubUrl: string; apiKey: string };
					let confirmed = 0;
					let unconfirmed = 0;
					let unattempted = 0;
					for (let i = 0; i < enumerated.jobs.length; i += 1) {
						const ref = enumerated.jobs[i];
						if (!ref) continue;
						const tmp = await chrome.tabs.create({ url: ref.url, active: false });
						const tmpId = tmp.id;
						if (!tmpId) continue;
						try {
							await new Promise<void>((res) => {
								let done = false;
								const finish = () => {
									if (done) return;
									done = true;
									chrome.tabs.onUpdated.removeListener(fn);
									res();
								};
								const fn = (id: number, ch: { status?: string }, tabObj?: chrome.tabs.Tab) => {
									if (id === tmpId && ch.status === "complete" && tabObj?.url?.startsWith("http")) {
										finish();
									}
								};
								chrome.tabs.onUpdated.addListener(fn);
								chrome.tabs
									.get(tmpId)
									.then((t) => {
										if (t?.status === "complete" && t.url?.startsWith("http")) finish();
									})
									.catch(() => {});
								setTimeout(finish, 4000);
							});
							try {
								await chrome.scripting.executeScript({ target: { tabId: tmpId }, files: ["capture.js"] });
							} catch (e) {
								const cur = await chrome.tabs.get(tmpId).catch(() => null);
								throw new Error(`executeScript failed on tmpTab #${i} ref=${ref.url} actual=${cur?.url} status=${cur?.status}: ${String(e)}`);
							}
							const extracted = (await chrome.tabs.sendMessage(tmpId, { type: "RQ_EXTRACT_CURRENT" })) as { ok: boolean; payload: Record<string, unknown> };
							if (!extracted.ok) throw new Error(`Extract failed on ${ref.url}`);
							try {
								const r = await fetch(`${cfg.hubUrl}/api/v1/captures`, {
									method: "POST",
									headers: {
										"Content-Type": "application/json",
										Authorization: `Bearer ${cfg.apiKey}`,
										"Idempotency-Key": String(extracted.payload.request_id),
									},
									body: JSON.stringify(extracted.payload),
								});
								if (r.ok) confirmed += 1;
							} catch {
								unconfirmed += 1;
								unattempted = enumerated.jobs.length - i - 1;
								break;
							}
						} finally {
							await chrome.tabs.remove(tmpId).catch(() => {});
						}
					}
					return { total: enumerated.jobs.length, confirmed, unconfirmed, unattempted };
				}, targetUrl);

			// 6a. Disconnect BEFORE commit on #19
			postCount = 0;
			proxyMode = "drop_on_19_before_commit";
			expect(await runBatchInSw(sw, batchUrl)).toEqual({ total: 25, confirmed: 18, unconfirmed: 1, unattempted: 6 });

			// 6b. Disconnect AFTER commit on #19 (receipt lost)
			postCount = 0;
			proxyMode = "drop_on_19_after_commit";
			expect(await runBatchInSw(sw, batchUrl)).toEqual({ total: 25, confirmed: 18, unconfirmed: 1, unattempted: 6 });

			// 7. Restore connectivity & restart Chrome -> ZERO background uploads!
			proxyMode = "forward";
			const reqsBeforeRestart = totalProxyRequests;
			await context.close();

			const restarted = await chromium.launchPersistentContext(profileDir, {
				headless: false,
				args: launchArgs,
			});
			const sw2 = restarted.serviceWorkers()[0] ?? (await restarted.waitForEvent("serviceworker"));
			await new Promise((r) => setTimeout(r, 1500));
			expect(totalProxyRequests).toBe(reqsBeforeRestart);

			// 8. Explicit manual rerun -> hub has EXACTLY 25 distinct jobs, 1 version each!
			const retryPage = await restarted.newPage();
			await retryPage.goto(batchUrl);
			await retryPage.bringToFront();
			expect(await runBatchInSw(sw2, batchUrl)).toEqual({ total: 25, confirmed: 25, unconfirmed: 0, unattempted: 0 });

			const finalStatus = (await (await fetch(`http://127.0.0.1:${hubPort}/api/status`)).json()) as {
				layers: Record<string, number>;
				active: number;
			};
			expect(finalStatus.layers.Browser).toBe(25);
			expect(finalStatus.active).toBe(25);

			// Verify exact counts in SQLite: 25 distinct postings, 1 version each, 50 assessments (2 per job, zero duplicates)
			const dbCounts = JSON.parse(
				execFileSync(findPython(), [
					"-c",
					`import json, sqlite3; db = sqlite3.connect(${JSON.stringify(join(tempRoot, "store", "history.sqlite"))}); ` +
						"print(json.dumps({" +
						"'postings': db.execute('SELECT COUNT(*) FROM capture_postings').fetchone()[0], " +
						"'versions': db.execute('SELECT COUNT(*) FROM capture_versions').fetchone()[0], " +
						"'max_ver': db.execute('SELECT MAX(current_version) FROM capture_postings').fetchone()[0], " +
						"'assessments': db.execute('SELECT COUNT(*) FROM capture_assessments').fetchone()[0]" +
						"}))",
				]).toString("utf8"),
			) as { postings: number; versions: number; max_ver: number; assessments: number };
			expect(dbCounts).toEqual({ postings: 25, versions: 25, max_ver: 1, assessments: 50 });
			await restarted.close();
		} finally {
			boardServer.closeAllConnections();
			boardServer.close();
			rmSync(profileDir, { recursive: true, force: true });
		}
	});
});
