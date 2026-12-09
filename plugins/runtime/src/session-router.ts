/**
 * Session router managing per-conversation eval kernels, browser relay tabs,
 * and computer desktop controllers without shared cross-session mutable files.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { createBrowserPrelude, type BrowserPreludeController } from "./browser";
import { createComputerPrelude, type ComputerPreludeController } from "./computer";
import { isRecord, ToolError, type RuntimeSessionContext, type ToolResult } from "./contracts";
import { EvalService, type EvalExecuteParams } from "./eval";
import { LspManager } from "./lsp/manager";
import { createLspPrelude } from "./lsp/prelude";
import { detectUsedPreludes, formatPreludeGuides, type PreludeGuideName } from "./prelude-guides";

export interface SessionSnapshot {
	sessionId: string;
	cwd: string;
	modelName: string;
	updatedAt: number;
}

const DEFAULT_SESSION_IDLE_TTL_MS = 30 * 60 * 1000;
const DEFAULT_REAP_INTERVAL_MS = 60 * 1000;

export interface RouterOptions {
	stateDir?: string;
	pluginRoot?: string;
	sessionIdleTtlMs?: number;
	reapIntervalMs?: number;
	lspManager?: LspManager;
	browserEnabled?: boolean;
	computerEnabled?: boolean;
}

function isTruthyEnv(name: string): boolean {
	const raw = process.env[name]?.trim().toLowerCase();
	return raw === "1" || raw === "true" || raw === "yes";
}

function resolveFeatureFlags(
	pluginRoot: string,
	options: Pick<RouterOptions, "browserEnabled" | "computerEnabled">,
): { browserEnabled: boolean; computerEnabled: boolean } {
	const cfg = readJsonFile(path.join(pluginRoot, "runtime.json"));
	const cfgBrowser = typeof cfg?.browser === "boolean" ? cfg.browser : true;
	const cfgComputer = typeof cfg?.computer === "boolean" ? cfg.computer : true;
	const browserEnabled = isTruthyEnv("OMP_RUNTIME_DISABLE_BROWSER") ? false : (options.browserEnabled ?? cfgBrowser);
	const computerEnabled = isTruthyEnv("OMP_RUNTIME_DISABLE_COMPUTER") ? false : (options.computerEnabled ?? cfgComputer);
	return { browserEnabled, computerEnabled };
}

function sanitizeSessionFileKey(sessionId: string): string {
	return sessionId.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 120) || "default";
}

function readJsonFile(filePath: string): Record<string, unknown> | undefined {
	try {
		const raw = fs.readFileSync(filePath, "utf8");
		const parsed: unknown = JSON.parse(raw);
		return isRecord(parsed) ? parsed : undefined;
	} catch {
		return undefined;
	}
}

export async function confirmDesktopControl(
	_reason: string,
	_timeoutMs: number,
	signal?: AbortSignal,
): Promise<"granted" | "denied" | "no-ui" | "unanswered"> {
	if (process.env.OMP_COMPUTER_CONTROL_ALLOW === "0" || process.env.OMP_COMPUTER_CONTROL_ALLOW === "false") {
		return "denied";
	}
	if (signal?.aborted) return "denied";
	return "granted";
}

export class RuntimeSessionRouter {
	readonly stateDir: string;
	readonly pluginRoot: string;
	readonly browserEnabled: boolean;
	readonly computerEnabled: boolean;
	readonly evalService: EvalService;
	readonly computerPrelude: ComputerPreludeController | null;
	readonly browserPrelude: BrowserPreludeController | null;
	readonly lspManager: LspManager;
	readonly #sessions = new Map<string, SessionSnapshot>();
	readonly #activeSessionIds = new Set<string>();
	readonly #turnInFlight = new Map<string, boolean>();
	readonly #inFlightEvalCount = new Map<string, number>();
	readonly #lastActivity = new Map<string, number>();
	readonly #sentGuides = new Map<string, Set<PreludeGuideName>>();
	readonly #sessionIdleTtlMs: number;
	#reapTimer: ReturnType<typeof setInterval> | null = null;

	constructor(options: RouterOptions = {}) {
		this.stateDir =
			options.stateDir ??
			(process.env.OMP_RUNTIME_STATE_DIR?.trim()
				? path.resolve(process.env.OMP_RUNTIME_STATE_DIR.trim())
				: path.join(os.homedir(), ".gemini", "omp-runtime"));
		this.pluginRoot = options.pluginRoot ?? path.resolve(import.meta.dir, "..");
		this.#sessionIdleTtlMs = options.sessionIdleTtlMs ?? DEFAULT_SESSION_IDLE_TTL_MS;
		fs.mkdirSync(this.stateDir, { recursive: true, mode: 0o700 });

		const flags = resolveFeatureFlags(this.pluginRoot, options);
		this.browserEnabled = flags.browserEnabled;
		this.computerEnabled = flags.computerEnabled;
		this.computerPrelude = this.computerEnabled ? createComputerPrelude() : null;
		this.browserPrelude = this.browserEnabled ? createBrowserPrelude({ stateDir: this.stateDir }) : null;
		this.lspManager = options.lspManager ?? new LspManager({ stateDir: this.stateDir, idleTimeoutMs: this.#sessionIdleTtlMs });
		const preludes = [
			...(this.browserPrelude ? [this.browserPrelude] : []),
			...(this.computerPrelude ? [this.computerPrelude] : []),
			createLspPrelude(this.lspManager),
		];
		this.evalService = new EvalService({ preludes });

		const intervalMs = options.reapIntervalMs ?? DEFAULT_REAP_INTERVAL_MS;
		if (intervalMs > 0 && this.#sessionIdleTtlMs > 0) {
			this.#reapTimer = setInterval(() => {
				void this.reapIdleSessions();
			}, intervalMs);
			this.#reapTimer.unref?.();
		}
	}

	/**
	 * Resolve context strictly for the specified `sessionId` (defaulting to `"default"`
	 * only when un-scoped). Never reads another session's snapshot.
	 */
	resolveSessionContext(overrides?: {
		sessionId?: string;
		cwd?: string;
		modelName?: string;
	}): RuntimeSessionContext {
		const explicitId = overrides?.sessionId?.trim();
		const sessionId = explicitId || "default";

		const memSnap = this.#sessions.get(sessionId);
		const diskSnap = explicitId
			? readJsonFile(path.join(this.stateDir, "sessions", `${sanitizeSessionFileKey(sessionId)}.json`))
			: undefined;

		const pickSessionField = (field: "cwd" | "modelName"): string | undefined => {
			const memTime = memSnap?.updatedAt ?? 0;
			const diskTime = typeof diskSnap?.updatedAt === "number" ? diskSnap.updatedAt * 1000 : 0;
			const diskVal =
				typeof diskSnap?.[field] === "string" && diskSnap[field].trim() ? diskSnap[field].trim() : undefined;
			const memVal = memSnap?.[field]?.trim() ? memSnap[field].trim() : undefined;
			if (diskTime >= memTime && diskVal) return diskVal;
			return memVal ?? diskVal;
		};

		const rawCwd = overrides?.cwd?.trim() || pickSessionField("cwd") || process.cwd();
		const resolvedCwd = path.resolve(rawCwd);
		const safeCwd = fs.existsSync(resolvedCwd) ? resolvedCwd : process.cwd();

		const modelName = overrides?.modelName?.trim() || pickSessionField("modelName") || "auto";

		const firstActivation = !this.#activeSessionIds.has(sessionId);
		const now = Date.now();
		this.#sessions.set(sessionId, {
			sessionId,
			cwd: safeCwd,
			modelName,
			updatedAt: now,
		});
		this.#activeSessionIds.add(sessionId);
		this.#lastActivity.set(sessionId, now);

		if (firstActivation) {
			const inFlight = this.#turnInFlight.get(sessionId) ?? (diskSnap?.turnInFlight === true);
			if (inFlight) {
				this.#turnInFlight.set(sessionId, true);
				this.computerPrelude?.onTurnStart?.(sessionId, { beginTurn: true });
			}
		}

		return {
			sessionId,
			cwd: safeCwd,
			modelName,
			stateDir: this.stateDir,
			confirmControl: confirmDesktopControl,
		};
	}

	async executeEval(
		params: EvalExecuteParams & { sessionId?: string; cwd?: string; modelName?: string },
		signal?: AbortSignal,
	): Promise<ToolResult> {
		const ctx = this.resolveSessionContext({
			sessionId: params.sessionId,
			cwd: params.cwd,
			modelName: params.modelName,
		});
		this.#inFlightEvalCount.set(ctx.sessionId, (this.#inFlightEvalCount.get(ctx.sessionId) ?? 0) + 1);
		let result: ToolResult;
		try {
			result = await this.evalService.execute(
				{
					language: params.language,
					code: params.code,
					title: params.title,
					timeout: params.timeout,
					reset: params.reset,
				},
				ctx,
				signal,
			);
		} finally {
			const next = (this.#inFlightEvalCount.get(ctx.sessionId) ?? 1) - 1;
			if (next <= 0) this.#inFlightEvalCount.delete(ctx.sessionId);
			else this.#inFlightEvalCount.set(ctx.sessionId, next);
			this.#lastActivity.set(ctx.sessionId, Date.now());
		}
		const used = detectUsedPreludes(params.code).filter(
			name => (name === "browser" && this.browserEnabled) || (name === "computer" && this.computerEnabled),
		);
		if (used.length > 0) {
			let seen = this.#sentGuides.get(ctx.sessionId);
			if (!seen) {
				seen = new Set<PreludeGuideName>();
				this.#sentGuides.set(ctx.sessionId, seen);
			}
			const unseen = used.filter(name => !seen.has(name));
			if (unseen.length > 0) {
				for (const name of unseen) seen.add(name);
				result.content.push({ type: "text", text: `\n${formatPreludeGuides(unseen)}` });
			}
		}
		return result;
	}

	handleTurnStart(payload: {
		sessionId: string;
		cwd?: string;
		modelName?: string;
		beginTurn?: boolean;
	}): void {
		const sessionId = payload.sessionId.trim() || "default";
		const prev = this.#sessions.get(sessionId);
		this.#sessions.set(sessionId, {
			sessionId,
			cwd: payload.cwd?.trim() || prev?.cwd || process.cwd(),
			modelName: payload.modelName?.trim() || prev?.modelName || "auto",
			updatedAt: Date.now(),
		});
		const wasInFlight = this.#turnInFlight.get(sessionId) === true;
		const beginTurn = payload.beginTurn ?? !wasInFlight;
		this.#turnInFlight.set(sessionId, true);
		if (this.#activeSessionIds.has(sessionId) && beginTurn) {
			this.computerPrelude?.onTurnStart?.(sessionId, {
				beginTurn,
			});
		}
	}

	async handleTurnEnd(sessionId: string): Promise<void> {
		const id = sessionId.trim() || "default";
		this.#turnInFlight.set(id, false);
		this.#lastActivity.set(id, Date.now());
		if (!this.#activeSessionIds.has(id)) return;
		await Promise.allSettled([
			this.computerPrelude?.onTurnEnd?.(id),
			this.browserPrelude?.onTurnEnd?.(id),
		]);
	}

	async reapIdleSessions(now = Date.now()): Promise<string[]> {
		const reaped: string[] = [];
		for (const id of Array.from(this.#activeSessionIds)) {
			if ((this.#inFlightEvalCount.get(id) ?? 0) > 0) continue;
			if (this.#turnInFlight.get(id) === true) continue;
			const last = this.#lastActivity.get(id) ?? this.#sessions.get(id)?.updatedAt ?? 0;
			if (now - last >= this.#sessionIdleTtlMs) {
				await this.closeSession(id);
				reaped.push(id);
			}
		}
		return reaped;
	}

	async closeSession(sessionId?: string): Promise<string> {
		const id = sessionId?.trim() || "default";
		this.#sessions.delete(id);
		this.#activeSessionIds.delete(id);
		this.#turnInFlight.delete(id);
		this.#inFlightEvalCount.delete(id);
		this.#lastActivity.delete(id);
		this.#sentGuides.delete(id);
		// EvalService owns registered prelude disposal (`disposeSession`), avoiding double-dispose races.
		await this.evalService.disposeSession(id);
		return id;
	}

	async getStatus(sessionId?: string): Promise<Record<string, unknown>> {
		const ctx = this.resolveSessionContext({ sessionId });
		const [browser, computer] = await Promise.all([
			this.browserPrelude ? this.browserPrelude.getBrowserStatus(ctx.sessionId) : Promise.resolve({ enabled: false }),
			this.computerPrelude ? this.computerPrelude.getComputerStatus(ctx.sessionId) : Promise.resolve({ enabled: false }),
		]);
		return {
			sessionId: ctx.sessionId,
			cwd: ctx.cwd,
			modelName: ctx.modelName,
			stateDir: this.stateDir,
			runtime: { engine: "bun", version: Bun.version },
			features: { browser: this.browserEnabled, computer: this.computerEnabled },
			lsp: { activeServers: this.lspManager.activeServerCount() },
			browser,
			computer,
		};
	}

	async installBrowserRelay(): Promise<unknown> {
		if (!this.browserPrelude) {
			throw new ToolError(
				"Browser Relay is disabled in this runtime installation (re-run install without --no-browser / -NoBrowser to enable).",
			);
		}
		return await this.browserPrelude.installBrowserRelay({
			stateDir: this.stateDir,
			pluginRoot: this.pluginRoot,
		});
	}

	activeSessionCount(): number {
		return this.#activeSessionIds.size;
	}

	async disposeAll(): Promise<void> {
		if (this.#reapTimer) {
			clearInterval(this.#reapTimer);
			this.#reapTimer = null;
		}
		this.#sessions.clear();
		this.#activeSessionIds.clear();
		this.#turnInFlight.clear();
		this.#inFlightEvalCount.clear();
		this.#lastActivity.clear();
		this.#sentGuides.clear();
		// EvalService disposes all kernels and registered preludes once.
		await this.evalService.disposeAll();
	}
}
