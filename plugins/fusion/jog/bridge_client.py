# Minimal client for the fusion_bridge add-in's socket or named pipe (stdlib only).
#
# Endpoint discovery mirrors the add-in: fusion_bridge.json in the fuzzydroid
# config folder describes a Unix domain socket (macOS/Linux) or a named pipe
# (Windows). A pipe is opened through the add-in's own winpipe module: only a
# bridge pipe of this computer, owned by the account its name carries, with
# the bridge's access list.

import importlib.util
import json
import os
import socket
from pathlib import Path

_WINPIPE = Path(__file__).resolve().parents[1] / 'addin' / 'fusion_bridge' / 'lib' / 'winpipe.py'
_winpipe = None


def _config_dir():
    if os.name == 'nt':
        base = Path(os.environ.get('APPDATA', Path.home() / 'AppData' / 'Roaming'))
    else:
        base = Path.home() / '.config'
    return base / 'fuzzydroid'


def winpipe():
    """The add-in's named pipe module (Windows), loaded from the plugin."""
    global _winpipe
    if _winpipe is None:
        spec = importlib.util.spec_from_file_location('fzd_jog_winpipe', _WINPIPE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _winpipe = module
    return _winpipe


def discover():
    """Return the endpoint dict from the discovery file, or raise."""
    path = _config_dir() / 'fusion_bridge.json'
    if not path.exists():
        raise ConnectionError(f'Bridge discovery file not found: {path} — is the '
                              f'fusion_bridge add-in running inside Fusion?')
    return json.loads(path.read_text())


def _connect(info, timeout):
    """A connection to the endpoint `info`, waiting at most `timeout` seconds
    on it: a socket, or a winpipe connection, which has the same calls."""
    if info.get('transport') == 'pipe':
        return winpipe().connect(info['pipe'], timeout)
    if info.get('transport') != 'uds':
        raise ConnectionError(f"the bridge advertises {info.get('transport')!r}, which this client "
                              'does not use: quit Fusion (File > Exit), run the Fusion plugin\'s '
                              'setup, then start Fusion again')
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(info['path'])
    return sock


def request(payload, timeout=60.0):
    """Send one JSON command to the bridge, return the parsed response dict.
    Raises TimeoutError (socket.timeout) when no reply comes within `timeout`."""
    conn = _connect(discover(), timeout)
    try:
        conn.sendall((json.dumps(payload) + '\n').encode('utf-8'))
        buf = b''
        while b'\n' not in buf:
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError('Bridge closed the connection mid-response')
            buf += chunk
        return json.loads(buf.split(b'\n', 1)[0].decode('utf-8'))
    finally:
        conn.close()


def exec_python(code, timeout=60.0):
    """Run Python on Fusion's main thread; return captured stdout as a string.

    Raises RuntimeError when the bridge reports an error or the executed code
    printed an ERROR traceback (the bridge captures exceptions into stdout).
    """
    resp = request({'cmd': 'exec_python', 'code': code}, timeout=timeout)
    if resp.get('status') != 'ok':
        raise RuntimeError(resp.get('message', str(resp)))
    out = resp.get('output', '')
    if out.startswith('ERROR:'):
        raise RuntimeError(out)
    return out


def exec_json(code, timeout=60.0):
    """exec_python + parse the last stdout line as JSON (the code must print it)."""
    out = exec_python(code, timeout=timeout).strip()
    if not out:
        raise RuntimeError('Fusion code produced no output')
    return json.loads(out.splitlines()[-1])
