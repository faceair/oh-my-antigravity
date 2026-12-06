import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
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
});
