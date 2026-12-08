import { type EvalPrelude, type PreludeInvokeContext, ToolAbortError, ToolError, type ToolResult } from "../contracts";
import type { LspManager, LspRequest } from "./manager";

const LSP_PRELUDE_JS = `
(() => {
	const parseLoc = spec => {
		const s = String(spec);
		const parts = s.split(":");
		if (parts.length >= 3 && /^\\d+$/.test(parts[parts.length - 1]) && /^\\d+$/.test(parts[parts.length - 2])) {
			const col = Number(parts.pop());
			const line = Number(parts.pop());
			return { file: parts.join(":"), line, col };
		}
		if (parts.length >= 2 && /^\\d+$/.test(parts[parts.length - 1])) {
			const line = Number(parts.pop());
			return { file: parts.join(":"), line };
		}
		return { file: s };
	};
	const call = async payload => {
		const res = await globalThis.__omp_prelude__("lsp", payload);
		if (typeof res === "string") return res;
		if (res && typeof res === "object" && typeof res.text === "string") return res.text;
		return res;
	};
	globalThis.lsp = Object.freeze({
		symbols: async (target, opts = {}) => {
			const extra = opts && typeof opts === "object" ? { all: Boolean(opts.all) } : {};
			if (typeof target === "string") return call({ action: "symbols", file: target, ...extra });
			if (Array.isArray(target)) return call({ action: "symbols", files: target, ...extra });
			if (target && typeof target === "object") return call({ action: "symbols", ...target });
			throw new TypeError("lsp.symbols() expects a file path, array of file paths, or { query }");
		},
		def: async (loc, symbol, opts = {}) => {
			const { file, line, col } = parseLoc(loc);
			const kind = opts.type ? "type_definition" : opts.impl ? "implementation" : "definition";
			return call({ action: "def", file, line, col, symbol, kind });
		},
		refs: async (loc, symbol, opts = {}) => {
			const { file, line, col } = parseLoc(loc);
			return call({ action: "refs", file, line, col, symbol, includeDeclaration: opts.includeDeclaration !== false });
		},
		calls: async (loc, symbol, opts = {}) => {
			const { file, line, col } = parseLoc(loc);
			return call({ action: "calls", file, line, col, symbol, direction: opts.direction, depth: opts.depth });
		},
		hover: async (loc, symbol) => {
			const { file, line, col } = parseLoc(loc);
			return call({ action: "hover", file, line, col, symbol });
		},
		diag: async target => {
			if (typeof target === "string") return call({ action: "diag", file: target });
			if (Array.isArray(target)) return call({ action: "diag", files: target });
			throw new TypeError("lsp.diag() expects a file path or array of file paths");
		},
		rename: async (loc, symbol, newName, opts = {}) => {
			const { file, line, col } = parseLoc(loc);
			return call({ action: "rename", file, line, col, symbol, newName, apply: Boolean(opts.apply) });
		},
		actions: async (loc, symbol, opts = {}) => {
			const { file, line, col } = parseLoc(loc);
			const payload = { action: "actions", file, line, col, symbol };
			if (typeof opts.apply === "number") payload.actionIndex = opts.apply;
			return call(payload);
		},
		status: async () => call({ action: "status" }),
		reload: async () => call({ action: "reload" }),
	});
})();
`;

export function createLspPrelude(manager: LspManager): EvalPrelude {
	return {
		name: "lsp",
		exports: ["lsp"],
		javascript: LSP_PRELUDE_JS,
		async invoke(parameters: unknown, context: PreludeInvokeContext): Promise<ToolResult> {
			const p = (parameters && typeof parameters === "object" ? parameters : {}) as Record<string, unknown>;
			const req: LspRequest = {
				action: String(p.action ?? "") as LspRequest["action"],
				cwd: typeof p.cwd === "string" && p.cwd ? p.cwd : context.session.cwd,
				file: typeof p.file === "string" ? p.file : undefined,
				files: Array.isArray(p.files) ? p.files.filter((x): x is string => typeof x === "string") : undefined,
				line: typeof p.line === "number" ? p.line : undefined,
				col: typeof p.col === "number" ? p.col : undefined,
				symbol: typeof p.symbol === "string" ? p.symbol : undefined,
				query: typeof p.query === "string" ? p.query : undefined,
				kind:
					p.kind === "definition" || p.kind === "type_definition" || p.kind === "implementation"
						? p.kind
						: undefined,
				includeDeclaration: typeof p.includeDeclaration === "boolean" ? p.includeDeclaration : undefined,
				direction: p.direction === "in" || p.direction === "out" || p.direction === "both" ? p.direction : undefined,
				depth: typeof p.depth === "number" ? p.depth : undefined,
				newName: typeof p.newName === "string" ? p.newName : undefined,
				apply: typeof p.apply === "boolean" ? p.apply : undefined,
				all: typeof p.all === "boolean" ? p.all : undefined,
				actionIndex: typeof p.actionIndex === "number" ? p.actionIndex : undefined,
			};
			let data: Record<string, unknown>;
			try {
				data = await manager.handle(req);
			} catch (err) {
				if (err instanceof ToolError || err instanceof ToolAbortError) throw err;
				throw new ToolError(err instanceof Error ? err.message : String(err));
			}
			const text = typeof data.text === "string" ? data.text : JSON.stringify(data, null, 2);
			return {
				content: [{ type: "text", text }],
				details: data,
			};
		},
	};
}
