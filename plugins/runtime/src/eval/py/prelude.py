from __future__ import annotations

# OMP prelude helpers (loaded once into the runner namespace)
if "__omp_prelude_loaded__" not in globals():
    __omp_prelude_loaded__ = True
    from pathlib import Path
    import asyncio, os, json, re, urllib.error, urllib.request
    import asyncio as _omp_asyncio
    from urllib.parse import unquote

    _emit_status = __omp_emit_status  # type: ignore[name-defined]
    _emit_image = __omp_emit_image  # type: ignore[name-defined]

    def env(key: str | None = None, value: str | None = None):
        """Get/set environment variables."""
        if key is None:
            items = dict(sorted(os.environ.items()))
            _emit_status("env", count=len(items), keys=list(items.keys())[:20])
            return items
        if value is not None:
            os.environ[key] = value
            _emit_status("env", key=key, value=value, action="set")
            return value
        val = os.environ.get(key)
        _emit_status("env", key=key, value=val, action="get")
        return val

    _OMP_INTERNAL_URL_RE = re.compile(r"^([a-z][a-z0-9+.-]*)://(.*)$", re.IGNORECASE)

    def _omp_url_roots() -> dict:
        try:
            roots = json.loads(os.environ.get("PI_EVAL_LOCAL_ROOTS") or "{}")
        except (ValueError, TypeError):
            return {}
        return roots if isinstance(roots, dict) else {}

    def _resolve_omp_path(path: str | Path) -> Path:
        if not isinstance(path, str):
            return Path(path)
        match = _OMP_INTERNAL_URL_RE.match(path)
        if not match:
            return Path(path)
        scheme = match.group(1).lower()
        root = _omp_url_roots().get(scheme)
        if not root:
            raise ValueError(f"Protocol paths are not supported by this helper: {path}")
        relative = unquote(match.group(2).replace("\\", "/"))
        root_path = os.path.abspath(root)
        if relative == "":
            return Path(root_path)
        rel_path = Path(relative)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ValueError(f"Unsafe {scheme}:// path (absolute or traversal): {path}")
        resolved = os.path.abspath(os.path.join(root_path, relative))
        if resolved != root_path and not resolved.startswith(root_path + os.sep):
            raise ValueError(f"{scheme}:// path escapes its root: {path}")
        return Path(resolved)

    def read(path: str | Path, offset: int = 1, limit: int | None = None) -> str:
        """Read local file contents. offset/limit are 1-indexed lines."""
        p = _resolve_omp_path(path)
        if p.is_dir():
            raise IsADirectoryError(f"Cannot read directory: {p}")
        data = p.read_text(encoding="utf-8")
        lines = data.splitlines(keepends=True)
        if offset > 1 or limit is not None:
            start = max(0, offset - 1)
            end = start + limit if limit is not None else len(lines)
            lines = lines[start:end]
            data = "".join(lines)
        preview = data[:500]
        _emit_status("read", path=str(p), chars=len(data), preview=preview)
        return data

    def write(path: str | Path, content: str) -> Path:
        """Write local file contents (creating parent directories)."""
        p = _resolve_omp_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="")
        _emit_status("write", path=str(p), chars=len(content))
        return p

    __omp_register_sync_helpers(read, write)  # type: ignore[name-defined]

    def _tool_proxy_from_env() -> tuple[str, str, str]:
        base = os.environ.get("PI_TOOL_BRIDGE_URL")
        token = os.environ.get("PI_TOOL_BRIDGE_TOKEN")
        session = os.environ.get("PI_TOOL_BRIDGE_SESSION")
        if not base or not token or not session:
            raise RuntimeError("prelude bridge is unavailable in this kernel")
        return (base.rstrip("/"), token, session)

    _BRIDGE_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _bridge_call(name: str, args: dict):
        """POST one request to the host loopback bridge and return its `value`."""
        base, token, session = _tool_proxy_from_env()
        _run_id_getter = globals().get("__omp_current_run_id__")
        _run_id = (
            _run_id_getter()
            if callable(_run_id_getter)
            else globals().get("__omp_run_id__")
        )
        if callable(_run_id_getter) and not _run_id:
            raise RuntimeError(
                f"bridge call {name!r} ran outside an executing cell"
            )
        payload = json.dumps(
            {
                "session": session,
                "run": _run_id,
                "name": name,
                "args": args,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/v1/tool",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
        try:
            with _BRIDGE_OPENER.open(req) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            raise RuntimeError(
                f"bridge call {name!r}: non-JSON response: {body[:200]!r}"
            ) from None
        if not isinstance(data, dict) or not data.get("ok"):
            msg = (data or {}).get("error") if isinstance(data, dict) else None
            raise RuntimeError(msg or f"bridge call {name!r} failed")
        return data.get("value")

    def _surface_bridged_tool_images(value):
        """Emit bridged image blocks and replace raw base64 payloads with a summary."""
        if not isinstance(value, dict):
            return value
        images = value.get("images")
        if not isinstance(images, list) or not images:
            return value
        shown = 0
        for image in images:
            if isinstance(image, dict) and isinstance(image.get("data"), str) and _emit_image(image):
                shown += 1
        if shown == 0:
            return value
        surfaced = {key: item for key, item in value.items() if key != "images"}
        suffix = "" if shown == 1 else "s"
        surfaced["images"] = f"({shown} image{suffix} displayed)"
        return surfaced

    async def _omp_prelude(name: str, parameters=None):
        """Invoke one registered eval prelude capability through the host bridge."""
        value = await _omp_asyncio.to_thread(
            _bridge_call,
            "__prelude__",
            {"name": name, "parameters": parameters},
        )
        return _surface_bridged_tool_images(value)

    __omp_prelude__ = _omp_prelude

    async def __omp_call_tool__(name: str, args: dict):
        """Invoke a host bridge endpoint directly (`__prelude__`)."""
        value = await _omp_asyncio.to_thread(_bridge_call, name, args)
        return _surface_bridged_tool_images(value)

    def log(message):
        _emit_status("log", message=str(message))
        return None

    def phase(title):
        globals()["__omp_current_phase__"] = str(title)
        _emit_status("phase", title=str(title))
        return None

    def _head_tail(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        if limit <= 64:
            return text[:limit]
        head = int(limit * 0.55)
        tail = limit - head - 40
        omitted = len(text) - head - tail
        return f"{text[:head].rstrip()}\n... [{omitted} chars omitted] ...\n{text[-tail:].lstrip()}"

    def rg(
        queries: str | list[str | dict],
        path: str | Path = ".",
        *,
        glob: str | None = None,
        max_chars: int = 8000,
    ) -> str:
        """Run one or more ripgrep searches concurrently and return a compact <=max_chars summary."""
        import concurrent.futures as _cf
        import shutil as _shutil
        import subprocess as _sp

        items = [queries] if isinstance(queries, (str, dict)) else list(queries)
        if not items:
            return ""
        rg_bin = _shutil.which("rg")
        per_cap = max(400, max_chars // max(len(items), 1))

        def _one(item: str | dict) -> str:
            if isinstance(item, str):
                pat, p, g, extra = item, str(path), glob, []
            else:
                pat = str(item["pattern"])
                p = str(item.get("path", path))
                g = item.get("glob", glob)
                extra = list(item.get("flags") or [])
            if rg_bin:
                cmd = [rg_bin, "--no-heading", "--line-number", "--color=never"]
                if g:
                    cmd.extend(["-g", str(g)])
                cmd.extend(extra)
                cmd.extend([pat, p])
                res = _sp.run(cmd, capture_output=True, text=True, timeout=15)
                out = (res.stdout or "").strip()
                if res.returncode not in (0, 1) and not out:
                    out = f"[rg error {res.returncode}] {(res.stderr or '').strip()}"
            else:
                rx = re.compile(pat)
                hits: list[str] = []
                root = Path(p)
                files = [root] if root.is_file() else root.rglob(g or "*")
                for fp in files:
                    if not fp.is_file() or ".git" in fp.parts:
                        continue
                    try:
                        for i, line in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                            if rx.search(line):
                                hits.append(f"{fp}:{i}:{line}")
                                if len(hits) >= 200:
                                    break
                    except OSError:
                        continue
                    if len(hits) >= 200:
                        break
                out = "\n".join(hits)
            body = _head_tail(out, per_cap) if out else "(no matches)"
            return f"### rg `{pat}` ({p})\n{body}" if len(items) > 1 else body

        if len(items) == 1:
            return _head_tail(_one(items[0]), max_chars)
        with _cf.ThreadPoolExecutor(max_workers=min(len(items), 8)) as pool:
            parts = list(pool.map(_one, items))
        return _head_tail("\n\n".join(parts), max_chars)

    def checks(
        cmds: list[str | list[str]],
        *,
        cwd: str | Path | None = None,
        timeout: float = 60,
        max_chars: int = 8000,
    ) -> str:
        """Run independent shell checks concurrently: 1-line pass summaries, head-tail folded failures."""
        import concurrent.futures as _cf
        import subprocess as _sp
        import time as _time

        if not cmds:
            return ""
        work_dir = str(cwd) if cwd is not None else None
        per_fail_cap = max(800, max_chars // max(len(cmds), 1))

        def _run_one(cmd: str | list[str]) -> str:
            label = cmd if isinstance(cmd, str) else " ".join(cmd)
            t0 = _time.monotonic()
            try:
                res = _sp.run(
                    cmd,
                    shell=isinstance(cmd, str),
                    cwd=work_dir,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                dt = _time.monotonic() - t0
                if res.returncode == 0:
                    return f"[OK {dt:.1f}s] {label}"
                combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
                return f"[FAIL rc={res.returncode} {dt:.1f}s] {label}\n{_head_tail(combined, per_fail_cap)}"
            except _sp.TimeoutExpired as exc:
                dt = _time.monotonic() - t0
                combined = (str(exc.stdout or "") + "\n" + str(exc.stderr or "")).strip()
                return f"[TIMEOUT {dt:.1f}s] {label}\n{_head_tail(combined, per_fail_cap)}"

        with _cf.ThreadPoolExecutor(max_workers=min(len(cmds), 8)) as pool:
            parts = list(pool.map(_run_one, cmds))
        return _head_tail("\n\n".join(parts), max_chars)

    def sh(
        cmd: str | list[str],
        *,
        cwd: str | Path | None = None,
        timeout: float = 60,
        max_chars: int = 8000,
        check: bool = False,
    ) -> str:
        """Run a local shell command (str or argv list) and return head-tail capped output."""
        import subprocess as _sp

        res = _sp.run(
            cmd,
            shell=isinstance(cmd, str),
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        stdout = (res.stdout or "").strip()
        stderr = (res.stderr or "").strip()
        if res.returncode == 0:
            return _head_tail(stdout or stderr, max_chars)
        combined = "\n".join(x for x in (stdout, stderr) if x)
        folded = _head_tail(combined, max_chars)
        if check:
            raise RuntimeError(f"[rc={res.returncode}] {folded}")
        return f"[rc={res.returncode}]\n{folded}" if folded else f"[rc={res.returncode}]"

    def ssh(
        host: str | list[str],
        cmd: str,
        *,
        timeout: float = 60,
        max_chars: int = 8000,
        check: bool = False,
    ) -> str:
        """Run a remote command over non-interactive SSH (single host or parallel list of hosts)."""
        import concurrent.futures as _cf

        hosts = [host] if isinstance(host, str) else list(host)
        if not hosts:
            return ""
        per_cap = max(600, max_chars // len(hosts))

        def _one(h: str) -> str:
            argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", h, cmd]
            out = sh(argv, timeout=timeout, max_chars=per_cap, check=check)
            return f"### {h}\n{out}" if len(hosts) > 1 else out

        if len(hosts) == 1:
            return _one(hosts[0])
        with _cf.ThreadPoolExecutor(max_workers=min(len(hosts), 8)) as pool:
            parts = list(pool.map(_one, hosts))
        return _head_tail("\n\n".join(parts), max_chars)

    def http(
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        json: object = None,
        data: str | bytes | None = None,
        timeout: float = 20,
        max_chars: int = 8000,
    ) -> dict:
        """Perform an HTTP request (returns status, headers, and parsed json or head-tail capped text; keeps 4xx/5xx bodies)."""
        import json as _json

        hdrs = dict(headers or {})
        body_bytes: bytes | None = None
        if json is not None:
            body_bytes = _json.dumps(json, ensure_ascii=False).encode("utf-8")
            if not any(k.lower() == "content-type" for k in hdrs):
                hdrs["Content-Type"] = "application/json"
        elif data is not None:
            body_bytes = data.encode("utf-8") if isinstance(data, str) else data

        req = urllib.request.Request(url, data=body_bytes, headers=hdrs, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                resp_headers = dict(resp.headers.items())
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
            raw = exc.read()

        text = raw.decode("utf-8", errors="replace")
        ct = next((v for k, v in resp_headers.items() if k.lower() == "content-type"), "").lower()
        out: dict = {"status": status, "headers": resp_headers}
        if len(text) <= max_chars and ("json" in ct or text.lstrip().startswith(("{", "["))):
            try:
                out["json"] = _json.loads(text)
                return out
            except ValueError:
                pass
        out["text"] = _head_tail(text, max_chars)
        return out

    __omp_register_sync_helpers(rg, checks, sh, ssh, http)  # type: ignore[name-defined]
