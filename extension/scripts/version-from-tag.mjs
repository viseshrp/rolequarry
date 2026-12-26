#!/usr/bin/env node

const input = process.argv[2] ?? process.env.GITHUB_REF_NAME;

if (!input) {
	console.error(
		"Missing tag input. Pass a tag argument (e.g., v0.1.0) or set GITHUB_REF_NAME.",
	);
	process.exit(1);
}

const match = /^v(\d+)\.(\d+)\.(\d+)$/.exec(input);

if (!match) {
	console.error(
		`Invalid release tag '${input}'. Expected format: v<major>.<minor>.<patch> (example: v0.1.0).`,
	);
	process.exit(1);
}

const [, major, minor, patch] = match;
process.stdout.write(`${major}.${minor}.${patch}\n`);
