import { afterAll, afterEach, describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type { EvalPrelude, ImageContentBlock, RuntimeSessionContext } from "../src/contracts";
import { EvalService } from "../src/eval";

const tempDirs: string[] = [];

function createTempDir(prefix: string): string {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
	tempDirs.push(dir);
	return dir;
}

function makeSession(sessionId: string, cwd: string, stateDir: string): RuntimeSessionContext {
	return {
		sessionId,
		cwd,
		modelName: "claude-sonnet-4",
		stateDir,
	};
}

function textOf(result: { content: Array<{ type: string; text?: string }> }): string {
	return result.content
		.filter((c): c is { type: "text"; text: string } => c.type === "text" && typeof c.text === "string")
		.map(c => c.text)
		.join("");
}

function imagesOf(result: { content: Array<{ type: string }> }): ImageContentBlock[] {
	return result.content.filter((c): c is ImageContentBlock => c.type === "image");
}

const TINY_PNG_BASE64 =
	"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";

describe("EvalService (unified Bun JS runtime)", () => {
	const services: EvalService[] = [];

	function newService(preludes?: EvalPrelude[]): EvalService {
		const svc = new EvalService({ preludes });
		services.push(svc);
		return svc;
	}

	afterEach(async () => {
		while (services.length > 0) {
			await services.pop()!.disposeAll();
		}
	});

	afterAll(() => {
		for (const dir of tempDirs) {
			fs.rmSync(dir, { recursive: true, force: true });
		}
	});

	test("state persistence across cells, top-level await, bare return, reset, and session isolation", async () => {
		const svc = newService();
		const workDir = createTempDir("eval-js-work-");
		const stateDir = createTempDir("eval-js-state-");
		const sessionA = makeSession("session-a", workDir, stateDir);
		const sessionB = makeSession("session-b", workDir, stateDir);

		const r1 = await svc.execute(
			{
				language: "js",
				code: `
					const base = await Promise.resolve(40);
					let bonus = 2;
				`,
			},
			sessionA,
		);
		expect(r1.isError).toBe(false);
		expect(textOf(r1)).toBe("(no output)");

		const r2 = await svc.execute({ language: "js", code: `base + bonus` }, sessionA);
		expect(r2.isError).toBe(false);
		expect(textOf(r2).trim()).toBe("42");

		const rReturn = await svc.execute({ language: "js", code: `return base + 15;` }, sessionA);
		expect(textOf(rReturn).trim()).toBe("55");

		const rB = await svc.execute({ language: "js", code: `typeof base` }, sessionB);
		expect(rB.isError).toBe(false);
		expect(textOf(rB).trim()).toBe("undefined");

		const rReset = await svc.execute({ language: "js", code: `typeof base`, reset: true }, sessionA);
		expect(rReset.isError).toBe(false);
		expect(textOf(rReset).trim()).toBe("undefined");
	});

	test("local relative import cache-busting, print({ type: 'image' }), and %load", async () => {
		const svc = newService();
		const workDir = createTempDir("eval-js-mod-");
		const stateDir = createTempDir("eval-js-mod-state-");
		const session = makeSession("session-mod", workDir, stateDir);

		const modPath = path.join(workDir, "helper.mjs");
		await Bun.write(modPath, `export const value = "v1";\n`);

		const r1 = await svc.execute({ language: "js", code: `import { value } from "./helper.mjs"; value` }, session);
		expect(r1.isError).toBe(false);
		expect(textOf(r1).trim()).toBe("v1");

		await Bun.sleep(20);
		await Bun.write(modPath, `export const value = "v2";\n`);
		const now = new Date(Date.now() + 2000);
		fs.utimesSync(modPath, now, now);

		const r2 = await svc.execute({ language: "js", code: `import { value } from "./helper.mjs"; value` }, session);
		expect(r2.isError).toBe(false);
		expect(textOf(r2).trim()).toBe("v2");

		const rImg = await svc.execute(
			{
				language: "js",
				code: `print({ type: "image", data: ${JSON.stringify(TINY_PNG_BASE64)}, mimeType: "image/png" });`,
			},
			session,
		);
		expect(rImg.isError).toBe(false);
		const imgs = imagesOf(rImg);
		expect(imgs.length).toBe(1);
		expect(imgs[0]?.mimeType).toBe("image/png");

		const scriptPath = path.join(workDir, "loaded.js");
		await Bun.write(scriptPath, `const loadedVal = 777; return loadedVal;\n`);
		const rLoad = await svc.execute({ language: "js", code: `%load loaded.js` }, session);
		expect(rLoad.isError).toBe(false);
		expect(textOf(rLoad).trim()).toBe("777");
	});

	test("EvalPrelude delivers structured values & images and pauses IdleTimeout", async () => {
		const mockPrelude: EvalPrelude = {
			name: "mock",
			exports: ["mock"],
			javascript: `globalThis.mock = { ping: async (v) => globalThis.__omp_prelude__("mock", { v }) };`,
			async invoke(params) {
				await Bun.sleep(150);
				const v = (params as { v?: unknown })?.v;
				return {
					content: [
						{ type: "text", text: `pong:${String(v)}` },
						{ type: "image", data: TINY_PNG_BASE64, mimeType: "image/png" },
					],
					details: { value: { echoed: v } },
				};
			},
		};
		const svc = newService([mockPrelude]);
		const workDir = createTempDir("eval-pre-work-");
		const stateDir = createTempDir("eval-pre-state-");
		const session = makeSession("session-pre", workDir, stateDir);

		const r = await svc.execute({ language: "js", timeout: 1, code: `await mock.ping("ok")` }, session);
		expect(r.isError).toBe(false);
		expect(textOf(r)).toContain("echoed: 'ok'");
		expect(imagesOf(r).length).toBe(1);
	});

	test("hung cell cancels cleanly on timeout without wedging subsequent cells", async () => {
		const svc = newService();
		const workDir = createTempDir("eval-to-work-");
		const stateDir = createTempDir("eval-to-state-");
		const session = makeSession("session-to", workDir, stateDir);

		const hung = await svc.execute({ language: "js", timeout: 0.25, code: `while (true) {}` }, session);
		expect(hung.isError).toBe(true);

		const after = await svc.execute({ language: "js", timeout: 5, code: `1 + 2` }, session);
		expect(after.isError).toBe(false);
		expect(textOf(after)).toContain("3");
	});
});
