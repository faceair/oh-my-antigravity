import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";
import { RuntimeDaemon } from "../src/daemon";

describe("RuntimeDaemon + agy-eval CLI", () => {
	test("retains Python state per session, runs JS, and serves status/close", async () => {
		const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agy-eval-test-"));
		const daemon = new RuntimeDaemon({ stateDir: tmp, idleExitMs: 0, reapIntervalMs: 0 });
		daemon.start();
		try {
			const cli = path.resolve(import.meta.dir, "../scripts/eval_cli.py");
			const env = { ...process.env, OMP_RUNTIME_STATE_DIR: tmp, ANTIGRAVITY_CONVERSATION_ID: "test-sess-1" };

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

			const p1 = await runCli("py", "-c", "val = 41\nval + 1");
			expect(p1.exitCode).toBe(0);
			expect(p1.stdout.trim()).toBe("42");

			const p2 = await runCli("py", "-c", "val + 100");
			expect(p2.exitCode).toBe(0);
			expect(p2.stdout.trim()).toBe("141");

			const p3 = await runCli("js", "-c", "return 2 + 3");
			expect(p3.exitCode).toBe(0);
			expect(p3.stdout).toContain("5");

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

			const p1 = await runCli("py", "-c", "x = 7\nx * 6");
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
