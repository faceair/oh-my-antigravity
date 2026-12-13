import * as fs from "node:fs";
import * as path from "node:path";
import { fileToUri, uriToFile } from "./edits";

export interface LspServerSpec {
	name: string;
	command: string;
	args: string[];
	fileTypes: string[];
	rootMarkers: string[];
	initOptions?: Record<string, unknown>;
	settings?: Record<string, unknown>;
}

export interface LspDiagnostic {
	range: { start: { line: number; character: number }; end: { line: number; character: number } };
	severity?: number; // 1=Error, 2=Warning, 3=Info, 4=Hint
	code?: string | number;
	source?: string;
	message: string;
}

interface PendingReq {
	resolve: (val: unknown) => void;
	reject: (err: Error) => void;
	timer: ReturnType<typeof setTimeout>;
}

interface OpenDocState {
	uri: string;
	version: number;
	mtimeMs: number;
	size: number;
}

const EXT_TO_LANG: Record<string, string> = {
	".ts": "typescript",
	".tsx": "typescriptreact",
	".mts": "typescript",
	".cts": "typescript",
	".js": "javascript",
	".jsx": "javascriptreact",
	".mjs": "javascript",
	".cjs": "javascript",
	".py": "python",
	".pyi": "python",
	".go": "go",
	".rs": "rust",
	".c": "c",
	".h": "c",
	".cpp": "cpp",
	".cc": "cpp",
	".cxx": "cpp",
	".hpp": "cpp",
	".hxx": "cpp",
	".m": "objective-c",
	".mm": "objective-cpp",
	".swift": "swift",
	".zig": "zig",
	".java": "java",
	".kt": "kotlin",
	".kts": "kotlin",
	".dart": "dart",
	".lua": "lua",
	".sh": "shellscript",
	".bash": "shellscript",
	".zsh": "shellscript",
	".rb": "ruby",
	".php": "php",
	".vue": "vue",
	".svelte": "svelte",
	".yaml": "yaml",
	".yml": "yaml",
	".tf": "terraform",
	".json": "json",
	".jsonc": "jsonc",
};

function guessLanguageId(filePath: string): string {
	const ext = path.extname(filePath).toLowerCase();
	return EXT_TO_LANG[ext] ?? (ext.slice(1) || "plaintext");
}

export class LspClient {
	readonly spec: LspServerSpec;
	readonly rootDir: string;
	readonly resolvedCommand: string;

	#proc: ReturnType<typeof Bun.spawn> | null = null;
	#nextId = 1;
	#pending = new Map<number, PendingReq>();
	#openDocs = new Map<string, OpenDocState>();
	#diagnostics = new Map<string, LspDiagnostic[]>();
	#diagWaiters = new Map<string, Array<(diags: LspDiagnostic[]) => void>>();
	#capabilities: Record<string, unknown> = {};
	#initialized = false;
	#initPromise: Promise<void> | null = null;
	#dead = false;
	#stderrTail = "";
	lastUsedAt = Date.now();

	constructor(spec: LspServerSpec, rootDir: string, resolvedCommand: string) {
		this.spec = spec;
		this.rootDir = path.resolve(rootDir);
		this.resolvedCommand = resolvedCommand;
	}

	get alive(): boolean {
		return !this.#dead && this.#proc !== null;
	}

	get capabilities(): Record<string, unknown> {
		return this.#capabilities;
	}

	touch(): void {
		this.lastUsedAt = Date.now();
	}

	async ensureInitialized(): Promise<void> {
		this.touch();
		if (this.#initialized && !this.#dead) return;
		if (this.#initPromise) return this.#initPromise;
		this.#initPromise = this.#startAndInitialize().finally(() => {
			this.#initPromise = null;
		});
		return this.#initPromise;
	}

	async #startAndInitialize(): Promise<void> {
		this.#dead = false;
		const proc = Bun.spawn([this.resolvedCommand, ...this.spec.args], {
			cwd: this.rootDir,
			stdin: "pipe",
			stdout: "pipe",
			stderr: "pipe",
			windowsHide: true,
		});
		this.#proc = proc;

		void this.#readStdout(proc);
		void this.#readStderr(proc);
		void proc.exited.then(code => {
			this.#dead = true;
			this.#initialized = false;
			const detail = this.#stderrTail.trim() ? `: ${this.#stderrTail.trim().slice(-400)}` : "";
			for (const [, p] of this.#pending) {
				clearTimeout(p.timer);
				p.reject(new Error(`LSP server ${this.spec.name} exited (code=${code})${detail}`));
			}
			this.#pending.clear();
		});

		const rootUri = fileToUri(this.rootDir);
		const initResult = (await this.request(
			"initialize",
			{
				processId: process.pid,
				clientInfo: { name: "oh-my-antigravity", version: "1.0.0" },
				rootPath: this.rootDir,
				rootUri,
				workspaceFolders: [{ uri: rootUri, name: path.basename(this.rootDir) }],
				initializationOptions: this.spec.initOptions ?? {},
				capabilities: {
					workspace: {
						configuration: true,
						workspaceFolders: true,
						workspaceEdit: {
							documentChanges: true,
							resourceOperations: ["create", "rename", "delete"],
						},
						symbol: { dynamicRegistration: false },
					},
					textDocument: {
						synchronization: { dynamicRegistration: false, didSave: true },
						hover: { contentFormat: ["markdown", "plaintext"] },
						definition: { linkSupport: true },
						typeDefinition: { linkSupport: true },
						implementation: { linkSupport: true },
						references: {},
						callHierarchy: { dynamicRegistration: false },
						documentSymbol: { hierarchicalDocumentSymbolSupport: true },
						rename: { prepareSupport: true },
						codeAction: {
							codeActionLiteralSupport: {
								codeActionKind: {
									valueSet: [
										"",
										"quickfix",
										"refactor",
										"refactor.extract",
										"refactor.inline",
										"refactor.rewrite",
										"source",
										"source.organizeImports",
									],
								},
							},
							resolveSupport: { properties: ["edit"] },
						},
						publishDiagnostics: { relatedInformation: true },
						diagnostic: { dynamicRegistration: false },
					},
					window: { workDoneProgress: true },
				},
			},
			25_000,
		)) as { capabilities?: Record<string, unknown> } | null;

		this.#capabilities = initResult?.capabilities ?? {};
		this.notify("initialized", {});
		if (this.spec.settings && Object.keys(this.spec.settings).length > 0) {
			this.notify("workspace/didChangeConfiguration", { settings: this.spec.settings });
		}
		this.#initialized = true;
	}

	async #readStderr(proc: ReturnType<typeof Bun.spawn>): Promise<void> {
		if (!proc.stderr || typeof proc.stderr === "number") return;
		const reader = proc.stderr.getReader();
		const dec = new TextDecoder();
		try {
			while (true) {
				const { done, value } = await reader.read();
				if (done) break;
				this.#stderrTail = (this.#stderrTail + dec.decode(value, { stream: true })).slice(-2000);
			}
		} catch {}
	}

	async #readStdout(proc: ReturnType<typeof Bun.spawn>): Promise<void> {
		if (!proc.stdout || typeof proc.stdout === "number") return;
		const reader = proc.stdout.getReader();
		let buf: Buffer = Buffer.alloc(0);
		try {
			while (true) {
				const { done, value } = await reader.read();
				if (done) break;
				buf = Buffer.concat([buf, Buffer.from(value)]);
				while (true) {
					const headerEnd = buf.indexOf("\r\n\r\n");
					if (headerEnd < 0) break;
					const headerText = buf.subarray(0, headerEnd).toString("ascii");
					const m = /Content-Length:\s*(\d+)/i.exec(headerText);
					if (!m) {
						// Drop malformed prefix
						buf = buf.subarray(headerEnd + 4);
						continue;
					}
					const contentLen = Number.parseInt(m[1]!, 10);
					const totalLen = headerEnd + 4 + contentLen;
					if (buf.length < totalLen) break;
					const bodyBytes = buf.subarray(headerEnd + 4, totalLen);
					buf = buf.subarray(totalLen);
					try {
						const msg = JSON.parse(bodyBytes.toString("utf8")) as Record<string, unknown>;
						this.#onMessage(msg);
					} catch {}
				}
			}
		} catch {}
	}

	#writeRaw(payload: Record<string, unknown>): void {
		if (!this.#proc || !this.#proc.stdin || typeof this.#proc.stdin === "number" || this.#dead) {
			throw new Error(`LSP server ${this.spec.name} is not running`);
		}
		const body = Buffer.from(JSON.stringify(payload), "utf8");
		const header = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
		this.#proc.stdin.write(header);
		this.#proc.stdin.write(body);
	}

	#onMessage(msg: Record<string, unknown>): void {
		// Response to our request
		if (msg.id !== undefined && msg.method === undefined) {
			const id = Number(msg.id);
			const pending = this.#pending.get(id);
			if (!pending) return;
			this.#pending.delete(id);
			clearTimeout(pending.timer);
			if (msg.error && typeof msg.error === "object") {
				const errObj = msg.error as { message?: string; code?: number };
				pending.reject(new Error(`LSP error (${errObj.code ?? "?"}): ${errObj.message ?? "unknown"}`));
			} else {
				pending.resolve(msg.result);
			}
			return;
		}

		// Server-initiated request (requires response)
		if (msg.id !== undefined && typeof msg.method === "string") {
			let result: unknown = null;
			if (msg.method === "workspace/configuration") {
				const params = (msg.params ?? {}) as { items?: Array<{ section?: string }> };
				const items = Array.isArray(params.items) ? params.items : [];
				const settings = this.spec.settings ?? {};
				result = items.map(it => (it.section && it.section in settings ? settings[it.section] : settings));
			} else if (msg.method === "workspace/applyEdit") {
				result = { applied: false, failureReason: "Client applies edits explicitly" };
			}
			try {
				this.#writeRaw({ jsonrpc: "2.0", id: msg.id, result });
			} catch {}
			return;
		}

		// Server notification
		if (msg.method === "textDocument/publishDiagnostics") {
			const params = (msg.params ?? {}) as { uri?: string; diagnostics?: LspDiagnostic[] };
			if (typeof params.uri === "string" && Array.isArray(params.diagnostics)) {
				const normUri = fileToUri(uriToFile(params.uri));
				this.#diagnostics.set(normUri, params.diagnostics);
				const waiters = this.#diagWaiters.get(normUri);
				if (waiters) {
					this.#diagWaiters.delete(normUri);
					for (const resolve of waiters) resolve(params.diagnostics);
				}
			}
		}
	}

	request(method: string, params: unknown, timeoutMs = 15_000): Promise<unknown> {
		this.touch();
		const id = this.#nextId++;
		return new Promise((resolve, reject) => {
			const timer = setTimeout(() => {
				this.#pending.delete(id);
				reject(new Error(`LSP request "${method}" timed out after ${timeoutMs}ms (${this.spec.name})`));
			}, timeoutMs);
			this.#pending.set(id, { resolve, reject, timer });
			try {
				this.#writeRaw({ jsonrpc: "2.0", id, method, params });
			} catch (err) {
				clearTimeout(timer);
				this.#pending.delete(id);
				reject(err instanceof Error ? err : new Error(String(err)));
			}
		});
	}

	notify(method: string, params: unknown): void {
		this.touch();
		try {
			this.#writeRaw({ jsonrpc: "2.0", method, params });
		} catch {}
	}

	/** Ensure `filePath` is open and synchronized with its current on-disk contents. */
	syncDocument(filePath: string): string {
		const abs = path.resolve(filePath);
		const uri = fileToUri(abs);
		const stat = fs.statSync(abs);
		const existing = this.#openDocs.get(uri);
		if (!existing) {
			const text = fs.readFileSync(abs, "utf8");
			this.#openDocs.set(uri, { uri, version: 1, mtimeMs: stat.mtimeMs, size: stat.size });
			this.notify("textDocument/didOpen", {
				textDocument: {
					uri,
					languageId: guessLanguageId(abs),
					version: 1,
					text,
				},
			});
			return uri;
		}
		if (existing.mtimeMs !== stat.mtimeMs || existing.size !== stat.size) {
			const text = fs.readFileSync(abs, "utf8");
			existing.version += 1;
			existing.mtimeMs = stat.mtimeMs;
			existing.size = stat.size;
			this.notify("textDocument/didChange", {
				textDocument: { uri, version: existing.version },
				contentChanges: [{ text }],
			});
			this.notify("textDocument/didSave", {
				textDocument: { uri },
				text,
			});
		}
		return uri;
	}

	/** Re-sync any already-open files that were modified on disk (e.g. after rename). */
	resyncFiles(filePaths: string[]): void {
		for (const fp of filePaths) {
			const abs = path.resolve(fp);
			const uri = fileToUri(abs);
			if (this.#openDocs.has(uri) && fs.existsSync(abs)) {
				try {
					this.syncDocument(abs);
				} catch {}
			}
		}
	}

	async getDiagnostics(filePath: string, waitMs = 1500): Promise<LspDiagnostic[]> {
		await this.ensureInitialized();
		const abs = path.resolve(filePath);
		const uri = fileToUri(abs);

		// Register waiter BEFORE syncDocument so we don't miss fast publishDiagnostics
		const waitPromise = new Promise<LspDiagnostic[] | null>(resolve => {
			const timer = setTimeout(() => resolve(null), waitMs);
			const list = this.#diagWaiters.get(uri) ?? [];
			list.push(diags => {
				clearTimeout(timer);
				resolve(diags);
			});
			this.#diagWaiters.set(uri, list);
		});

		this.syncDocument(abs);

		// If server supports pull diagnostics (LSP 3.17 textDocument/diagnostic), try it first
		if (this.#capabilities.diagnosticProvider) {
			try {
				const pull = (await this.request(
					"textDocument/diagnostic",
					{ textDocument: { uri } },
					Math.max(waitMs, 5000),
				)) as { items?: LspDiagnostic[] } | null;
				if (pull && Array.isArray(pull.items)) {
					this.#diagnostics.set(uri, pull.items);
					return pull.items;
				}
			} catch {
				// Fall back to push diagnostics below
			}
		}

		const pushed = await waitPromise;
		if (pushed !== null) return pushed;
		return this.#diagnostics.get(uri) ?? [];
	}

	async shutdown(): Promise<void> {
		if (this.#dead || !this.#proc) return;
		this.#dead = true;
		try {
			await this.request("shutdown", null, 2000);
		} catch {}
		try {
			this.notify("exit", null);
		} catch {}
		try {
			this.#proc.kill();
		} catch {}
		this.#proc = null;
		this.#openDocs.clear();
		this.#diagnostics.clear();
		this.#diagWaiters.clear();
	}
}
