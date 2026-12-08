import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";
import { RuntimeDaemon } from "../src/daemon";

describe("RuntimeDaemon + agy-eval CLI (unified Bun JS runtime)", () => {
	test("retains JS state per session, runs in workspace cwd, and provides dev/ops helpers", async () => {
		const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agy-eval-test-"));
		const ws = path.join(tmp, "ws");
		fs.mkdirSync(ws, { recursive: true });
		fs.writeFileSync(path.join(ws, "a.txt"), "alpha\nbeta\ngamma\n", "utf8");
		fs.writeFileSync(path.join(ws, "b.txt"), "hello world\nfoo bar\n", "utf8");

		const daemon = new RuntimeDaemon({ stateDir: tmp, idleExitMs: 0, reapIntervalMs: 0 });
		daemon.start();
		try {
			const cli = path.resolve(import.meta.dir, "../scripts/eval_cli.py");
			const env = { ...process.env, OMP_RUNTIME_STATE_DIR: tmp, ANTIGRAVITY_CONVERSATION_ID: "test-sess-1" };

			const runCli = async (...args: string[]) => {
				const proc = Bun.spawn(["python3", cli, ...args], {
					env,
					cwd: ws,
					stdout: "pipe",
					stderr: "pipe",
				});
				const [exitCode, stdout, stderr] = await Promise.all([
					proc.exited,
					new Response(proc.stdout).text(),
					new Response(proc.stderr).text(),
				]);
				return { exitCode, stdout, stderr };
			};

			// 1. State retention + native process.cwd() matches workspace
			const p1 = await runCli("-c", "const val = 41; return { sum: val + 1, pcwd: process.cwd() };");
			expect(p1.exitCode).toBe(0);
			expect(p1.stdout).toContain("42");
			expect(p1.stdout).toContain(fs.realpathSync(ws));

			const p2 = await runCli("-c", "return val + 100;");
			expect(p2.exitCode).toBe(0);
			expect(p2.stdout.trim()).toBe("141");

			// 2. readMany (with hashline line#hh| anchors), glob, rg, hashline editMany (fail-closed + apply), sh, and lsp global
			const p3 = await runCli(
				"-c",
				`
				const files = await glob("*.txt");
				const slices = await readMany(["a.txt:1-3", "missing.txt", "b.txt"]);
				const hits = await rg(["beta", "world"]);
				const aLines = (await read("a.txt", { lineNumbers: true })).split("\\n");
				const bLines = (await read("b.txt", { lineNumbers: true })).split("\\n");
				const a2 = aLines[1].split("|")[0];
				const a3 = aLines[2].split("|")[0];
				const b1 = bLines[0].split("|")[0];

				// Verify per-file atomicity: valid file commits, bad file stays untouched with clean error
				let hashRejected = false;
				try {
					await editMany([
						{ path: "a.txt", start: a2, end: a3, replacement: "BETA\\nGAMMA" },
						{ path: "b.txt", start: "1#zz", replacement: "BAD" },
					]);
				} catch (e) {
					const msg = String(e);
					hashRejected =
						msg.includes("Applied (1 file): a.txt") &&
						msg.includes("Unchanged (1 file):") &&
						msg.includes("file untouched") &&
						!msg.includes("worker-protocol.ts");
				}
				const untouched = (await read("b.txt")).includes("hello world");

				// Retry only the failed file b.txt
				const edited = await editMany([
					{ path: "b.txt", after: b1, replacement: "inserted-line" },
				]);
				const shOut = await sh("echo ok-sh");
				const srv = Bun.serve({
					port: 0,
					fetch: () =>
						new Response(
							"<html><head><title>Doc Page</title></head><body><nav>Nav Noise</nav><script>alert(1)</script><article><h1>Hello</h1><p>Main body text.</p><pre>const x = 1;</pre></article></body></html>",
							{ headers: { "content-type": "text/html" } },
						),
				});
				let pageMd = "";
				try {
					pageMd = await fetchPage(\`http://127.0.0.1:\${srv.port}/\`, { browser: false });
				} finally {
					srv.stop(true);
				}
				return {
					files,
					hasHashline: /2#[0-9a-f]{2}\\| beta/.test(slices),
					hasHits: hits.includes("beta"),
					hashRejected,
					untouched,
					edited,
					shOut,
					fetchPageOk:
						pageMd.includes("# Doc Page") &&
						pageMd.includes("# Hello") &&
						pageMd.includes("Main body text.") &&
						!pageMd.includes("Nav Noise") &&
						!pageMd.includes("alert(1)"),
					hasLsp: typeof lsp.symbols === "function",
				};
				`,
			);
			expect(p3.exitCode).toBe(0);
			expect(p3.stdout).toContain("a.txt");
			expect(p3.stdout).toContain("hasHashline: true");
			expect(p3.stdout).toContain("hashRejected: true");
			expect(p3.stdout).toContain("untouched: true");
			expect(p3.stdout).toContain("Edited 1 file(s)");
			expect(p3.stdout).toContain("ok-sh");
			expect(p3.stdout).toContain("fetchPageOk: true");
			expect(p3.stdout).toContain("hasLsp: true");
			expect(fs.readFileSync(path.join(ws, "a.txt"), "utf8")).toBe("alpha\nBETA\nGAMMA\n");
			expect(fs.readFileSync(path.join(ws, "b.txt"), "utf8")).toBe("hello world\ninserted-line\nfoo bar\n");

			// 3. status & close
			const p4 = await runCli("status");
			expect(p4.exitCode).toBe(0);
			expect(JSON.parse(p4.stdout).sessionId).toBe("test-sess-1");

			const p5 = await runCli("close");
			expect(p5.exitCode).toBe(0);
			expect(JSON.parse(p5.stdout).closed).toBe("test-sess-1");
		} finally {
			await daemon.shutdown();
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	test("works over TCP + auth token transport (Windows mode) and rejects invalid tokens", async () => {
		const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agy-eval-tcp-test-"));
		const daemon = new RuntimeDaemon({
			stateDir: tmp,
			transport: "tcp",
			idleExitMs: 0,
			reapIntervalMs: 0,
		});
		daemon.start();
		try {
			const endpointPath = path.join(tmp, "runtime.endpoint.json");
			const deadline = Date.now() + 2000;
			while (!fs.existsSync(endpointPath) && Date.now() < deadline) {
				await Bun.sleep(10);
			}
			expect(fs.existsSync(endpointPath)).toBe(true);
			const ep = JSON.parse(fs.readFileSync(endpointPath, "utf8")) as {
				host: string;
				port: number;
				token: string;
			};
			expect(ep.host).toBe("127.0.0.1");
			expect(ep.port).toBeGreaterThan(0);
			expect(ep.token.length).toBeGreaterThanOrEqual(32);

			// Unauthorized NDJSON request over TCP must be rejected
			const badResp = await new Promise<string>((resolve, reject) => {
				const sock = net.createConnection({ host: ep.host, port: ep.port }, () => {
					sock.write(`${JSON.stringify({ op: "status", token: "wrong-token" })}\n`);
				});
				let out = "";
				sock.setEncoding("utf8");
				sock.on("data", chunk => {
					out += chunk;
				});
				sock.on("end", () => resolve(out));
				sock.on("error", reject);
			});
			const parsedBad = JSON.parse(badResp.trim()) as { ok: boolean; error?: string };
			expect(parsedBad.ok).toBe(false);
			expect(parsedBad.error).toContain("Unauthorized");

			const cli = path.resolve(import.meta.dir, "../scripts/eval_cli.py");
			const env = {
				...process.env,
				OMP_RUNTIME_STATE_DIR: tmp,
				OMP_RUNTIME_TRANSPORT: "tcp",
				ANTIGRAVITY_CONVERSATION_ID: "test-tcp-sess-1",
			};

			const runCli = async (...args: string[]) => {
				const proc = Bun.spawn(["python3", cli, ...args], {
					env,
					cwd: process.cwd(),
					stdout: "pipe",
					stderr: "pipe",
				});
				const [exitCode, stdout, stderr] = await Promise.all([
					proc.exited,
					new Response(proc.stdout).text(),
					new Response(proc.stderr).text(),
				]);
				return { exitCode, stdout, stderr };
			};

			const p1 = await runCli("-c", "const x = 7; return x * 6;");
			expect(p1.exitCode).toBe(0);
			expect(p1.stdout.trim()).toBe("42");

			const p2 = await runCli("status");
			expect(p2.exitCode).toBe(0);
			expect(JSON.parse(p2.stdout).sessionId).toBe("test-tcp-sess-1");

			const p3 = await runCli("close");
			expect(p3.exitCode).toBe(0);
			expect(JSON.parse(p3.stdout).closed).toBe("test-tcp-sess-1");
		} finally {
			await daemon.shutdown();
			expect(fs.existsSync(path.join(tmp, "runtime.endpoint.json"))).toBe(false);
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});
});
