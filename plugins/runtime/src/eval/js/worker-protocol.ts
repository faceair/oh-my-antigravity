import { ToolAbortError, ToolError } from "../../contracts";
import type { EvalDisplayOutput } from "../types";

export interface EvalPreludeSource {
	name: string;
	exports: string[];
	source: string;
}

export interface SessionSnapshot {
	cwd: string;
	sessionId: string;
	localRoots?: Record<string, string>;
	preludes?: EvalPreludeSource[];
	packageRoot?: string;
}

export interface RunErrorPayload {
	name?: string;
	message: string;
	stack?: string;
	isAbort?: boolean;
	isToolError?: boolean;
}

const INTERNAL_STACK_FRAME_RE =
	/^\s+at\s+(?:eval\s+\(unknown\)|<parse>\s+\(:0\)|processTicksAndRejections\b|.*(?:[\\/]src[\\/](?:eval|lsp)[\\/]|bridge-timeout\.ts|preludes\.ts))/;

function cleanUserStack(stack: string | undefined): string | undefined {
	if (!stack) return undefined;
	const lines = stack.split("\n");
	if (lines.length <= 1) return stack;
	const kept = [lines[0]!];
	for (let i = 1; i < lines.length; i++) {
		if (!INTERNAL_STACK_FRAME_RE.test(lines[i]!)) {
			kept.push(lines[i]!);
		}
	}
	return kept.join("\n");
}

export function evalErrorPayload(error: unknown): RunErrorPayload {
	if (!(error instanceof Error)) {
		return { message: String(error) };
	}
	const isToolError = error instanceof ToolError;
	return {
		name: error.name,
		message: error.message,
		stack: isToolError ? undefined : cleanUserStack(error.stack),
		isAbort: error instanceof ToolAbortError || error.name === "AbortError",
		isToolError,
	};
}

export type ToolReply = { ok: true; value: unknown } | { ok: false; error: RunErrorPayload };

export function errorFromRunPayload(payload: RunErrorPayload): Error {
	if (payload.isAbort) {
		const err = new ToolAbortError(payload.message || "Operation aborted");
		if (payload.stack) err.stack = payload.stack;
		return err;
	}
	const ctor = payload.isToolError ? ToolError : Error;
	const error = new ctor(payload.message);
	if (payload.name) error.name = payload.name;
	if (payload.stack) {
		error.stack = payload.stack;
	} else if (payload.isToolError) {
		error.stack = `${error.name}: ${error.message}`;
	}
	return error;
}

export type WorkerInbound =
	| { type: "init"; snapshot: SessionSnapshot }
	| {
			type: "run";
			runId: string;
			code: string;
			filename: string;
			snapshot: SessionSnapshot;
	  }
	| { type: "tool-reply"; id: string; reply: ToolReply }
	| { type: "close" };

export type WorkerOutbound =
	| { type: "ready" }
	| { type: "init-failed"; error: RunErrorPayload }
	| { type: "text"; runId: string; chunk: string }
	| { type: "display"; runId: string; output: EvalDisplayOutput }
	| { type: "tool-call"; id: string; runId: string; name: string; args: unknown }
	| { type: "result"; runId: string; ok: true; value?: unknown }
	| { type: "result"; runId: string; ok: false; error: RunErrorPayload }
	| { type: "log"; level: "debug" | "warn" | "error"; msg: string; meta?: Record<string, unknown> }
	| { type: "closed" };

export interface Transport {
	send(msg: WorkerOutbound): void;
	onMessage(handler: (msg: WorkerInbound) => void): () => void;
	close(): void;
}
