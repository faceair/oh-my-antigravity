import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export interface LspPosition {
	line: number; // 0-based
	character: number; // 0-based UTF-16 code units
}

export interface LspRange {
	start: LspPosition;
	end: LspPosition;
}

export interface LspTextEdit {
	range: LspRange;
	newText: string;
}

export interface LspTextDocumentEdit {
	textDocument: { uri: string; version?: number | null };
	edits: LspTextEdit[];
}

export interface LspResourceOp {
	kind: "create" | "rename" | "delete";
	uri?: string;
	oldUri?: string;
	newUri?: string;
	options?: { overwrite?: boolean; ignoreIfExists?: boolean; recursive?: boolean };
}

export interface LspWorkspaceEdit {
	changes?: Record<string, LspTextEdit[]>;
	documentChanges?: Array<LspTextDocumentEdit | LspResourceOp>;
}

export function fileToUri(filePath: string): string {
	return pathToFileURL(path.resolve(filePath)).href;
}

export function uriToFile(uri: string): string {
	if (uri.startsWith("file://")) {
		try {
			return fileURLToPath(uri);
		} catch {
			return uri.slice("file://".length);
		}
	}
	return uri;
}

/** Convert 0-based (line, utf16 character) to JS string index (which is already UTF-16). */
export function positionToOffset(text: string, pos: LspPosition): number {
	const lines = text.split("\n");
	const clampedLine = Math.max(0, Math.min(pos.line, lines.length - 1));
	let offset = 0;
	for (let i = 0; i < clampedLine; i++) {
		offset += lines[i]!.length + 1;
	}
	const lineText = lines[clampedLine] ?? "";
	const lineLen = lineText.endsWith("\r") ? lineText.length - 1 : lineText.length;
	return offset + Math.max(0, Math.min(pos.character, lineLen));
}

/**
 * Resolve a 0-based LSP (line, utf16 character) position in `filePath`.
 * - If `line1Based` is given and `symbol` is on that line, returns exact match.
 * - If `symbol` is off by a few lines, automatically searches nearest lines outward.
 * - If `line1Based` is omitted and `symbol` is given, locates the symbol in the file
 *   (preferring declarations over usages).
 */
export function resolvePositionInFile(
	filePath: string,
	line1Based?: number,
	symbol?: string,
	col1Based?: number,
): LspPosition {
	if (typeof line1Based === "number" && line1Based >= 1 && typeof col1Based === "number" && col1Based >= 1) {
		return { line: line1Based - 1, character: col1Based - 1 };
	}
	const text = fs.readFileSync(filePath, "utf8");
	const lines = text.split(/\r?\n/);

	if (!symbol) {
		if (typeof line1Based !== "number" || line1Based < 1) {
			throw new Error(`Expected either <file:line> or a symbol name for ${filePath}`);
		}
		const idx = Math.max(0, Math.min(line1Based - 1, lines.length - 1));
		const lineText = lines[idx] ?? "";
		const m = /\S/.exec(lineText);
		return { line: idx, character: m ? m.index : 0 };
	}

	const escaped = symbol.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
	const wordRe = new RegExp(`(?<![A-Za-z0-9_$])${escaped}(?![A-Za-z0-9_$])`);
	const declRe = new RegExp(
		`^\\s*(?:export\\s+|pub(?:\\([^)]*\\))?\\s+|async\\s+)?(?:func|type|const|var|def|class|fn|struct|enum|interface|trait|let|impl)\\b`,
	);

	const matchInLine = (idx: number): number => {
		const lineText = lines[idx] ?? "";
		const wm = wordRe.exec(lineText);
		if (wm) return wm.index;
		return lineText.indexOf(symbol);
	};

	if (typeof line1Based === "number" && line1Based >= 1) {
		const center = Math.max(0, Math.min(line1Based - 1, lines.length - 1));
		const exact = matchInLine(center);
		if (exact >= 0) return { line: center, character: exact };
		// Tolerance for off-by-a-few-lines guesses: search outward
		for (let d = 1; d < lines.length; d++) {
			if (center - d >= 0) {
				const col = matchInLine(center - d);
				if (col >= 0) return { line: center - d, character: col };
			}
			if (center + d < lines.length) {
				const col = matchInLine(center + d);
				if (col >= 0) return { line: center + d, character: col };
			}
		}
		throw new Error(`Symbol "${symbol}" not found in ${filePath} (searched near L${line1Based} and full file)`);
	}

	// No line number given: prefer declaration line, then first whole-word match, then substring
	let firstWord: LspPosition | null = null;
	let firstSub: LspPosition | null = null;
	for (let i = 0; i < lines.length; i++) {
		const lineText = lines[i]!;
		const wm = wordRe.exec(lineText);
		if (wm) {
			if (declRe.test(lineText)) return { line: i, character: wm.index };
			if (!firstWord) firstWord = { line: i, character: wm.index };
		} else if (!firstSub) {
			const sub = lineText.indexOf(symbol);
			if (sub >= 0) firstSub = { line: i, character: sub };
		}
	}
	if (firstWord) return firstWord;
	if (firstSub) return firstSub;
	throw new Error(`Symbol "${symbol}" not found in ${filePath}`);
}

export function resolveColumnInLine(
	filePath: string,
	line1Based: number,
	symbol?: string,
	col1Based?: number,
): number {
	return resolvePositionInFile(filePath, line1Based, symbol, col1Based).character;
}

export function applyTextEditsToString(text: string, edits: LspTextEdit[]): string {
	// Sort descending by start offset (then end offset) so earlier offsets stay valid.
	const sorted = [...edits].sort((a, b) => {
		if (b.range.start.line !== a.range.start.line) return b.range.start.line - a.range.start.line;
		if (b.range.start.character !== a.range.start.character) {
			return b.range.start.character - a.range.start.character;
		}
		if (b.range.end.line !== a.range.end.line) return b.range.end.line - a.range.end.line;
		return b.range.end.character - a.range.end.character;
	});
	let out = text;
	for (const edit of sorted) {
		const start = positionToOffset(out, edit.range.start);
		const end = positionToOffset(out, edit.range.end);
		out = out.slice(0, start) + edit.newText + out.slice(end);
	}
	return out;
}

export interface WorkspaceEditSummary {
	applied: boolean;
	filesChanged: string[];
	editCount: number;
	preview: string;
}

function collectEditsByFile(edit: LspWorkspaceEdit): {
	fileEdits: Map<string, LspTextEdit[]>;
	resourceOps: LspResourceOp[];
} {
	const fileEdits = new Map<string, LspTextEdit[]>();
	const resourceOps: LspResourceOp[] = [];

	const add = (uri: string, edits: LspTextEdit[]) => {
		const fp = uriToFile(uri);
		const list = fileEdits.get(fp) ?? [];
		list.push(...edits);
		fileEdits.set(fp, list);
	};

	if (edit.documentChanges) {
		for (const item of edit.documentChanges) {
			if ("textDocument" in item && Array.isArray(item.edits)) {
				add(item.textDocument.uri, item.edits);
			} else if ("kind" in item) {
				resourceOps.push(item);
			}
		}
	} else if (edit.changes) {
		for (const [uri, edits] of Object.entries(edit.changes)) {
			add(uri, edits);
		}
	}

	return { fileEdits, resourceOps };
}

export function previewOrApplyWorkspaceEdit(
	edit: LspWorkspaceEdit,
	cwd: string,
	apply: boolean,
): WorkspaceEditSummary {
	const { fileEdits, resourceOps } = collectEditsByFile(edit);
	const filesChanged: string[] = [];
	const previewLines: string[] = [];
	let editCount = 0;

	// Handle create/rename/delete ops when applying (or preview them)
	for (const op of resourceOps) {
		if (op.kind === "create" && op.uri) {
			const fp = uriToFile(op.uri);
			const rel = path.relative(cwd, fp) || fp;
			previewLines.push(`[create] ${rel}`);
			if (apply) {
				fs.mkdirSync(path.dirname(fp), { recursive: true });
				if (op.options?.overwrite || !fs.existsSync(fp)) {
					fs.writeFileSync(fp, "", "utf8");
				}
			}
			filesChanged.push(fp);
		} else if (op.kind === "rename" && op.oldUri && op.newUri) {
			const oldFp = uriToFile(op.oldUri);
			const newFp = uriToFile(op.newUri);
			previewLines.push(`[rename] ${path.relative(cwd, oldFp)} -> ${path.relative(cwd, newFp)}`);
			if (apply) {
				fs.mkdirSync(path.dirname(newFp), { recursive: true });
				fs.renameSync(oldFp, newFp);
			}
			filesChanged.push(newFp);
		} else if (op.kind === "delete" && op.uri) {
			const fp = uriToFile(op.uri);
			previewLines.push(`[delete] ${path.relative(cwd, fp)}`);
			if (apply && fs.existsSync(fp)) {
				fs.rmSync(fp, { recursive: Boolean(op.options?.recursive), force: true });
			}
			filesChanged.push(fp);
		}
	}

	for (const [fp, edits] of fileEdits.entries()) {
		if (edits.length === 0) continue;
		const orig = fs.existsSync(fp) ? fs.readFileSync(fp, "utf8") : "";
		const updated = applyTextEditsToString(orig, edits);
		if (updated === orig) continue;

		editCount += edits.length;
		filesChanged.push(fp);
		const rel = path.relative(cwd, fp) || fp;
		previewLines.push(`--- ${rel} (${edits.length} edit${edits.length === 1 ? "" : "s"})`);

		const origLines = orig.split(/\r?\n/);
		const newLines = updated.split(/\r?\n/);
		const shownLines = new Set<number>();
		for (const e of edits) {
			const ln = e.range.start.line;
			if (shownLines.has(ln)) continue;
			shownLines.add(ln);
			if (shownLines.size > 12) {
				previewLines.push(`  ... (+${edits.length - 12} more edits in ${rel})`);
				break;
			}
			const before = origLines[ln] ?? "";
			const after = newLines[ln] ?? "";
			previewLines.push(`  L${ln + 1}:`);
			previewLines.push(`    - ${before}`);
			previewLines.push(`    + ${after}`);
		}

		if (apply) {
			fs.mkdirSync(path.dirname(fp), { recursive: true });
			fs.writeFileSync(fp, updated, "utf8");
		}
	}

	return {
		applied: apply,
		filesChanged: Array.from(new Set(filesChanged)),
		editCount,
		preview: previewLines.join("\n"),
	};
}
