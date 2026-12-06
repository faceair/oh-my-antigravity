#!/usr/bin/env bun
/**
 * On-demand background daemon for `agy-eval` CLI.
 * Listens on `<stateDir>/runtime.sock`, serves retained Python/JS eval kernels,
 * Chrome Relay `browser` prelude, and native desktop `computer` prelude,
 * evicts idle sessions after 30m, and auto-exits when completely idle.
 */
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";
import { isRecord, ToolAbortError, ToolError } from "./contracts";
import { RuntimeSessionRouter, type RouterOptions } from "./session-router";

const DAEMON_IDLE_EXIT_MS = 30 * 60 * 1000;
const IDLE_CHECK_INTERVAL_MS = 60 * 1000;

export class RuntimeDaemon {
	readonly router: RuntimeSessionRouter;
	readonly sockPath: string;
	#server: net.Server | null = null;
	#idleTimer: ReturnType<typeof setInterval> | null = null;
	#lastRequestAt = Date.now();
	#inFlight = 0;
	#shuttingDown = false;
	#activeAborts = new Map<string, Set<AbortController>>();

	constructor(options: RouterOptions & { sockPath?: string; idleExitMs?: number } = {}) {
		this.router = new RuntimeSessionRouter(options);
		this.sockPath = options.sockPath ?? path.join(this.router.stateDir, "runtime.sock");
		const idleExitMs = options.idleExitMs ?? DAEMON_IDLE_EXIT_MS;
		if (idleExitMs > 0) {
			this.#idleTimer = setInterval(() => {
				if (
					this.#inFlight === 0 &&
					this.router.activeSessionCount() === 0 &&
					Date.now() - this.#lastRequestAt >= idleExitMs
				) {
					void this.shutdown().then(() => process.exit(0));
				}
			}, IDLE_CHECK_INTERVAL_MS);
			this.#idleTimer.unref?.();
		}
	}

	#trackAbort(sessionId: string, controller: AbortController): () => void {
		let set = this.#activeAborts.get(sessionId);
		if (!set) {
			set = new Set();
			this.#activeAborts.set(sessionId, set);
		}
		set.add(controller);
		return () => {
			set?.delete(controller);
			if (set && set.size === 0) this.#activeAborts.delete(sessionId);
		};
	}

	#abortSession(sessionId: string, reason: string): void {
		const set = this.#activeAborts.get(sessionId);
		if (!set) return;
		for (const c of Array.from(set)) {
			c.abort(new ToolAbortError(reason));
		}
		this.#activeAborts.delete(sessionId);
	}

	start(): string {
		fs.mkdirSync(path.dirname(this.sockPath), { recursive: true, mode: 0o700 });
		try {
			fs.unlinkSync(this.sockPath);
		} catch {}

		const server = net.createServer(conn => {
			let buf = "";
			conn.setEncoding("utf8");
			conn.on("data", chunk => {
				buf += chunk;
				let idx: number;
				while ((idx = buf.indexOf("\n")) >= 0) {
					const line = buf.slice(0, idx).trim();
					buf = buf.slice(idx + 1);
					if (!line) continue;
					try {
						const msg: unknown = JSON.parse(line);
						if (isRecord(msg)) void this.#handleMessage(msg, conn);
					} catch {
						if (!conn.destroyed) {
							conn.end(JSON.stringify({ ok: false, error: "Invalid JSON request" }) + "\n");
						}
					}
				}
			});
			conn.on("error", () => {});
		});
		server.on("error", () => {});
		server.listen(this.sockPath, () => {
			try {
				fs.chmodSync(this.sockPath, 0o600);
			} catch {}
		});
		this.#server = server;
		return this.sockPath;
	}

	async #handleMessage(msg: Record<string, unknown>, conn: net.Socket): Promise<void> {
		this.#lastRequestAt = Date.now();
		const op = msg.op;
		const sessionId = typeof msg.sessionId === "string" && msg.sessionId.trim() ? msg.sessionId.trim() : "default";

		// Fire-and-forget lifecycle notifications from hooks/lifecycle.py
		if (op === "turn_start") {
			this.router.handleTurnStart({
				sessionId,
				cwd: typeof msg.cwd === "string" ? msg.cwd : undefined,
				modelName: typeof msg.modelName === "string" ? msg.modelName : undefined,
				beginTurn: typeof msg.beginTurn === "boolean" ? msg.beginTurn : undefined,
			});
			return;
		}
		if (op === "turn_end") {
			if (msg.reason === "USER_CANCELED") {
				this.#abortSession(sessionId, "User canceled turn");
			}
			await this.router.handleTurnEnd(sessionId);
			return;
		}

		// Request-response CLI operations
		this.#inFlight++;
		const controller = new AbortController();
		const untrack = this.#trackAbort(sessionId, controller);
		const onClose = () => controller.abort(new ToolAbortError("CLI client disconnected"));
		conn.once("close", onClose);
		try {
			if (op === "eval") {
				const language = msg.language;
				if (language !== "py" && language !== "js") {
					throw new ToolError("eval requires language to be 'py' or 'js'");
				}
				if (typeof msg.code !== "string") {
					throw new ToolError("eval requires a string 'code' parameter");
				}
				const result = await this.router.executeEval(
					{
						language,
						code: msg.code,
						timeout: typeof msg.timeout === "number" ? msg.timeout : undefined,
						reset: typeof msg.reset === "boolean" ? msg.reset : undefined,
						sessionId,
						cwd: typeof msg.cwd === "string" ? msg.cwd : undefined,
					},
					controller.signal,
				);
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, content: result.content, isError: result.isError ?? false }) + "\n");
				}
			} else if (op === "status") {
				const data = await this.router.getStatus(sessionId);
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, data }) + "\n");
				}
			} else if (op === "install_browser_relay") {
				const data = await this.router.installBrowserRelay();
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, data }) + "\n");
				}
			} else if (op === "close_session") {
				this.#abortSession(sessionId, "Session closed");
				const closed = await this.router.closeSession(sessionId);
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, data: { closed } }) + "\n");
				}
			} else if (op === "close_all") {
				for (const sid of Array.from(this.#activeAborts.keys())) {
					this.#abortSession(sid, "Runtime closed all sessions");
				}
				await this.router.disposeAll();
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, data: { closedAll: true } }) + "\n");
				}
			} else {
				throw new ToolError(`Unknown op: ${String(op)}`);
			}
		} catch (err) {
			if (!conn.destroyed) {
				const message = err instanceof Error ? err.message : String(err);
				conn.end(JSON.stringify({ ok: false, error: message }) + "\n");
			}
		} finally {
			conn.off("close", onClose);
			untrack();
			this.#inFlight--;
			this.#lastRequestAt = Date.now();
		}
	}

	async shutdown(): Promise<void> {
		if (this.#shuttingDown) return;
		this.#shuttingDown = true;
		if (this.#idleTimer) {
			clearInterval(this.#idleTimer);
			this.#idleTimer = null;
		}
		if (this.#server) {
			try {
				this.#server.close();
			} catch {}
			this.#server = null;
		}
		try {
			fs.unlinkSync(this.sockPath);
		} catch {}
		await this.router.disposeAll();
	}
}

if (import.meta.main) {
	const daemon = new RuntimeDaemon();
	daemon.start();
	const stop = async () => {
		await daemon.shutdown();
		process.exit(0);
	};
	process.once("SIGINT", () => void stop());
	process.once("SIGTERM", () => void stop());
}
