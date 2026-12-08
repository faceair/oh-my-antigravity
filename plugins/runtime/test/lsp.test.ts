import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { RuntimeDaemon } from "../src/daemon";
import { applyTextEditsToString, fileToUri, resolveColumnInLine } from "../src/lsp/edits";

describe("LSP edits & RuntimeDaemon + agy-lsp CLI", () => {
	test("applyTextEditsToString applies multiple edits safely in reverse order", () => {
		const src = "const foo = 1;\nconst bar = foo + foo;\n";
		const updated = applyTextEditsToString(src, [
			{ range: { start: { line: 0, character: 6 }, end: { line: 0, character: 9 } }, newText: "baz" },
			{ range: { start: { line: 1, character: 12 }, end: { line: 1, character: 15 } }, newText: "baz" },
			{ range: { start: { line: 1, character: 18 }, end: { line: 1, character: 21 } }, newText: "baz" },
		]);
		expect(updated).toBe("const baz = 1;\nconst bar = baz + baz;\n");
	});

	test("resolveColumnInLine prefers whole-word identifier match", () => {
		const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agy-lsp-col-"));
		try {
			const fp = path.join(tmp, "sample.ts");
			fs.writeFileSync(fp, "const foobar = foo + 1;\n", "utf8");
			expect(resolveColumnInLine(fp, 1, "foo")).toBe(15);
		} finally {
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});

	test("serves symbols, def, refs, hover, diag, rename (preview & apply), and actions via mock LSP", async () => {
		const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agy-lsp-e2e-"));
		const stateDir = path.join(tmp, "state");
		const wsDir = path.join(tmp, "ws");
		fs.mkdirSync(stateDir, { recursive: true });
		fs.mkdirSync(wsDir, { recursive: true });

		const samplePath = path.join(wsDir, "app.mocklang");
		fs.writeFileSync(samplePath, "fn oldName() {\n}\noldName();\n", "utf8");

		// Minimal stdio JSON-RPC mock LSP server written in Python
		const mockServerPath = path.join(tmp, "mock_lsp.py");
		fs.writeFileSync(
			mockServerPath,
			`import json, sys

def send(obj):
    body = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\\r\\n\\r\\n".encode("ascii") + body)
    sys.stdout.buffer.flush()

def read_msg():
    headers = b""
    while b"\\r\\n\\r\\n" not in headers:
        ch = sys.stdin.buffer.read(1)
        if not ch:
            return None
        headers += ch
    length = 0
    for line in headers.decode("ascii", errors="ignore").split("\\r\\n"):
        if line.lower().startswith("content-length:"):
            length = int(line.split(":", 1)[1].strip())
    body = sys.stdin.buffer.read(length)
    return json.loads(body.decode("utf-8"))

while True:
    msg = read_msg()
    if msg is None:
        break
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {"textDocumentSync": 1}}})
    elif method == "textDocument/didOpen":
        uri = params["textDocument"]["uri"]
        send({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {
                "uri": uri,
                "diagnostics": [{
                    "range": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 7}},
                    "severity": 2,
                    "source": "mock",
                    "message": "prefer newName"
                }]
            }
        })
    elif method == "textDocument/documentSymbol":
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "name": "oldName",
            "kind": 12,
            "range": {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 1}},
            "selectionRange": {"start": {"line": 0, "character": 3}, "end": {"line": 0, "character": 10}}
        }]})
    elif method == "textDocument/definition":
        uri = params["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "uri": uri,
            "range": {"start": {"line": 0, "character": 3}, "end": {"line": 0, "character": 10}}
        }]})
    elif method == "textDocument/references":
        uri = params["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 0, "character": 3}, "end": {"line": 0, "character": 10}}},
            {"uri": uri, "range": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 7}}}
        ]})
    elif method == "textDocument/prepareCallHierarchy":
        uri = params["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "name": "oldName",
            "kind": 12,
            "uri": uri,
            "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 15}},
            "selectionRange": {"start": {"line": 0, "character": 3}, "end": {"line": 0, "character": 10}}
        }]})
    elif method == "callHierarchy/incomingCalls":
        uri = params["item"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "from": {
                "name": "callerFn",
                "kind": 12,
                "uri": uri,
                "range": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 10}},
                "selectionRange": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 7}}
            },
            "fromRanges": []
        }]})
    elif method == "callHierarchy/outgoingCalls":
        uri = params["item"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "to": {
                "name": "calleeFn",
                "kind": 12,
                "uri": uri,
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 10}},
                "selectionRange": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 7}}
            },
            "fromRanges": []
        }]})
    elif method == "textDocument/hover":
        send({"jsonrpc": "2.0", "id": mid, "result": {"contents": {"kind": "markdown", "value": "fn oldName() -> void"}}})
    elif method == "textDocument/rename":
        uri = params["textDocument"]["uri"]
        new_name = params["newName"]
        send({"jsonrpc": "2.0", "id": mid, "result": {"changes": {uri: [
            {"range": {"start": {"line": 0, "character": 3}, "end": {"line": 0, "character": 10}}, "newText": new_name},
            {"range": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 7}}, "newText": new_name}
        ]}}})
    elif method == "textDocument/codeAction":
        uri = params["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": mid, "result": [{
            "title": "Add doc comment",
            "kind": "quickfix",
            "edit": {"changes": {uri: [
                {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}}, "newText": "// doc\\n"}
            ]}}
        }]})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": mid, "result": None})
    elif method == "exit":
        break
`,
			"utf8",
		);

		// Register mocklang server in stateDir/lsp.json
		fs.writeFileSync(
			path.join(stateDir, "lsp.json"),
			JSON.stringify({
				mocklang: {
					command: "python3",
					args: [mockServerPath],
					fileTypes: [".mocklang"],
					rootMarkers: [".git"],
				},
			}),
			"utf8",
		);

		const daemon = new RuntimeDaemon({ stateDir, idleExitMs: 0, reapIntervalMs: 0 });
		daemon.start();
		try {
			const cli = path.resolve(import.meta.dir, "../scripts/eval_cli.py");
			const env = { ...process.env, OMP_RUNTIME_STATE_DIR: stateDir, ANTIGRAVITY_CONVERSATION_ID: "lsp-e2e-1" };

			const runEval = async (code: string) => {
				const proc = Bun.spawn(["python3", cli, "-c", code], {
					env,
					cwd: wsDir,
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

			const sym = await runEval('return await lsp.symbols(["app.mocklang", "missing.mocklang"]);');
			expect(sym.exitCode).toBe(0);
			expect(sym.stdout).toMatch(/fn oldName \(1#[0-9a-f]{2}-2#[0-9a-f]{2}\)/);
			expect(sym.stdout).toContain("[error:");

			// definition returns only line 0, but LspManager enriches it with full DocumentSymbol range (1#xx-2#yy)
			const defRes = await runEval('return await lsp.def("app.mocklang:3", "oldName");');
			expect(defRes.exitCode).toBe(0);
			expect(defRes.stdout).toMatch(/app\.mocklang:1#[0-9a-f]{2}-2#[0-9a-f]{2}:4/);

			const refsRes = await runEval('return await lsp.refs("app.mocklang", "oldName");');
			expect(refsRes.exitCode).toBe(0);
			expect(refsRes.stdout).toContain("2 reference(s)");
			expect(refsRes.stdout).toMatch(/app\.mocklang:3#[0-9a-f]{2}:1/);

			const callsRes = await runEval('return await lsp.calls("app.mocklang", "oldName");');
			expect(callsRes.exitCode).toBe(0);
			expect(callsRes.stdout).toMatch(/<- fn callerFn \(app\.mocklang:3#[0-9a-f]{2}\)/);
			expect(callsRes.stdout).toMatch(/-> fn calleeFn \(app\.mocklang:1#[0-9a-f]{2}\)/);

			// Verify end anchor from lsp.symbols plugs directly into editMany without reading the file
			const symEndAnchor = /fn oldName \(1#[0-9a-f]{2}-(2#[0-9a-f]{2})\)/.exec(sym.stdout)?.[1];
			expect(symEndAnchor).toBeDefined();
			const insertRes = await runEval(
				`return await editMany([{ path: "app.mocklang", after: "${symEndAnchor}", replacement: "// inserted via lsp anchor" }]);`,
			);
			expect(insertRes.exitCode).toBe(0);
			expect(fs.readFileSync(samplePath, "utf8")).toBe("fn oldName() {\n}\n// inserted via lsp anchor\noldName();\n");
			// Restore for subsequent rename/action assertions
			fs.writeFileSync(samplePath, "fn oldName() {\n}\noldName();\n", "utf8");

			const hoverRes = await runEval('return await lsp.hover("app.mocklang:99", "oldName");');
			expect(hoverRes.exitCode).toBe(0);
			expect(hoverRes.stdout).toContain("fn oldName() -> void");

			const diagRes = await runEval('return await lsp.diag("app.mocklang");');
			expect(diagRes.exitCode).toBe(0);
			expect(diagRes.stdout).toMatch(/app\.mocklang:3#[0-9a-f]{2}:1 warning: \[mock\] prefer newName/);

			// Rename preview must NOT modify disk
			const previewRes = await runEval('return await lsp.rename("app.mocklang", "oldName", "newName");');
			expect(previewRes.exitCode).toBe(0);
			expect(previewRes.stdout).toContain("Preview rename (2 edit(s)");
			expect(fs.readFileSync(samplePath, "utf8")).toContain("oldName");

			// Rename apply writes to disk
			const applyRes = await runEval('return await lsp.rename("app.mocklang", "oldName", "newName", { apply: true });');
			expect(applyRes.exitCode).toBe(0);
			expect(applyRes.stdout).toContain("Applied rename (2 edit(s)");
			expect(fs.readFileSync(samplePath, "utf8")).toBe("fn newName() {\n}\nnewName();\n");

			// Code action list & apply
			const actList = await runEval('return await lsp.actions("app.mocklang", "newName");');
			expect(actList.exitCode).toBe(0);
			expect(actList.stdout).toContain("[0] Add doc comment [quickfix]");

			const actApply = await runEval('return await lsp.actions("app.mocklang", "newName", { apply: 0 });');
			expect(actApply.exitCode).toBe(0);
			expect(fs.readFileSync(samplePath, "utf8")).toStartWith("// doc\n");

			// Verify fileToUri sanity
			expect(fileToUri(samplePath)).toStartWith("file://");
		} finally {
			await daemon.shutdown();
			fs.rmSync(tmp, { recursive: true, force: true });
		}
	});
});
