#!/usr/bin/env bun
/**
 * On-demand background daemon for `agy-eval` CLI.
 * - POSIX: listens on Unix socket `<stateDir>/runtime.sock` (mode 0600).
 * - Windows (or `OMP_RUNTIME_TRANSPORT=tcp`): listens on `127.0.0.1:0` with a
 *   random per-daemon auth token written to `<stateDir>/runtime.endpoint.json`.
 * Serves the retained Bun JS eval runtime, pooled LSP (`agy-lsp`), Chrome Relay
 * `browser`, and native desktop `computer`, evicting idle sessions/LSPs after 30m.
 */
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";
import { isRecord, ToolAbortError, ToolError } from "./contracts";
import { LspManager, type LspRequest } from "./lsp/manager";
import { RuntimeSessionRouter, type RouterOptions } from "./session-router";

const DAEMON_IDLE_EXIT_MS = 30 * 60 * 1000;
const IDLE_CHECK_INTERVAL_MS = 60 * 1000;

export type DaemonTransport = "unix" | "tcp";

export interface DaemonOptions extends RouterOptions {
	sockPath?: string;
	endpointPath?: string;
	transport?: DaemonTransport;
	idleExitMs?: number;
}

export class RuntimeDaemon {
	readonly router: RuntimeSessionRouter;
	readonly lsp: LspManager;
	readonly transport: DaemonTransport;
	readonly sockPath: string;
	readonly endpointPath: string;
	#authToken: string | null = null;
	#server: net.Server | null = null;
	#idleTimer: ReturnType<typeof setInterval> | null = null;
	#lastRequestAt = Date.now();
	#inFlight = 0;
	#shuttingDown = false;
	#activeAborts = new Map<string, Set<AbortController>>();

	constructor(options: DaemonOptions = {}) {
		const idleExitMs = options.idleExitMs ?? DAEMON_IDLE_EXIT_MS;
		this.router = new RuntimeSessionRouter(options);
		this.lsp = this.router.lspManager;
		const envTransport = process.env.OMP_RUNTIME_TRANSPORT?.trim().toLowerCase();
		this.transport =
			options.transport ??
			(envTransport === "tcp" || process.platform === "win32" ? "tcp" : "unix");
		this.sockPath = options.sockPath ?? path.join(this.router.stateDir, "runtime.sock");
		this.endpointPath = options.endpointPath ?? path.join(this.router.stateDir, "runtime.endpoint.json");
		if (idleExitMs > 0) {
			this.#idleTimer = setInterval(() => {
				void this.lsp.reapIdle().then(() => {
					if (
						this.#inFlight === 0 &&
						this.router.activeSessionCount() === 0 &&
						this.lsp.activeServerCount() === 0 &&
						Date.now() - this.#lastRequestAt >= idleExitMs
					) {
						void this.shutdown().then(() => process.exit(0));
					}
				});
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

	#createServer(): net.Server {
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
		return server;
	}

	start(): string {
		fs.mkdirSync(this.router.stateDir, { recursive: true, mode: 0o700 });
		const server = this.#createServer();
		this.#server = server;

		if (this.transport === "tcp") {
			const token = crypto.randomBytes(32).toString("hex");
			this.#authToken = token;
			server.listen(0, "127.0.0.1", () => {
				const addr = server.address();
				if (addr && typeof addr === "object") {
					const tmp = `${this.endpointPath}.${process.pid}.tmp`;
					const payload = JSON.stringify({
						host: "127.0.0.1",
						port: addr.port,
						token,
						pid: process.pid,
					});
					fs.writeFileSync(tmp, payload + "\n", { encoding: "utf8", mode: 0o600 });
					fs.renameSync(tmp, this.endpointPath);
				}
			});
			return this.endpointPath;
		}

		try {
			fs.unlinkSync(this.sockPath);
		} catch {}
		server.listen(this.sockPath, () => {
			try {
				fs.chmodSync(this.sockPath, 0o600);
			} catch {}
		});
		return this.sockPath;
	}

	async #handleMessage(msg: Record<string, unknown>, conn: net.Socket): Promise<void> {
		if (this.#authToken !== null && msg.token !== this.#authToken) {
			if (!conn.destroyed) {
				conn.end(JSON.stringify({ ok: false, error: "Unauthorized" }) + "\n");
			}
			return;
		}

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
				if (msg.language !== undefined && msg.language !== "js") {
					throw new ToolError("agy-eval uses a unified Bun JS runtime (Python kernel has been removed).");
				}
				if (typeof msg.code !== "string") {
					throw new ToolError("eval requires a string 'code' parameter");
				}
				const result = await this.router.executeEval(
					{
						language: "js",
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
			} else if (op === "lsp") {
				const action = msg.action;
				if (typeof action !== "string") {
					throw new ToolError("lsp requires a string 'action' parameter");
				}
				const data = await this.lsp.handle({
					action: action as LspRequest["action"],
					cwd: typeof msg.cwd === "string" && msg.cwd ? msg.cwd : process.cwd(),
					file: typeof msg.file === "string" ? msg.file : undefined,
					files: Array.isArray(msg.files)
						? msg.files.filter((x): x is string => typeof x === "string")
						: undefined,
					line: typeof msg.line === "number" ? msg.line : undefined,
					col: typeof msg.col === "number" ? msg.col : undefined,
					symbol: typeof msg.symbol === "string" ? msg.symbol : undefined,
					query: typeof msg.query === "string" ? msg.query : undefined,
					kind:
						msg.kind === "definition" || msg.kind === "type_definition" || msg.kind === "implementation"
							? msg.kind
							: undefined,
					includeDeclaration:
						typeof msg.includeDeclaration === "boolean" ? msg.includeDeclaration : undefined,
					newName: typeof msg.newName === "string" ? msg.newName : undefined,
					apply: typeof msg.apply === "boolean" ? msg.apply : undefined,
					actionIndex: typeof msg.actionIndex === "number" ? msg.actionIndex : undefined,
				});
				if (!conn.destroyed) {
					conn.end(JSON.stringify({ ok: true, data }) + "\n");
				}
			} else if (op === "close_all") {
				for (const sid of Array.from(this.#activeAborts.keys())) {
					this.#abortSession(sid, "Runtime closed all sessions");
				}
				await this.router.disposeAll();
				await this.lsp.disposeAll();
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
		try {
			fs.unlinkSync(this.endpointPath);
		} catch {}
		await this.router.disposeAll();
		await this.lsp.disposeAll();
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
