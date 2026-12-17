"""Python-level guard for code the agent wrote.

Loaded automatically (through PYTHONPATH) by every Python process the harness
starts for a tool call, including the connector processes that tests spawn.
It installs a PEP 578 audit hook, which cannot be removed once added, and:

- blocks file reads outside the run folder and the Python installation
- blocks file writes outside the run folder
- blocks network connections to anything except 127.0.0.1 / localhost

This is a guard, not a container: native code (DuckDB's C++ engine, for
example) does not raise Python audit events.
"""
import os
import sys

if os.environ.get("SANDBOX_ACTIVE") == "1":
    _norm = lambda p: os.path.normcase(os.path.abspath(p))
    _RUN = _norm(os.environ["SANDBOX_ROOT"])
    _READ = {_RUN} | {_norm(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix) if p}
    _DEVNULL = _norm(os.devnull)
    _LOCAL = {"127.0.0.1", "localhost", "::1", None, ""}
    # The live run adds api.github.com here; tool runs add nothing.
    _ALLOWED_HOSTS = {h for h in os.environ.get("SANDBOX_ALLOW_HOSTS", "").split(",") if h}
    _HOST_LOG = os.path.join(_RUN, "tmp", "hosts.log")
    _WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC

    def _inside(path, roots):
        return any(path == r or path.startswith(r + os.sep) for r in roots)

    def _hook(event, args):
        if event == "open":
            path, mode, flags = args
            if path is None or isinstance(path, int):
                return
            p = _norm(os.fsdecode(path))
            if p == _DEVNULL:
                return
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                      (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
            if writing and not _inside(p, {_RUN}):
                raise PermissionError(f"sandbox: write outside run folder blocked: {p}")
            if not writing and not _inside(p, _READ):
                raise PermissionError(f"sandbox: read outside allowed folders blocked: {p}")
        elif event in ("os.listdir", "os.scandir"):
            path = args[0] if args else None
            if path is None or isinstance(path, int):
                return
            p = _norm(os.fsdecode(path))
            if not _inside(p, _READ):
                raise PermissionError(f"sandbox: listing outside allowed folders blocked: {p}")
        elif event == "socket.connect":
            address = args[1]
            host = address[0] if isinstance(address, tuple) else None
            if host not in _LOCAL and not _ALLOWED_HOSTS:
                raise PermissionError(f"sandbox: network access blocked: {address}")
        elif event == "socket.getaddrinfo":
            host = args[0]
            if isinstance(host, bytes):
                host = host.decode()
            if host not in _LOCAL and _ALLOWED_HOSTS:
                with open(_HOST_LOG, "a", encoding="utf-8") as fh:
                    fh.write(f"{host}\n")
            if host not in _LOCAL and host not in _ALLOWED_HOSTS:
                raise PermissionError(f"sandbox: DNS lookup blocked: {host}")

    sys.addaudithook(_hook)
