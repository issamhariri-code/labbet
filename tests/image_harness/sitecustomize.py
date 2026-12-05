"""Image-only source-origin audit, inherited by fresh Python subprocesses.

Enabled only by the image verifier's explicit environment and read-only layout.
Never logs source text, process arguments, API responses or credentials.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import sys
import sysconfig
import threading


def install():
    if os.environ.get('LABBET_IMAGE_VERIFY') != '1':
        return
    expected = json.loads(Path('/work/image-source-sha256.json').read_text())
    app = Path('/app')
    unittest_main = Path(sysconfig.get_path('stdlib')) / 'unittest/main.py'
    actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in app.iterdir() if p.is_file()}
    if actual != expected or set(p.name for p in app.iterdir()) != set(expected):
        raise RuntimeError('Native /app files differ from the reviewed manifest')
    directory = Path('/tmp/image-origin')
    directory.mkdir(mode=0o700, exist_ok=True)
    local = threading.local()

    def record(event, **fields):
        value = {'pid': os.getpid(), 'phase': os.environ.get('LABBET_IMAGE_PHASE', 'startup'),
                 'event': event, **fields}
        descriptor = os.open(str(directory / (str(os.getpid()) + '.jsonl')),
                             os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, (json.dumps(value, sort_keys=True) + '\n').encode())
        finally:
            os.close(descriptor)

    def check(event, filename, source=None):
        if not isinstance(filename, (str, bytes)):
            return
        filename = os.fsdecode(filename)
        path = Path(filename)
        if path.name not in expected or path.suffix != '.py':
            return
        resolved = path.resolve()
        # The stdlib test runner has an unrelated main.py. Exempt that exact
        # stdlib path, never an arbitrary file merely sharing its basename.
        if resolved == unittest_main:
            return
        valid = resolved == app / path.name and hashlib.sha256(resolved.read_bytes()).hexdigest() == expected[path.name]
        source_kind = type(source).__name__ if source is not None else None
        if isinstance(source, bytes):
            valid = valid and source == resolved.read_bytes()
        elif isinstance(source, str):
            # Python text-mode reads normalize CRLF before AST parsing.
            valid = valid and source == resolved.read_text()
        record(event if valid else 'violation', path=filename, resolved=str(resolved),
               sha256=expected[path.name], source_kind=source_kind)
        if not valid:
            raise RuntimeError('Production code must come from native /app bytes')

    def audit(event, args):
        if getattr(local, 'busy', False):
            return
        local.busy = True
        try:
            if event == 'open':
                check('source-open', args[0])
            elif event == 'compile':
                check('source-compile', args[1], args[0])
            elif event == 'exec':
                check('code-exec', args[0].co_filename)
            elif event in ('socket.connect', 'socket.bind'):
                address = args[1]
                if isinstance(address, tuple):
                    try:
                        allowed = ipaddress.ip_address(address[0]).is_loopback
                    except ValueError:
                        allowed = address[0] == 'localhost'
                    if not allowed:
                        record('violation', kind='non_loopback_socket')
                        raise RuntimeError('Only loopback synthetic transport is allowed')
            elif event == 'socket.getaddrinfo' and args[0] not in ('localhost', '127.0.0.1', '::1', b'localhost'):
                record('violation', kind='non_loopback_dns')
                raise RuntimeError('External DNS forbidden in image verification')
        finally:
            local.busy = False

    def inherited():
        local.busy = True
        try:
            for name, module in list(sys.modules.items()):
                filename = getattr(module, '__file__', None)
                check('fork-inherited-module', filename)
        finally:
            local.busy = False

    record('process-start', app_hashes=actual)
    sys.addaudithook(audit)
    os.register_at_fork(after_in_child=inherited)


try:
    install()
except Exception:
    # Python normally ignores sitecustomize errors. Fail closed instead.
    os.write(2, b'Image-origin initialization failed\n')
    os._exit(91)
