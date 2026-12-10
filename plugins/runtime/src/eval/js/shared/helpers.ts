import * as fs from "node:fs";
import * as path from "node:path";
import { ToolError } from "../../../contracts";
import type { JsStatusEvent } from "./types";

export interface HelperOptions {
	start?: number; // 1-based inclusive
	end?: number; // 1-based inclusive
	lineNumbers?: boolean;
}

export interface ReadManySpec {
	path: string;
	start?: number;
	end?: number;
	lineNumbers?: boolean;
}

export type EditSpec =
	| {
			path: string;
			target: string;
			replacement: string;
			all?: boolean;
	  }
	| {
			path: string;
			start: string;
			end?: string;
			replacement: string;
	  }
	| {
			path: string;
			after: string;
			replacement: string;
	  };

export type SingleEditInput =
	| { start: string; end?: string; replacement: string }
	| { after: string; replacement: string };

export interface RgQueryObj {
	pattern: string;
	path?: string | string[];
	glob?: string;
	flags?: string[];
}

export interface ShOptions {
	cwd?: string;
	env?: Record<string, string>;
	input?: string;
	timeout?: number; // seconds, default 60
	check?: boolean;
}

export interface SshOptions {
	input?: string;
	timeout?: number; // seconds, default 60
	check?: boolean;
}

export interface FetchPageOptions {
	selector?: string;
	browser?: boolean;
	timeout?: number; // seconds, default 20
}

export interface HelperContext {
	cwd(): string;
	env: Map<string, string>;
	localRoots(): Record<string, string>;
	writeText(filePath: string, text: string): Promise<void>;
	emitStatus(event: JsStatusEvent): void;
}

export interface HelperBundle {
	cwd(): string;
	read(rawPath: string, options?: HelperOptions): Promise<string>;
	readMany(specs: Array<string | ReadManySpec>, options?: { lineNumbers?: boolean }): Promise<string>;
	writeFile(rawPath: string, data: unknown): Promise<string>;
	edit(
		rawPath: string,
		targetOrSpec: string | SingleEditInput,
		replacement?: string,
		options?: { all?: boolean },
	): Promise<string>;
	editMany(edits: EditSpec[]): Promise<string>;
	glob(pattern: string, options?: { cwd?: string }): Promise<string[]>;
	rg(
		queries: string | Array<string | RgQueryObj>,
		options?: { path?: string | string[]; glob?: string },
	): Promise<string>;
	sh(cmd: string | string[], options?: ShOptions): Promise<string>;
	ssh(host: string | string[], cmd: string, options?: SshOptions): Promise<string>;
	fetchPageFallback(url: string, options?: FetchPageOptions): Promise<string>;
	env(key?: string, value?: string): string | Record<string, string> | undefined;
	hasRoot(rawPath: string): boolean;
}

const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder();
const INTERNAL_URL_RE = /^([a-z][a-z0-9+.-]*):\/\/(.*)$/i;
const SKIP_DIRS = new Set([".git", "node_modules", "target", "dist", "__pycache__", ".venv", "venv"]);
const MAX_RG_FALLBACK_BYTES = 2 * 1024 * 1024;
const BINARY_EXTS = new Set([
	".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff", ".psd",
	".mp3", ".mp4", ".wav", ".mov", ".avi", ".mkv", ".flac",
	".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
	".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
	".exe", ".dll", ".so", ".dylib", ".node", ".wasm", ".o", ".a", ".pyc", ".class",
	".ttf", ".otf", ".woff", ".woff2", ".sqlite", ".db",
]);

function findRgBin(): string | null {
	const envBin = Bun.env.RG_BIN?.trim();
	if (envBin) {
		const resolved = Bun.which(envBin);
		if (resolved) return resolved;
	}
	return Bun.which("rg");
}

function isBinaryBuffer(buf: Uint8Array): boolean {
	const limit = Math.min(buf.length, 4096);
	for (let i = 0; i < limit; i++) {
		if (buf[i] === 0) return true;
	}
	return false;
}

export function lineHash(line: string): string {
	return Number(BigInt(Bun.hash(line.trimEnd())) & 0xffn)
		.toString(16)
		.padStart(2, "0");
}

function parseAnchor(raw: string, fileLabel: string): { line: number; hash: string } {
	const m = /^\s*(\d+)#([0-9a-f]{2})(?:\b|\||$)/i.exec(raw);
	if (!m) {
		throw new ToolError(`edit: invalid hashline anchor "${raw}" for ${fileLabel} (expected "<line>#<2-hex>", e.g. "42#a3")`);
	}
	const line = Number.parseInt(m[1]!, 10);
	if (!Number.isInteger(line) || line < 1) {
		throw new ToolError(`edit: invalid line number in anchor "${raw}" for ${fileLabel}`);
	}
	return { line, hash: m[2]!.toLowerCase() };
}

function splitFileLines(text: string): { lines: string[]; eol: string; trailingNewline: boolean } {
	const eol = text.includes("\r\n") ? "\r\n" : "\n";
	const trailingNewline = text.endsWith("\n");
	const normalized = text.replace(/\r\n/g, "\n");
	const rawLines = normalized.split("\n");
	if (trailingNewline) rawLines.pop();
	return { lines: rawLines, eol, trailingNewline };
}

function parsePathRangeShorthand(raw: string): { path: string; start?: number; end?: number } {
	// Match trailing ":start-end" or ":start" while preserving Windows drive letters like "C:\..."
	const m = /^(.*):(\d+)(?:-(\d+))?$/.exec(raw);
	if (!m || !m[1]) return { path: raw };
	const start = Number.parseInt(m[2]!, 10);
	const end = m[3] !== undefined ? Number.parseInt(m[3], 10) : start;
	if (start < 1 || end < start) return { path: raw };
	return { path: m[1], start, end };
}

export function createHelpers(ctx: HelperContext): HelperBundle {
	const readOne = async (rawPath: string, options: HelperOptions = {}): Promise<string> => {
		let targetPath = rawPath;
		let optStart = options.start;
		let optEnd = options.end;
		if (optStart === undefined && optEnd === undefined) {
			const parsed = parsePathRangeShorthand(rawPath);
			if (parsed.start !== undefined) {
				targetPath = parsed.path;
				optStart = parsed.start;
				optEnd = parsed.end;
			}
		}
		const filePath = resolveHelperPath(ctx, targetPath, "read");
		const file = Bun.file(filePath);
		const stat = await file.stat();
		if (stat.isDirectory()) {
			throw new ToolError(`Cannot read directory: ${filePath}`);
		}
		let text = await file.text();
		const hasRange = optStart !== undefined || optEnd !== undefined;
		const withLineNumbers = options.lineNumbers ?? hasRange;
		const start1 = typeof optStart === "number" ? Math.max(1, optStart) : 1;
		const end1 = typeof optEnd === "number" ? Math.max(start1, optEnd) : undefined;
		if (start1 > 1 || end1 !== undefined || withLineNumbers) {
			const lines = text.split(/\r?\n/);
			const startIdx = start1 - 1;
			const endIdx = end1 !== undefined ? end1 : lines.length;
			const sliced = lines.slice(startIdx, endIdx);
			text = withLineNumbers
				? sliced.map((l, i) => `${start1 + i}#${lineHash(l)}| ${l}`).join("\n")
				: sliced.join("\n");
		}
		ctx.emitStatus({ op: "read", path: filePath, bytes: stat.size, chars: text.length });
		return text;
	};

	const runSh = async (cmd: string | string[], options: ShOptions = {}): Promise<string> => {
		const timeoutSec = typeof options.timeout === "number" ? options.timeout : 60;
		const workDir = options.cwd ? resolvePath(ctx, options.cwd) : ctx.cwd();
		const mergedEnv = getMergedEnv(ctx);
		if (options.env) {
			for (const [k, v] of Object.entries(options.env)) mergedEnv[k] = String(v);
		}

		const argv = Array.isArray(cmd)
			? cmd
			: process.platform === "win32"
				? ["cmd.exe", "/d", "/s", "/c", cmd]
				: ["sh", "-c", cmd];

		const t0 = performance.now();
		const proc = Bun.spawn(argv, {
			cwd: workDir,
			env: mergedEnv,
			stdin: options.input !== undefined ? new Blob([options.input]) : "ignore",
			stdout: "pipe",
			stderr: "pipe",
			windowsHide: true,
		});

		let timedOut = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		if (timeoutSec > 0) {
			timer = setTimeout(() => {
				timedOut = true;
				try {
					proc.kill();
				} catch {}
			}, timeoutSec * 1000);
		}

		const [exitCode, stdoutRaw, stderrRaw] = await Promise.all([
			proc.exited,
			proc.stdout ? new Response(proc.stdout).text() : Promise.resolve(""),
			proc.stderr ? new Response(proc.stderr).text() : Promise.resolve(""),
		]);
		if (timer) clearTimeout(timer);

		const stdout = stdoutRaw.trim();
		const stderr = stderrRaw.trim();
		if (timedOut) {
			const dt = ((performance.now() - t0) / 1000).toFixed(1);
			const combined = [stdout, stderr].filter(Boolean).join("\n");
			const msg = combined ? `[TIMEOUT ${dt}s]\n${combined}` : `[TIMEOUT ${dt}s]`;
			if (options.check) throw new ToolError(msg);
			return msg;
		}
		if (exitCode === 0) {
			if (stdout && stderr) return `${stdout}\n[stderr]\n${stderr}`;
			return stdout || stderr;
		}
		const combined = [stdout, stderr].filter(Boolean).join("\n");
		if (options.check) throw new ToolError(`[rc=${exitCode}] ${combined}`);
		return combined ? `[rc=${exitCode}]\n${combined}` : `[rc=${exitCode}]`;
	};

	const applyEditPlan = async (edits: EditSpec[]): Promise<string> => {
		if (!Array.isArray(edits) || edits.length === 0) return "No edits applied.";

		type HashOp =
			| { idx: number; kind: "replace"; start: number; end: number; startHash: string; endHash: string; replacement: string }
			| { idx: number; kind: "after"; line: number; afterHash: string; replacement: string };
		type TextOp = { idx: number; target: string; replacement: string; all?: boolean };

		const byFile = new Map<string, { label: string; hashOps: HashOp[]; textOps: TextOp[]; fileFailures: string[] }>();
		const topFailures: string[] = [];

		for (let idx = 0; idx < edits.length; idx++) {
			const item = edits[idx]!;
			let fp: string;
			try {
				fp = resolveHelperPath(ctx, item.path, "write");
			} catch (err) {
				topFailures.push(`  [#${idx}] ${item.path} — ${err instanceof Error ? err.message : String(err)}`);
				continue;
			}
			if (!fs.existsSync(fp)) {
				topFailures.push(`  [#${idx}] ${item.path} — file not found`);
				continue;
			}
			let bucket = byFile.get(fp);
			if (!bucket) {
				bucket = { label: item.path, hashOps: [], textOps: [], fileFailures: [] };
				byFile.set(fp, bucket);
			}
			if ("start" in item) {
				try {
					const s = parseAnchor(item.start, item.path);
					const e = item.end ? parseAnchor(item.end, item.path) : s;
					if (e.line < s.line) {
						bucket.fileFailures.push(`  [#${idx}] ${item.path} — end line ${e.line} < start line ${s.line}`);
						continue;
					}
					bucket.hashOps.push({
						idx,
						kind: "replace",
						start: s.line,
						end: e.line,
						startHash: s.hash,
						endHash: e.hash,
						replacement: item.replacement,
					});
				} catch (err) {
					bucket.fileFailures.push(`  [#${idx}] ${item.path} — ${err instanceof Error ? err.message : String(err)}`);
				}
			} else if ("after" in item) {
				try {
					const a = parseAnchor(item.after, item.path);
					bucket.hashOps.push({ idx, kind: "after", line: a.line, afterHash: a.hash, replacement: item.replacement });
				} catch (err) {
					bucket.fileFailures.push(`  [#${idx}] ${item.path} — ${err instanceof Error ? err.message : String(err)}`);
				}
			} else {
				if (!item.target) {
					bucket.fileFailures.push(`  [#${idx}] ${item.path} — empty target`);
					continue;
				}
				bucket.textOps.push({ idx, target: item.target, replacement: item.replacement, all: item.all });
			}
		}

		// Per-file atomicity: validate all edits for a file before writing that file;
		// files that pass all checks are written immediately, while failing files stay untouched.
		const writtenSummary: string[] = [];
		const unchangedBlocks: string[] = [];

		for (const [fp, bucket] of byFile.entries()) {
			let text = await Bun.file(fp).text();
			let opsCount = 0;
			const totalOpsInFile = bucket.hashOps.length + bucket.textOps.length;

			if (bucket.hashOps.length > 0) {
				const { lines, eol, trailingNewline } = splitFileLines(text);
				const formatContext = (centerLine: number): string => {
					const lo = Math.max(1, centerLine - 2);
					const hi = Math.min(lines.length, centerLine + 2);
					const ctxLines: string[] = [];
					for (let ln = lo; ln <= hi; ln++) {
						const l = lines[ln - 1]!;
						const mark = ln === centerLine ? ">" : " ";
						ctxLines.push(`    ${mark} ${ln}#${lineHash(l)}| ${l.slice(0, 120)}`);
					}
					return ctxLines.join("\n");
				};

				const findNearbyHash = (centerLine: number, targetHash: string): string | null => {
					const matches: string[] = [];
					for (let d = 1; d <= 15 && matches.length < 2; d++) {
						for (const ln of [centerLine - d, centerLine + d]) {
							if (ln < 1 || ln > lines.length) continue;
							const l = lines[ln - 1]!;
							if (lineHash(l) === targetHash) {
								matches.push(`${ln}#${targetHash}| ${l.slice(0, 120)}`);
								if (matches.length >= 2) break;
							}
						}
					}
					return matches.length > 0 ? matches.join("\n    ") : null;
				};

				const verifyLine = (idx: number, lineNo: number, expectedHash: string, role: string): boolean => {
					if (lineNo < 1 || lineNo > lines.length) {
						const edgeCenter = lineNo > lines.length ? lines.length : 1;
						const edgeCtx = lines.length > 0 ? `\n    nearest file lines:\n${formatContext(edgeCenter)}` : "";
						bucket.fileFailures.push(
							`  edit #${idx} ${role}: line ${lineNo} out of range (file has ${lines.length} lines)${edgeCtx}`,
						);
						return false;
					}
					const actualLine = lines[lineNo - 1]!;
					const actualHash = lineHash(actualLine);
					if (actualHash !== expectedHash) {
						const nearby = findNearbyHash(lineNo, expectedHash);
						const parts = [
							`  edit #${idx} ${role}: you passed ${lineNo}#${expectedHash}, file currently has ${lineNo}#${actualHash}`,
						];
						if (nearby) {
							parts.push(`    nearby match for #${expectedHash}: ${nearby}`);
						}
						parts.push(`    current file lines:\n${formatContext(lineNo)}`);
						bucket.fileFailures.push(parts.join("\n"));
						return false;
					}
					return true;
				};

				const validHashOps: HashOp[] = [];
				for (const op of bucket.hashOps) {
					if (op.kind === "replace") {
						const okS = verifyLine(op.idx, op.start, op.startHash, "start");
						const okE = op.end !== op.start ? verifyLine(op.idx, op.end, op.endHash, "end") : true;
						if (okS && okE) validHashOps.push(op);
					} else if (verifyLine(op.idx, op.line, op.afterHash, "after")) {
						validHashOps.push(op);
					}
				}

				const replaceRanges = validHashOps
					.filter((o): o is Extract<HashOp, { kind: "replace" }> => o.kind === "replace")
					.sort((a, b) => a.start - b.start);
				for (let i = 1; i < replaceRanges.length; i++) {
					if (replaceRanges[i]!.start <= replaceRanges[i - 1]!.end) {
						bucket.fileFailures.push(
							`  edit #${replaceRanges[i]!.idx}: overlapping ranges L${replaceRanges[i - 1]!.start}-${replaceRanges[i - 1]!.end} and L${replaceRanges[i]!.start}-${replaceRanges[i]!.end}`,
						);
					}
				}

				if (bucket.fileFailures.length === 0) {
					const sorted = [...validHashOps].sort((a, b) => {
						const lineA = a.kind === "replace" ? a.start : a.line;
						const lineB = b.kind === "replace" ? b.start : b.line;
						if (lineB !== lineA) return lineB - lineA;
						return a.kind === "after" ? -1 : 1;
					});
					for (const op of sorted) {
						const repLines = op.replacement === "" ? [] : op.replacement.replace(/\r\n/g, "\n").split("\n");
						if (op.kind === "replace") {
							lines.splice(op.start - 1, op.end - op.start + 1, ...repLines);
						} else {
							lines.splice(op.line, 0, ...repLines);
						}
						opsCount++;
					}
					text = lines.join(eol) + (trailingNewline && lines.length > 0 ? eol : "");
				}
			}

			for (const op of bucket.textOps) {
				const parts = text.split(op.target);
				const count = parts.length - 1;
				if (count === 0) {
					const preview = op.target.split(/\r?\n/)[0]?.trim().slice(0, 80) ?? "";
					bucket.fileFailures.push(`  edit #${op.idx} target: not found ("${preview}")`);
					continue;
				}
				if (count > 1 && !op.all) {
					const matchLines: number[] = [];
					let pos = 0;
					let curLine = 1;
					for (let m = 0; m < count && matchLines.length < 8; m++) {
						const idxFound = text.indexOf(op.target, pos);
						if (idxFound === -1) break;
						for (let k = pos; k < idxFound; k++) {
							if (text.charCodeAt(k) === 10) curLine++;
						}
						matchLines.push(curLine);
						pos = idxFound + op.target.length;
					}
					const lineHint =
						matchLines.length > 0
							? ` (lines ${matchLines.join(", ")}${count > matchLines.length ? ", ..." : ""})`
							: "";
					bucket.fileFailures.push(
						`  edit #${op.idx} target: matched ${count} times${lineHint}; add context or pass { all: true }`,
					);
					continue;
				}
				text = parts.join(op.replacement);
				opsCount += count;
			}

			if (bucket.fileFailures.length > 0) {
				unchangedBlocks.push(
					`- ${bucket.label} (0/${totalOpsInFile} edit${totalOpsInFile === 1 ? "" : "s"} applied — file untouched):\n${bucket.fileFailures.join("\n")}`,
				);
				continue;
			}

			await ctx.writeText(fp, text);
			const rel = path.relative(ctx.cwd(), fp) || fp;
			writtenSummary.push(`${rel} (${opsCount} edit${opsCount === 1 ? "" : "s"})`);
		}

		if (topFailures.length > 0 || unchangedBlocks.length > 0) {
			const lines: string[] = [];
			if (writtenSummary.length > 0) {
				lines.push(`Applied (${writtenSummary.length} file${writtenSummary.length === 1 ? "" : "s"}): ${writtenSummary.join(", ")}`);
			} else {
				lines.push("Applied: none");
			}
			if (topFailures.length > 0) {
				lines.push(`Invalid specs (${topFailures.length}):`);
				lines.push(...topFailures);
			}
			if (unchangedBlocks.length > 0) {
				lines.push(`Unchanged (${unchangedBlocks.length} file${unchangedBlocks.length === 1 ? "" : "s"}):`);
				lines.push(...unchangedBlocks);
			}
			throw new ToolError(lines.join("\n"));
		}

		return `Edited ${writtenSummary.length} file(s): ${writtenSummary.join(", ")}`;
	};

	return {
		cwd: () => ctx.cwd(),
		read: readOne,
		readMany: async (specs, options = {}) => {
			if (!Array.isArray(specs) || specs.length === 0) return "";
			const defaultLineNumbers = options.lineNumbers !== false;
			const parts = await Promise.all(
				specs.map(async spec => {
					let s: ReadManySpec;
					if (typeof spec === "string") {
						const parsed = parsePathRangeShorthand(spec);
						s = { path: parsed.path, start: parsed.start, end: parsed.end };
					} else {
						s = spec;
					}
					const rangeTag =
						s.start !== undefined || s.end !== undefined
							? ` (L${s.start ?? 1}${s.end !== undefined ? `-${s.end}` : "+"})`
							: "";
					try {
						const text = await readOne(s.path, {
							start: s.start,
							end: s.end,
							lineNumbers: s.lineNumbers ?? defaultLineNumbers,
						});
						return `### ${s.path}${rangeTag}\n${text}`;
					} catch (err) {
						const msg = err instanceof Error ? err.message : String(err);
						return `### ${s.path}${rangeTag}\n[error: ${msg}]`;
					}
				}),
			);
			return parts.join("\n\n");
		},
		writeFile: async (rawPath, data) => {
			if (!isWriteData(data)) {
				throw new ToolError("write() expects string, Blob, ArrayBuffer, or TypedArray data");
			}
			const filePath = resolveHelperPath(ctx, rawPath, "write");
			await fs.promises.mkdir(path.dirname(filePath), { recursive: true });
			if (typeof data === "string") {
				await ctx.writeText(filePath, data);
			} else if (data instanceof Blob || data instanceof ArrayBuffer) {
				await Bun.write(filePath, data);
			} else {
				await Bun.write(filePath, new Uint8Array(data.buffer, data.byteOffset, data.byteLength));
			}
			ctx.emitStatus({ op: "write", path: filePath, bytes: getDataSize(data) });
			return filePath;
		},
		edit: async (rawPath, targetOrSpec, replacement, options = {}) => {
			if (typeof targetOrSpec === "object" && targetOrSpec !== null) {
				return applyEditPlan([{ path: rawPath, ...targetOrSpec }]);
			}
			return applyEditPlan([
				{ path: rawPath, target: targetOrSpec, replacement: replacement ?? "", all: options.all },
			]);
		},
		editMany: async edits => applyEditPlan(edits),
		glob: async (pattern, options = {}) => {
			const baseDir = options.cwd ? resolvePath(ctx, options.cwd) : ctx.cwd();
			const g = new Bun.Glob(pattern);
			const results: string[] = [];
			for await (const entry of g.scan({ cwd: baseDir, dot: false, onlyFiles: true })) {
				const parts = entry.split(/[\\/]/);
				if (parts.some(p => SKIP_DIRS.has(p))) continue;
				results.push(entry);
			}
			return results.sort();
		},
		rg: async (queries, options = {}) => {
			const items = Array.isArray(queries) ? queries : [queries];
			if (items.length === 0) return "";
			const rgBin = findRgBin();

			const runOne = async (item: string | RgQueryObj): Promise<string> => {
				const pat = typeof item === "string" ? item : item.pattern;
				const rawPath = typeof item === "string" ? (options.path ?? ".") : (item.path ?? options.path ?? ".");
				const searchPaths = Array.isArray(rawPath) ? (rawPath.length > 0 ? rawPath : ["."]) : [rawPath];
				const pathLabel = searchPaths.join(", ");
				const globFilter = typeof item === "string" ? options.glob : (item.glob ?? options.glob);
				const extraFlags = typeof item === "string" ? [] : (item.flags ?? []);

				let out = "";
				if (rgBin) {
					const argv = [rgBin, "--no-heading", "--with-filename", "--line-number", "--color=never"];
					if (globFilter) argv.push("-g", globFilter);
					argv.push(...extraFlags, pat, ...searchPaths);
					const proc = Bun.spawn(argv, { cwd: ctx.cwd(), stdout: "pipe", stderr: "pipe", windowsHide: true });
					const [rc, stdout, stderr] = await Promise.all([
						proc.exited,
						new Response(proc.stdout).text(),
						new Response(proc.stderr).text(),
					]);
					out = stdout.trim();
					if (out) {
						out = out
							.split(/\r?\n/)
							.map(line => {
								const m = /^((?:[A-Za-z]:)?[^:\r\n]+):(\d+):(.*)$/.exec(line);
								if (!m) return line;
								return `${m[1]}:${m[2]}#${lineHash(m[3]!)}:${m[3]}`;
							})
							.join("\n");
					}
					if (rc !== 0 && rc !== 1 && !out) {
						out = `[rg error ${rc}] ${stderr.trim()}`;
					}
				} else {
					const rx = new RegExp(pat);
					const g = new Bun.Glob(globFilter ?? "**/*");
					const hits: string[] = [];
					for (const sp of searchPaths) {
						const root = resolvePath(ctx, sp);
						const isFile = fs.statSync(root).isFile();
						const scanRoot = isFile ? path.dirname(root) : root;
						const singleFile = isFile ? path.basename(root) : null;
						const iter = singleFile ? [singleFile] : g.scan({ cwd: scanRoot, onlyFiles: true });
						for await (const rel of iter) {
							if (rel.split(/[\\/]/).some(p => SKIP_DIRS.has(p))) continue;
							try {
								const fullPath = path.join(scanRoot, rel);
								if (BINARY_EXTS.has(path.extname(fullPath).toLowerCase())) continue;
								const stat = await fs.promises.stat(fullPath);
								if (stat.size > MAX_RG_FALLBACK_BYTES) continue;
								const buf = new Uint8Array(await Bun.file(fullPath).arrayBuffer());
								if (isBinaryBuffer(buf)) continue;
								const displayPath = path.relative(ctx.cwd(), fullPath) || rel;
								const text = utf8Decoder.decode(buf);
								const lines = text.split(/\r?\n/);
								for (let i = 0; i < lines.length; i++) {
									if (rx.test(lines[i]!)) {
										hits.push(`${displayPath}:${i + 1}#${lineHash(lines[i]!)}:${lines[i]}`);
									}
								}
							} catch {}
						}
					}
					out = hits.join("\n");
				}
				const body = out || "(no matches)";
				return items.length > 1 ? `### rg \`${pat}\` (${pathLabel})\n${body}` : body;
			};

			if (items.length === 1) return runOne(items[0]!);
			const parts = await Promise.all(items.map(runOne));
			return parts.join("\n\n");
		},
		sh: runSh,
		ssh: async (host, cmd, options = {}) => {
			const hosts = Array.isArray(host) ? host : [host];
			if (hosts.length === 0) return "";
			const runOne = async (h: string): Promise<string> => {
				const argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", h, cmd];
				const out = await runSh(argv, {
					input: options.input,
					timeout: options.timeout ?? 60,
					check: options.check,
				});
				return hosts.length > 1 ? `### ${h}\n${out}` : out;
			};
			if (hosts.length === 1) return runOne(hosts[0]!);
			const parts = await Promise.all(hosts.map(runOne));
			return parts.join("\n\n");
		},
		fetchPageFallback: async (url, options = {}) => {
			const timeoutSec = typeof options.timeout === "number" ? options.timeout : 20;
			const resp = await fetch(url, {
				headers: {
					"User-Agent": "Mozilla/5.0 (compatible; oh-my-antigravity/1.0)",
					Accept: "text/html,application/xhtml+xml,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.8",
				},
				signal: AbortSignal.timeout(timeoutSec * 1000),
			});
			const ct = (resp.headers.get("content-type") ?? "").toLowerCase();
			const raw = await resp.text();
			if (!resp.ok) {
				return `[HTTP ${resp.status}] ${resp.url || url}\n${raw}`;
			}
			if (!ct.includes("html")) {
				return raw.trim();
			}
			const titleMatch = /<title[^>]*>([\s\S]*?)<\/title>/i.exec(raw);
			const title = titleMatch ? decodeHtmlEntities(titleMatch[1]!.replace(/\s+/g, " ").trim()) : "";
			const bodyMatch =
				/<article\b[^>]*>([\s\S]*?)<\/article>/i.exec(raw) ??
				/<main\b[^>]*>([\s\S]*?)<\/main>/i.exec(raw) ??
				/<body\b[^>]*>([\s\S]*?)<\/body>/i.exec(raw);
			const cleaned = htmlToCompactMarkdown(bodyMatch ? bodyMatch[1]! : raw);
			const header = title ? `# ${title}\n${resp.url || url}\n\n` : `${resp.url || url}\n\n`;
			return header + cleaned;
		},
		env: (key, value) => {
			if (!key) {
				const merged = Object.fromEntries(Object.entries(getMergedEnv(ctx)).sort(([a], [b]) => a.localeCompare(b)));
				ctx.emitStatus({ op: "env", count: Object.keys(merged).length, keys: Object.keys(merged).slice(0, 20) });
				return merged;
			}
			if (value !== undefined) {
				ctx.env.set(key, value);
				ctx.emitStatus({ op: "env", key, value, action: "set" });
				return value;
			}
			const result = ctx.env.get(key) ?? Bun.env[key];
			ctx.emitStatus({ op: "env", key, value: result, action: "get" });
			return result;
		},
		hasRoot: rawPath => {
			const match = INTERNAL_URL_RE.exec(rawPath);
			return match !== null && Object.hasOwn(ctx.localRoots(), match[1].toLowerCase());
		},
	};
}

function getMergedEnv(ctx: HelperContext): Record<string, string> {
	const merged: Record<string, string> = {};
	for (const [key, value] of Object.entries(Bun.env)) {
		if (typeof value === "string") merged[key] = value;
	}
	for (const [key, value] of ctx.env) merged[key] = value;
	return merged;
}

function resolvePath(ctx: HelperContext, value: string): string {
	if (path.isAbsolute(value)) return path.normalize(value);
	return path.resolve(ctx.cwd(), value);
}

function resolveHelperPath(ctx: HelperContext, rawPath: string, op: "read" | "write"): string {
	const match = INTERNAL_URL_RE.exec(rawPath);
	if (!match) return resolvePath(ctx, rawPath);
	const scheme = match[1].toLowerCase();
	const root = ctx.localRoots()[scheme];
	if (!root) {
		throw new ToolError(`Protocol paths are not supported by ${op}(): ${rawPath}`);
	}
	return resolveUnderRoot(scheme, root, match[2], rawPath);
}

function resolveUnderRoot(scheme: string, root: string, rawRelative: string, rawPath: string): string {
	let relative: string;
	try {
		relative = decodeURIComponent(rawRelative.replaceAll("\\", "/"));
	} catch {
		throw new ToolError(`Invalid URL encoding in ${scheme}:// path: ${rawPath}`);
	}
	const rootPath = path.resolve(root);
	if (relative === "") return rootPath;
	if (path.isAbsolute(relative)) {
		throw new ToolError(`Absolute paths are not allowed in ${scheme}:// URLs: ${rawPath}`);
	}
	const normalized = path.normalize(relative);
	if (normalized.startsWith("..") || normalized.includes("/../") || normalized.includes("/..")) {
		throw new ToolError(`Path traversal (..) is not allowed in ${scheme}:// URLs: ${rawPath}`);
	}
	const resolved = path.resolve(rootPath, normalized);
	if (resolved !== rootPath && !resolved.startsWith(`${rootPath}${path.sep}`)) {
		throw new ToolError(`${scheme}:// path escapes its root: ${rawPath}`);
	}
	return resolved;
}

function getDataSize(data: string | Blob | ArrayBuffer | ArrayBufferView): number {
	if (typeof data === "string") return utf8Encoder.encode(data).byteLength;
	if (data instanceof Blob) return data.size;
	if (data instanceof ArrayBuffer) return data.byteLength;
	return data.byteLength;
}

function isWriteData(value: unknown): value is string | Blob | ArrayBuffer | ArrayBufferView {
	return (
		typeof value === "string" || value instanceof Blob || value instanceof ArrayBuffer || ArrayBuffer.isView(value)
	);
}

function decodeHtmlEntities(text: string): string {
	return text
		.replace(/&nbsp;/gi, " ")
		.replace(/&amp;/gi, "&")
		.replace(/&lt;/gi, "<")
		.replace(/&gt;/gi, ">")
		.replace(/&quot;/gi, '"')
		.replace(/&#39;/gi, "'")
		.replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
		.replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCharCode(Number.parseInt(h, 16)));
}

function htmlToCompactMarkdown(html: string): string {
	const stripped = html
		.replace(/<!--[\s\S]*?-->/g, "")
		.replace(/<(script|style|noscript|svg|nav|footer|aside|iframe)\b[^>]*>[\s\S]*?<\/\1>/gi, "")
		.replace(/<pre\b[^>]*>([\s\S]*?)<\/pre>/gi, (_, inner) => {
			const code = decodeHtmlEntities(String(inner).replace(/<[^>]+>/g, "")).trimEnd();
			return `\n\`\`\`\n${code}\n\`\`\`\n\n`;
		})
		.replace(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi, (_, lvl, inner) => {
			const t = decodeHtmlEntities(String(inner).replace(/<[^>]+>/g, "")).replace(/\s+/g, " ").trim();
			return t ? `\n${"#".repeat(Number(lvl))} ${t}\n\n` : "";
		})
		.replace(/<li\b[^>]*>([\s\S]*?)<\/li>/gi, (_, inner) => {
			const t = decodeHtmlEntities(String(inner).replace(/<[^>]+>/g, "")).replace(/\s+/g, " ").trim();
			return t ? `- ${t}\n` : "";
		})
		.replace(/<br\s*\/?>/gi, "\n")
		.replace(/<\/(p|div|section|tr|blockquote|ul|ol|table)>/gi, "\n")
		.replace(/<[^>]+>/g, "");
	return decodeHtmlEntities(stripped)
		.replace(/[ \t]+\n/g, "\n")
		.replace(/\n{3,}/g, "\n\n")
		.trim();
}
