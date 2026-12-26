import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = resolve(__dirname, "..");
const iconDir = resolve(rootDir, "public/icon");
const svgPath = resolve(iconDir, "icon.svg");
const sizes = [16, 19, 32, 38, 48, 96, 128];

function buildSvg(size = 128) {
	return `
<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 128 128" fill="none">
  <defs>
    <linearGradient id="rq-bg" x1="12" y1="10" x2="116" y2="118" gradientUnits="userSpaceOnUse">
      <stop stop-color="#103436"/>
      <stop offset="1" stop-color="#00695F"/>
    </linearGradient>
    <linearGradient id="rq-gem" x1="36" y1="24" x2="94" y2="96" gradientUnits="userSpaceOnUse">
      <stop stop-color="#BBEBE0"/>
      <stop offset="1" stop-color="#4DB6AC"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="28" fill="url(#rq-bg)"/>
  <path d="M64 20L100 44L88 94L64 108L40 94L28 44L64 20Z" fill="url(#rq-gem)" fill-opacity="0.22" stroke="#BBEBE0" stroke-width="5" stroke-linejoin="round"/>
  <path d="M46 42H72C80.8366 42 88 49.1634 88 58C88 65.2 83.2 71.3 76.6 73.3L88 90H74.5L64.5 74.5H57V90H46V42ZM57 52V64.5H70.5C74.2 64.5 77 61.7 77 58.2C77 54.7 74.2 52 70.5 52H57Z" fill="#FFFFFF"/>
  <circle cx="94" cy="92" r="14" fill="#F4F5F1"/>
  <path d="M88 92L92.5 96.5L101 87.5" stroke="#00695F" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
`.trim();
}

mkdirSync(iconDir, { recursive: true });
writeFileSync(svgPath, `${buildSvg()}\n`);

const browser = await chromium.launch();

try {
	for (const size of sizes) {
		const page = await browser.newPage({
			deviceScaleFactor: 1,
			viewport: { width: size, height: size },
		});

		await page.setContent(
			`<!doctype html><html><body style="margin:0;background:transparent;overflow:hidden;">${buildSvg(size)}</body></html>`,
		);

		await page.screenshot({
			omitBackground: true,
			path: resolve(iconDir, `${size}.png`),
		});

		await page.close();
	}
} finally {
	await browser.close();
}
