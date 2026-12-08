import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { lineHash } from "../eval/js/shared/helpers";
import {
	type LspWorkspaceEdit,
	previewOrApplyWorkspaceEdit,
	resolvePositionInFile,
	uriToFile,
} from "./edits";
import { LspClient, type LspDiagnostic, type LspServerSpec } from "./protocol";

const DEFAULTS_PATH = path.resolve(import.meta.dir, "defaults.json");
const DEFAULT_LSP_IDLE_MS = 30 * 60 * 1000;

const SYMBOL_KINDS: Record<number, string> = {
	1: "file",
	2: "mod",
	3: "ns",
	4: "pkg",
	5: "class",
	6: "meth",
	7: "prop",
	8: "field",
	9: "ctor",
	10: "enum",
	11: "iface",
	12: "fn",
	13: "var",
	14: "const",
	15: "str",
	16: "num",
	17: "bool",
	18: "arr",
	19: "obj",
	20: "key",
	21: "null",
	22: "member",
	23: "struct",
	24: "event",
	25: "op",
	26: "tparam",
};

const SEVERITY_LABEL: Record<number, string> = {
	1: "error",
	2: "warning",
	3: "info",
	4: "hint",
};

export interface LspRequest {
	action:
		| "symbols"
		| "def"
		| "refs"
		| "calls"
		| "hover"
		| "diag"
		| "diag_warm"
		| "rename"
		| "actions"
		| "status"
		| "reload";
	cwd: string;
	file?: string;
	files?: string[];
	line?: number;
	col?: number;
	symbol?: string;
	query?: string;
	kind?: "definition" | "type_definition" | "implementation";
	includeDeclaration?: boolean;
	direction?: "in" | "out" | "both";
	depth?: number;
	newName?: string;
	apply?: boolean;
	all?: boolean;
	actionIndex?: number;
}

function loadServerSpecs(cwd: string, stateDir: string): LspServerSpec[] {
	const raw: Record<string, Omit<LspServerSpec, "name">> = JSON.parse(fs.readFileSync(DEFAULTS_PATH, "utf8"));
	const overridePaths = [
		path.join(stateDir, "lsp.json"),
		path.join(cwd, ".lsp.json"),
	];
	for (const op of overridePaths) {
		if (!fs.existsSync(op)) continue;
		try {
			const extra = JSON.parse(fs.readFileSync(op, "utf8")) as Record<string, Omit<LspServerSpec, "name">>;
			for (const [k, v] of Object.entries(extra)) {
				if (v && typeof v === "object") {
					raw[k] = { ...(raw[k] ?? {}), ...v };
				}
			}
		} catch {}
	}
	return Object.entries(raw).map(([name, cfg]) => ({ name, ...cfg }));
}

function findRootDir(startDir: string, markers: string[], fallback: string): string {
	let cur = path.resolve(startDir);
	while (true) {
		for (const marker of markers) {
			if (marker.includes("*")) {
				// Simple suffix/prefix glob check (e.g. *.xcodeproj)
				const suffix = marker.replace(/^\*/, "");
				try {
					if (fs.readdirSync(cur).some(f => f.endsWith(suffix))) return cur;
				} catch {}
			} else if (fs.existsSync(path.join(cur, marker))) {
				return cur;
			}
		}
		const parent = path.dirname(cur);
		if (parent === cur) break;
		cur = parent;
	}
	return path.resolve(fallback);
}

function resolveExecutable(cmd: string, rootDir: string): string | null {
	// Check local node_modules/.bin first for JS/TS servers
	const localBinName = process.platform === "win32" ? `${cmd}.cmd` : cmd;
	const localBin = path.join(rootDir, "node_modules", ".bin", localBinName);
	if (fs.existsSync(localBin)) return localBin;

	const found = Bun.which(cmd);
	if (found) return found;

	// Check common user tool paths (~/.local/bin, ~/go/bin, ~/.cargo/bin)
	const home = os.homedir();
	const extraDirs = [
		path.join(home, "go", "bin"),
		path.join(home, ".cargo", "bin"),
		path.join(home, ".local", "bin"),
		path.join(home, ".bun", "bin"),
		"/opt/homebrew/bin",
		"/usr/local/bin",
	];
	const exts = process.platform === "win32" ? [".exe", ".cmd", ".bat", ""] : [""];
	for (const d of extraDirs) {
		for (const ext of exts) {
			const cand = path.join(d, cmd + ext);
			if (fs.existsSync(cand)) return cand;
		}
	}
	return null;
}

function readFileLinesSafe(fp: string): string[] | null {
	try {
		return fs.readFileSync(fp, "utf8").split(/\r?\n/);
	} catch {
		return null;
	}
}

function formatLineAnchor(lines: string[] | null, lineNum: number): string {
	const text = lines?.[lineNum - 1];
	return text !== undefined ? `${lineNum}#${lineHash(text)}` : String(lineNum);
}

function formatAnchorSpan(
	lines: string[] | null,
	range: { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } } | undefined,
): { startLn: number; endLn: number; span: string } {
	const startZero = range?.start?.line ?? 0;
	const endZeroRaw = range?.end?.line ?? startZero;
	const endZero =
		endZeroRaw > startZero && range?.end?.character === 0 ? endZeroRaw - 1 : endZeroRaw;
	const startLn = startZero + 1;
	const endLn = Math.max(startLn, endZero + 1);
	const startAnchor = formatLineAnchor(lines, startLn);
	const span = endLn > startLn ? `${startAnchor}-${formatLineAnchor(lines, endLn)}` : startAnchor;
	return { startLn, endLn, span };
}

function formatLocation(loc: Record<string, unknown>, cwd: string): string {
	const uri = String(loc.uri ?? loc.targetUri ?? "");
	const range = (loc.targetRange ?? loc.range ?? loc.targetSelectionRange) as
		| { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } }
		| undefined;
	const fp = uriToFile(uri);
	const rel = path.relative(cwd, fp) || fp;
	const col = (range?.start?.character ?? 0) + 1;
	const lines = readFileLinesSafe(fp);
	const { startLn, span } = formatAnchorSpan(lines, range);
	const text = (lines?.[startLn - 1] ?? "").trim();
	const snippet = text ? `  ${text}` : "";
	return `${rel}:${span}:${col}${snippet}`;
}

function formatHoverContent(contents: unknown): string {
	if (!contents) return "";
	if (typeof contents === "string") return contents;
	if (Array.isArray(contents)) {
		return contents.map(formatHoverContent).filter(Boolean).join("\n\n");
	}
	if (typeof contents === "object") {
		const obj = contents as { kind?: string; value?: string; language?: string };
		if (typeof obj.value === "string") {
			return obj.language ? `\`\`\`${obj.language}\n${obj.value}\n\`\`\`` : obj.value;
		}
	}
	return "";
}

const LEAF_CHILD_KINDS = new Set([7, 8, 13, 14, 22]); // Property, Field, Variable, Constant, EnumMember

function formatDocSymbols(
	items: unknown[],
	fileLines: string[] | null,
	includeLeafChildren = false,
	indent = 0,
): string[] {
	const lines: string[] = [];
	for (const raw of items) {
		if (!raw || typeof raw !== "object") continue;
		const item = raw as Record<string, unknown>;
		const name = String(item.name ?? "");
		const kind = SYMBOL_KINDS[Number(item.kind)] ?? "sym";
		const rawDetail = typeof item.detail === "string" ? item.detail.trim() : "";
		const range = (item.range ?? item.selectionRange ?? (item.location as Record<string, unknown> | undefined)?.range) as
			| { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } }
			| undefined;
		const { span } = formatAnchorSpan(fileLines, range);
		const rawChildren = Array.isArray(item.children) ? item.children : [];
		let keptChildren = rawChildren;
		const leafNames: string[] = [];
		if (!includeLeafChildren && rawChildren.length > 0) {
			keptChildren = [];
			for (const ch of rawChildren) {
				const chObj = ch as Record<string, unknown> | null;
				const chKind = Number(chObj?.kind);
				if (LEAF_CHILD_KINDS.has(chKind)) {
					const chName = String(chObj?.name ?? "").trim();
					if (chName) leafNames.push(chName);
				} else {
					keptChildren.push(ch);
				}
			}
		}

		// Format signature cleanly: merge `fn foo` + `func(...)` and drop redundant `struct{...}` / `interface{...}`
		let head = `${kind} ${name}`;
		if (rawDetail && rawDetail !== "struct{...}" && rawDetail !== "interface{...}") {
			if ((kind === "fn" || kind === "meth") && rawDetail.startsWith("func(")) {
				head += rawDetail.slice(4);
			} else {
				head += `: ${rawDetail}`;
			}
		}
		lines.push(`${"  ".repeat(indent)}${head} (${span})`);
		if (leafNames.length > 0) {
			lines.push(`${"  ".repeat(indent + 1)}fields: ${leafNames.join(", ")}`);
		}
		if (keptChildren.length > 0) {
			lines.push(...formatDocSymbols(keptChildren, fileLines, includeLeafChildren, indent + 1));
		}
	}
	return lines;
}

function findMatchingSymbolRange(
	items: unknown[],
	targetLine: number,
): { start: { line: number; character?: number }; end: { line: number; character?: number } } | null {
	let best: { start: { line: number; character?: number }; end: { line: number; character?: number } } | null = null;
	const walk = (list: unknown[]) => {
		for (const raw of list) {
			if (!raw || typeof raw !== "object") continue;
			const item = raw as Record<string, unknown>;
			const fullRange = item.range as
				| { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } }
				| undefined;
			const selRange = (item.selectionRange ?? fullRange) as
				| { start?: { line?: number }; end?: { line?: number } }
				| undefined;
			const selLine = selRange?.start?.line;
			const fullStart = fullRange?.start?.line;
			const fullEnd = fullRange?.end?.line;
			if (
				typeof fullStart === "number" &&
				typeof fullEnd === "number" &&
				fullEnd > fullStart &&
				(selLine === targetLine || fullStart === targetLine)
			) {
				if (!best || fullEnd - fullStart < best.end.line - best.start.line) {
					best = {
						start: { line: fullStart, character: fullRange?.start?.character },
						end: { line: fullEnd, character: fullRange?.end?.character },
					};
				}
			}
			if (Array.isArray(item.children) && item.children.length > 0) {
				walk(item.children);
			}
		}
	};
	walk(items);
	return best;
}

function formatDiagnostics(diags: LspDiagnostic[], relFile: string, absFile?: string): string {
	if (diags.length === 0) return `${relFile}: no diagnostics`;
	const fileLines = absFile ? readFileLinesSafe(absFile) : null;
	return diags
		.map(d => {
			const sev = SEVERITY_LABEL[d.severity ?? 1] ?? "error";
			const { span } = formatAnchorSpan(fileLines, d.range);
			const col = d.range.start.character + 1;
			const src = d.source ? `[${d.source}${d.code !== undefined ? `:${d.code}` : ""}] ` : "";
			return `${relFile}:${span}:${col} ${sev}: ${src}${d.message.replace(/\s+/g, " ").trim()}`;
		})
		.join("\n");
}

export class LspManager {
	readonly stateDir: string;
	readonly idleTimeoutMs: number;
	#clients = new Map<string, LspClient>();

	constructor(options: { stateDir: string; idleTimeoutMs?: number }) {
		this.stateDir = options.stateDir;
		this.idleTimeoutMs = options.idleTimeoutMs ?? DEFAULT_LSP_IDLE_MS;
	}

	activeServerCount(): number {
		return this.#clients.size;
	}

	async reapIdle(): Promise<number> {
		if (this.idleTimeoutMs <= 0) return 0;
		const now = Date.now();
		let reaped = 0;
		for (const [key, client] of Array.from(this.#clients.entries())) {
			if (!client.alive || now - client.lastUsedAt >= this.idleTimeoutMs) {
				this.#clients.delete(key);
				await client.shutdown();
				reaped++;
			}
		}
		return reaped;
	}

	async disposeAll(): Promise<void> {
		const clients = Array.from(this.#clients.values());
		this.#clients.clear();
		await Promise.all(clients.map(c => c.shutdown()));
	}

	async #getClientForFile(filePath: string, cwd: string): Promise<LspClient> {
		const abs = path.resolve(cwd, filePath);
		if (!fs.existsSync(abs)) {
			throw new Error(`File not found: ${abs}`);
		}
		const ext = path.extname(abs).toLowerCase();
		const specs = loadServerSpecs(cwd, this.stateDir).filter(s => s.fileTypes.includes(ext));
		if (specs.length === 0) {
			throw new Error(`No LSP server configured for extension "${ext || "(none)"}".`);
		}

		const tried: string[] = [];
		for (const spec of specs) {
			const rootDir = findRootDir(path.dirname(abs), spec.rootMarkers, cwd);
			const resolved = resolveExecutable(spec.command, rootDir);
			if (!resolved) {
				tried.push(`${spec.name} (${spec.command})`);
				continue;
			}
			const key = `${spec.name}::${rootDir}`;
			let client = this.#clients.get(key);
			if (client && !client.alive) {
				this.#clients.delete(key);
				client = undefined;
			}
			if (!client) {
				client = new LspClient(spec, rootDir, resolved);
				this.#clients.set(key, client);
			}
			await client.ensureInitialized();
			return client;
		}
		throw new Error(
			`No installed LSP server found for "${ext}". Checked: ${tried.join(", ")}. Install one or add an entry to ~/.gemini/omp-runtime/lsp.json.`,
		);
	}

	async #getClientsForWorkspace(cwd: string): Promise<LspClient[]> {
		const absCwd = path.resolve(cwd);
		// Reuse already-active clients whose root matches or contains cwd
		const active = Array.from(this.#clients.values()).filter(
			c => c.alive && (absCwd.startsWith(c.rootDir) || c.rootDir.startsWith(absCwd)),
		);
		if (active.length > 0) return active;

		// Otherwise detect servers matching rootMarkers in cwd
		const specs = loadServerSpecs(absCwd, this.stateDir);
		const started: LspClient[] = [];
		const seenExts = new Set<string>();
		for (const spec of specs) {
			if (spec.fileTypes.every(e => seenExts.has(e))) continue;
			const hasMarker = spec.rootMarkers.some(m => m !== ".git" && fs.existsSync(path.join(absCwd, m)));
			if (!hasMarker) continue;
			const resolved = resolveExecutable(spec.command, absCwd);
			if (!resolved) continue;
			const key = `${spec.name}::${absCwd}`;
			let client = this.#clients.get(key);
			if (!client || !client.alive) {
				client = new LspClient(spec, absCwd, resolved);
				this.#clients.set(key, client);
			}
			try {
				await client.ensureInitialized();
				started.push(client);
				for (const e of spec.fileTypes) seenExts.add(e);
			} catch {}
		}
		return started;
	}

	async #enrichLocationRange(
		loc: Record<string, unknown>,
		client: LspClient,
		docSymCache: Map<string, unknown[] | null>,
	): Promise<Record<string, unknown>> {
		const rng = (loc.targetRange ?? loc.range ?? loc.targetSelectionRange) as
			| { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } }
			| undefined;
		const startLine = rng?.start?.line;
		const endLine = rng?.end?.line ?? startLine;
		if (typeof startLine !== "number" || (typeof endLine === "number" && endLine > startLine)) {
			return loc;
		}
		const uri = String(loc.uri ?? loc.targetUri ?? "");
		if (!uri) return loc;
		const fp = uriToFile(uri);
		if (!fs.existsSync(fp)) return loc;
		if (!docSymCache.has(fp)) {
			try {
				const syncedUri = client.syncDocument(fp);
				const syms = (await client.request("textDocument/documentSymbol", {
					textDocument: { uri: syncedUri },
				})) as unknown[] | null;
				docSymCache.set(fp, Array.isArray(syms) ? syms : null);
			} catch {
				docSymCache.set(fp, null);
			}
		}
		const syms = docSymCache.get(fp);
		if (!syms) return loc;
		const matched = findMatchingSymbolRange(syms, startLine);
		if (!matched) return loc;
		return {
			...loc,
			targetRange: {
				start: { line: matched.start.line, character: rng?.start?.character ?? matched.start.character ?? 0 },
				end: matched.end,
			},
		};
	}

	async handle(req: LspRequest): Promise<Record<string, unknown>> {
		const cwd = path.resolve(req.cwd || process.cwd());

		if (req.action === "status") {
			const active = Array.from(this.#clients.entries()).map(([key, c]) => ({
				key,
				server: c.spec.name,
				rootDir: c.rootDir,
				alive: c.alive,
				idleSec: Math.round((Date.now() - c.lastUsedAt) / 1000),
			}));
			const specs = loadServerSpecs(cwd, this.stateDir);
			const available = specs
				.filter(s => resolveExecutable(s.command, cwd) !== null)
				.map(s => ({ server: s.name, command: s.command, fileTypes: s.fileTypes }));
			return { active, available };
		}

		if (req.action === "reload") {
			const reloaded: string[] = [];
			for (const [key, client] of Array.from(this.#clients.entries())) {
				if (cwd.startsWith(client.rootDir) || client.rootDir.startsWith(cwd)) {
					this.#clients.delete(key);
					await client.shutdown();
					reloaded.push(key);
				}
			}
			return { reloaded };
		}

		// Zero-latency warm diagnostic check: ONLY queries already-running LSP servers
		// and returns strictly Error-level (severity === 1) diagnostics.
		if (req.action === "diag_warm") {
			const fileList = req.files && req.files.length > 0 ? req.files : req.file ? [req.file] : [];
			const results = await Promise.all(
				fileList.map(async fp => {
					const abs = path.resolve(cwd, fp);
					if (!fs.existsSync(abs)) return null;
					const ext = path.extname(abs).toLowerCase();
					const warmClient = Array.from(this.#clients.values()).find(
						c => c.alive && c.spec.fileTypes.includes(ext) && abs.startsWith(c.rootDir),
					);
					if (!warmClient) return null;
					try {
						const diags = await warmClient.getDiagnostics(abs, 500);
						const errors = diags.filter(d => (d.severity ?? 1) === 1);
						if (errors.length === 0) return null;
						const rel = path.relative(cwd, abs) || abs;
						return { text: formatDiagnostics(errors, rel, abs), count: errors.length };
					} catch {
						return null;
					}
				}),
			);
			const nonNull = results.filter((r): r is { text: string; count: number } => r !== null);
			return {
				text: nonNull.map(r => r.text).join("\n"),
				count: nonNull.reduce((sum, r) => sum + r.count, 0),
			};
		}

		if (req.action === "symbols") {
			const fileList =
				req.files && req.files.length > 0 ? req.files : req.file ? [req.file] : [];
			if (fileList.length > 0) {
				const blocks = await Promise.all(
					fileList.map(async fp => {
						const abs = path.resolve(cwd, fp);
						const rel = path.relative(cwd, abs) || fp;
						try {
							const client = await this.#getClientForFile(abs, cwd);
							const uri = client.syncDocument(abs);
							const res = (await client.request("textDocument/documentSymbol", {
								textDocument: { uri },
							})) as unknown[] | null;
							if (!res || res.length === 0) {
								return `# ${rel}: no symbols found`;
							}
							const fileLines = readFileLinesSafe(abs);
							const fileMeta = fileLines ? `, ${fileLines.length} lines` : "";
							return `# ${rel} (${client.spec.name}${fileMeta})\n${formatDocSymbols(res, fileLines, Boolean(req.all)).join("\n")}`;
						} catch (err) {
							const msg = err instanceof Error ? err.message : String(err);
							return `# ${rel}\n[error: ${msg}]`;
						}
					}),
				);
				return { text: blocks.join("\n\n") };
			}
			if (!req.query) {
				throw new Error("symbols requires either a file path or { query }");
			}
			const clients = await this.#getClientsForWorkspace(cwd);
			if (clients.length === 0) {
				throw new Error(
					`No active or detected LSP server for ${cwd}. Pass a file path first (e.g. await lsp.symbols("file")) to warm up the server.`,
				);
			}
			const out: string[] = [];
			for (const client of clients) {
				try {
					const res = (await client.request("workspace/symbol", { query: req.query })) as
						| Array<Record<string, unknown>>
						| null;
					if (!res) continue;
					const docSymCache = new Map<string, unknown[] | null>();
					let enrichedCount = 0;
					for (const item of res) {
						const name = String(item.name ?? "");
						const kind = SYMBOL_KINDS[Number(item.kind)] ?? "Symbol";
						const container = item.containerName ? ` (${item.containerName})` : "";
						let loc = item.location as Record<string, unknown> | undefined;
						if (loc && enrichedCount < 25) {
							loc = await this.#enrichLocationRange(loc, client, docSymCache);
							enrichedCount++;
						}
						const where = loc ? formatLocation(loc, cwd) : "";
						out.push(`${kind} ${name}${container} — ${where}`);
					}
				} catch {}
			}
			return { text: out.length > 0 ? out.join("\n") : `No workspace symbols matching "${req.query}"` };
		}

		if (req.action === "diag") {
			const fileList = req.files && req.files.length > 0 ? req.files : req.file ? [req.file] : [];
			if (fileList.length === 0) throw new Error("diag requires a file path or array of file paths");
			const results = await Promise.all(
				fileList.map(async fp => {
					const absFile = path.resolve(cwd, fp);
					const relFile = path.relative(cwd, absFile) || fp;
					try {
						const c = await this.#getClientForFile(absFile, cwd);
						c.syncDocument(absFile);
						const diags = await c.getDiagnostics(absFile);
						return { text: formatDiagnostics(diags, relFile, absFile), count: diags.length };
					} catch (err) {
						const msg = err instanceof Error ? err.message : String(err);
						return { text: `${relFile}: [error: ${msg}]`, count: 0 };
					}
				}),
			);
			return {
				text: results.map(r => r.text).join("\n\n"),
				count: results.reduce((sum, r) => sum + r.count, 0),
			};
		}

		if (!req.file) {
			throw new Error(`${req.action} requires a file path`);
		}
		const abs = path.resolve(cwd, req.file);
		const client = await this.#getClientForFile(abs, cwd);
		const uri = client.syncDocument(abs);

		if ((typeof req.line !== "number" || req.line < 1) && !req.symbol) {
			throw new Error(`${req.action} requires <file:line> or (<file>, <symbol>)`);
		}
		const position = resolvePositionInFile(abs, req.line, req.symbol, req.col);

		if (req.action === "def") {
			const methodMap = {
				definition: "textDocument/definition",
				type_definition: "textDocument/typeDefinition",
				implementation: "textDocument/implementation",
			} as const;
			const method = methodMap[req.kind ?? "definition"];
			const raw = await client.request(method, { textDocument: { uri }, position });
			const locs = (Array.isArray(raw) ? raw : raw ? [raw] : []) as Array<Record<string, unknown>>;
			if (locs.length === 0) return { text: "No definition found." };
			const docSymCache = new Map<string, unknown[] | null>();
			const enriched = await Promise.all(locs.map(l => this.#enrichLocationRange(l, client, docSymCache)));
			return { text: enriched.map(l => formatLocation(l, cwd)).join("\n") };
		}

		if (req.action === "refs") {
			const raw = (await client.request("textDocument/references", {
				textDocument: { uri },
				position,
				context: { includeDeclaration: req.includeDeclaration !== false },
			})) as Array<Record<string, unknown>> | null;
			if (!raw || raw.length === 0) return { text: "No references found." };
			const shown = raw.map(l => formatLocation(l, cwd));
			return { text: `${raw.length} reference(s):\n${shown.join("\n")}`, count: raw.length };
		}

		if (req.action === "calls") {
			const dir = req.direction ?? "both";
			const maxDepth = Math.max(1, Math.min(3, typeof req.depth === "number" ? req.depth : 1));
			const prepared = (await client.request("textDocument/prepareCallHierarchy", {
				textDocument: { uri },
				position,
			})) as Array<Record<string, unknown>> | null;
			if (!prepared || prepared.length === 0) {
				return { text: "No call hierarchy item found at this symbol." };
			}

			const linesCache = new Map<string, string[] | null>();
			const getCachedLines = (fp: string): string[] | null => {
				if (!linesCache.has(fp)) linesCache.set(fp, readFileLinesSafe(fp));
				return linesCache.get(fp) ?? null;
			};
			const fmtItem = (item: Record<string, unknown>): string => {
				const name = String(item.name ?? "");
				const kind = SYMBOL_KINDS[Number(item.kind)] ?? "Symbol";
				const itemUri = String(item.uri ?? "");
				const fp = uriToFile(itemUri);
				const relFile = path.relative(cwd, fp) || fp;
				const rng = (item.range ?? item.selectionRange) as
					| { start?: { line?: number; character?: number }; end?: { line?: number; character?: number } }
					| undefined;
				const { span } = formatAnchorSpan(getCachedLines(fp), rng);
				return `${kind} ${name} (${relFile}:${span})`;
			};
			const itemKey = (item: Record<string, unknown>): string => {
				const rng = (item.selectionRange ?? item.range) as { start?: { line?: number; character?: number } } | undefined;
				return `${String(item.uri ?? "")}:${rng?.start?.line ?? 0}:${rng?.start?.character ?? 0}:${String(item.name ?? "")}`;
			};

			const lines: string[] = [];
			const expand = async (
				item: Record<string, unknown>,
				mode: "in" | "out",
				depth: number,
				indent: number,
				visited: Set<string>,
			): Promise<void> => {
				if (depth > maxDepth) return;
				const method = mode === "in" ? "callHierarchy/incomingCalls" : "callHierarchy/outgoingCalls";
				const arrow = mode === "in" ? "<-" : "->";
				let calls: Array<Record<string, unknown>> | null = null;
				try {
					calls = (await client.request(method, { item })) as Array<Record<string, unknown>> | null;
				} catch {
					return;
				}
				if (!calls || calls.length === 0) return;
				for (const entry of calls) {
					const target = (mode === "in" ? entry.from : entry.to) as Record<string, unknown> | undefined;
					if (!target) continue;
					const key = itemKey(target);
					const isCycle = visited.has(key);
					lines.push(`${"  ".repeat(indent)}${arrow} ${fmtItem(target)}${isCycle ? " (cycle)" : ""}`);
					if (!isCycle && depth < maxDepth) {
						const nextVisited = new Set(visited);
						nextVisited.add(key);
						await expand(target, mode, depth + 1, indent + 1, nextVisited);
					}
				}
			};

			for (const root of prepared) {
				lines.push(fmtItem(root));
				const rootVisited = new Set<string>([itemKey(root)]);
				if (dir === "in" || dir === "both") {
					await expand(root, "in", 1, 1, rootVisited);
				}
				if (dir === "out" || dir === "both") {
					await expand(root, "out", 1, 1, rootVisited);
				}
			}
			return { text: lines.join("\n") };
		}

		if (req.action === "hover") {
			const raw = (await client.request("textDocument/hover", {
				textDocument: { uri },
				position,
			})) as { contents?: unknown } | null;
			const text = formatHoverContent(raw?.contents);
			return { text: text || "No hover info available." };
		}

		if (req.action === "rename") {
			if (!req.newName) throw new Error("rename requires <new_name>");
			const edit = (await client.request("textDocument/rename", {
				textDocument: { uri },
				position,
				newName: req.newName,
			})) as LspWorkspaceEdit | null;
			if (!edit) return { text: "LSP server returned no edits for rename." };
			const summary = previewOrApplyWorkspaceEdit(edit, cwd, Boolean(req.apply));
			if (summary.applied && summary.filesChanged.length > 0) {
				client.resyncFiles(summary.filesChanged);
			}
			const header = summary.applied
				? `Applied rename (${summary.editCount} edit(s) across ${summary.filesChanged.length} file(s)):`
				: `Preview rename (${summary.editCount} edit(s) across ${summary.filesChanged.length} file(s)) — pass { apply: true } to write:`;
			return { text: `${header}\n${summary.preview}`, ...summary };
		}

		if (req.action === "actions") {
			const diags = await client.getDiagnostics(abs, 500);
			const lineDiags = diags.filter(
				d => d.range.start.line <= position.line && d.range.end.line >= position.line,
			);
			const raw = (await client.request("textDocument/codeAction", {
				textDocument: { uri },
				range: { start: position, end: position },
				context: { diagnostics: lineDiags },
			})) as Array<Record<string, unknown>> | null;
			if (!raw || raw.length === 0) return { text: "No code actions available at this location." };

			if (typeof req.actionIndex === "number") {
				const chosen = raw[req.actionIndex];
				if (!chosen) {
					throw new Error(`Code action index ${req.actionIndex} out of range (0..${raw.length - 1})`);
				}
				let edit = chosen.edit as LspWorkspaceEdit | undefined;
				if (!edit && client.capabilities.codeActionProvider) {
					try {
						const resolved = (await client.request("codeAction/resolve", chosen)) as Record<string, unknown> | null;
						if (resolved?.edit) edit = resolved.edit as LspWorkspaceEdit;
					} catch {}
				}
				if (!edit) {
					throw new Error(`Code action "${String(chosen.title ?? "")}" has no workspace edit (command-only action).`);
				}
				const summary = previewOrApplyWorkspaceEdit(edit, cwd, true);
				if (summary.filesChanged.length > 0) client.resyncFiles(summary.filesChanged);
				return {
					text: `Applied code action [${req.actionIndex}] "${String(chosen.title ?? "")}" (${summary.editCount} edit(s)):\n${summary.preview}`,
					...summary,
				};
			}

			const list = raw.map((a, idx) => {
				const kind = a.kind ? ` [${a.kind}]` : "";
				return `[${idx}] ${String(a.title ?? "(untitled)")}${kind}`;
			});
			return { text: list.join("\n"), count: raw.length };
		}

		throw new Error(`Unknown LSP action: ${String(req.action)}`);
	}
}
