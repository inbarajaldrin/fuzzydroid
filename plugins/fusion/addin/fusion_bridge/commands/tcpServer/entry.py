"""Bridge server command — serves newline-delimited JSON on a Unix domain socket
(macOS/Linux: ~/.config/fuzzydroid/fusion_bridge.sock) or TCP 127.0.0.1:8765-8775
(Windows). Endpoint advertised in ~/.config/fuzzydroid/fusion_bridge.json.

All commands are marshaled to Fusion's main UI thread via CustomEvent,
making it safe to call any Fusion API (including documents.open()).

Every request may carry "timeout" (seconds, default 300): a command the main
thread has not started by then is cancelled and never runs, and the reply says
so ("error": "bridge_timeout", "cancelled": true).

Commands:
  {"cmd": "ping"}
  {"cmd": "record_baselines", "reason": "...", "scope": "all"|"active", "only_new_in_session": bool}
  {"cmd": "model_changes"}
  {"cmd": "close_documents", "discard_unsaved": bool}
  {"cmd": "get_document"}
  {"cmd": "list_projects"}
  {"cmd": "list_bodies"}
  {"cmd": "list_components"}
  {"cmd": "export_step", "path": "/tmp/out.step"}
  {"cmd": "export_stl", "path": "/tmp/out.stl"}
  {"cmd": "export_f3d", "path": "/tmp/out.f3d"}
  {"cmd": "open_file", "project": "...", "folders": [...], "file": "..."}
  {"cmd": "search_files", "term": "..."}
  {"cmd": "exec_python", "code": "...", "session_id": "...", "persistent": true}
  {"cmd": "get_bounding_box"}
  {"cmd": "get_timeline"}
  {"cmd": "api_call", "api_path": "rootComponent.sketches.add", "args": [...], "kwargs": {...}, "store_as": "name", "return_properties": [...]}
  {"cmd": "api_docs", "search_term": "...", "category": "class_name|member_name|description|all", "max_results": 5}
  {"cmd": "online_docs", "class_name": "...", "member_name": "..."}
  {"cmd": "clear_context"}
  {"cmd": "cache_files"}
  {"cmd": "search_cached", "term": "..."}
"""

import adsk.core
import adsk.fusion
import traceback
import json
import threading
import queue
import socket
import os
import sys
import io
import time
import inspect
import re
import urllib.request
import urllib.error
from pathlib import Path
from types import ModuleType, FunctionType

from ...lib import fusionAddInUtils as futil
from ...lib import model_baseline
from ... import config

# ── Constants ────────────────────────────────────────────────────────────────

CUSTOM_EVENT_ID = 'FusionBridgeRequestEvent'
TIMER_INTERVAL = 0.2  # 200ms backup timer
# Wire-protocol version, reported by ping. 2: per-request "timeout" with
# cancellation, "startup_complete" in ping, and the model-baseline commands.
PROTOCOL = 2
DEFAULT_TIMEOUT = 300.0

# Port range: try 8765-8775 (Chrome DevToolsActivePort pattern)
PORT_RANGE_START = 8765
PORT_RANGE_END = 8775


# ── Endpoint Discovery ───────────────────────────────────────────────────────
#
# The bridge advertises its live endpoint in a JSON discovery file:
#   {"transport": "uds", "path": "...", "pid": ...}      (macOS/Linux)
#   {"transport": "tcp", "host": "...", "port": N, "pid": ...}   (Windows)


def _config_dir():
    """fuzzydroid per-user config dir (state files, discovery, socket)."""
    if os.name == 'nt':
        base = Path(os.environ.get('APPDATA', Path.home() / 'AppData' / 'Roaming'))
    else:
        base = Path.home() / '.config'
    return base / 'fuzzydroid'


def _discovery_json_path():
    return _config_dir() / 'fusion_bridge.json'


def _uds_path():
    return _config_dir() / 'fusion_bridge.sock'


def _bind_with_fallback(server_socket, host='127.0.0.1'):
    """Try to bind to ports 8765-8775. Return the port that worked.
    Raises OSError if all ports are taken.
    """
    for port in range(PORT_RANGE_START, PORT_RANGE_END + 1):
        try:
            server_socket.bind((host, port))
            return port
        except OSError:
            continue
    raise OSError(f'All ports {PORT_RANGE_START}-{PORT_RANGE_END} are in use')


def _baseline_store():
    return model_baseline.BaselineStore(_config_dir() / 'fusion_model_baselines.json')


_discovery_lock = threading.Lock()
_discovery_endpoint = None


def _write_discovery(endpoint):
    """Advertise the live endpoint, with this process's pid and startup state."""
    global _discovery_endpoint
    with _discovery_lock:
        _discovery_endpoint = dict(endpoint)
    _publish_discovery()


def _publish_discovery():
    """Write the discovery file atomically (a rename), so a watcher of the
    folder sees each update as one event and never reads half a file."""
    with _discovery_lock:
        if _discovery_endpoint is None:
            return
        info = dict(_discovery_endpoint, pid=os.getpid(), protocol=PROTOCOL,
                    startup_complete=_startup_complete.is_set())
        path = _discovery_json_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(info) + '\n')
            os.replace(tmp, path)
        except OSError as e:
            futil.log(f'Fusion Bridge: could not write {path}: {e}', force_console=True)


def _cleanup_discovery_files():
    """Remove only endpoints advertised by this process, never another bridge."""
    try:
        info = json.loads(_discovery_json_path().read_text())
        if info.get('pid') != os.getpid():
            return
    except (OSError, ValueError, AttributeError):
        return
    for p in (_discovery_json_path(), _uds_path()):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass

# ── State ────────────────────────────────────────────────────────────────────

_BRIDGE_ENV_KEY = '_FUZZYDROID_BRIDGE_STARTED'
_stop_flag = False
_server_threads = []
_server_sockets = []
_timer_thread = None

# Seconds between bind retries when a listener can't come up. The server
# thread NEVER exits on bind failure — a transient port/socket squatter must
# cost seconds of retry, not a Fusion restart.
BIND_RETRY_INTERVAL = 10.0
_custom_event = None
_event_handler = None
_work_queue = queue.Queue()

# Must hold references to prevent GC
_handlers = []

# Stored object context for api_call (persists across calls within a session)
_fusion_context = {}

# Persistent Python execution sessions
_python_sessions = {}

# Set once Fusion has finished starting (its startupCompleted event, or
# already true when the add-in starts after startup).
_startup_complete = threading.Event()


# ── Work Item ────────────────────────────────────────────────────────────────


class WorkItem:
    """A unit of work to be executed on the main thread.

    `state` goes queued -> running, or queued -> cancelled when its caller's
    timeout passes first; the lock makes that choice once, so a cancelled
    item never runs.
    """
    __slots__ = ('data', 'result', 'done', 'state', 'lock')

    def __init__(self, data):
        self.data = data
        self.result = None
        self.done = threading.Event()
        self.state = 'queued'
        self.lock = threading.Lock()

    def start(self):
        """Main thread: claim the item. False if its caller already gave up."""
        with self.lock:
            if self.state != 'queued':
                return False
            self.state = 'running'
            return True

    def cancel(self):
        """Caller thread: give up on the item. False if it already started."""
        with self.lock:
            if self.state != 'queued':
                return False
            self.state = 'cancelled'
            return True


# ── CustomEvent Handler (runs on main thread) ───────────────────────────────


class BridgeEventHandler(adsk.core.CustomEventHandler):
    """Handles the custom event on Fusion's main UI thread."""
    def __init__(self):
        super().__init__()

    def notify(self, args):
        """Drain the work queue — this runs on the MAIN THREAD."""
        _drain_queue()


def _drain_queue():
    """Process all pending work items. Must only be called from main thread."""
    while True:
        try:
            item = _work_queue.get_nowait()
        except queue.Empty:
            break
        if not item.start():
            continue  # its caller timed out; it must not run
        try:
            item.result = _handle_command(item.data)
        except Exception as e:
            item.result = {
                'status': 'error',
                'message': str(e),
                'traceback': traceback.format_exc(),
            }
        finally:
            item.done.set()


# ── Dispatch (called from TCP background thread) ────────────────────────────


def _pong():
    return {'status': 'ok', 'message': 'pong', 'bridge': 'fusion_bridge', 'pid': os.getpid(),
            'protocol': PROTOCOL, 'startup_complete': _startup_complete.is_set()}


def _request_timeout(data):
    t = data.get('timeout', DEFAULT_TIMEOUT)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0:
        raise ValueError(f'"timeout" must be a positive number of seconds, not {t!r}')
    return float(t)


def _dispatch_to_main_thread(data):
    """Queue a command for main-thread execution and wait for it, at most the
    request's timeout. A command not started by then is cancelled."""
    # Fast path: ping doesn't need main thread
    cmd = data.get('cmd', '')
    if cmd == 'ping':
        return _pong()
    try:
        timeout = _request_timeout(data)
    except ValueError as e:
        return {'status': 'error', 'error': 'bad_request', 'message': str(e)}

    item = WorkItem(data)
    _work_queue.put(item)

    # Poke the main thread
    try:
        app = adsk.core.Application.get()
        app.fireCustomEvent(CUSTOM_EVENT_ID, '')
    except Exception:
        pass  # backup timer will pick it up

    if item.done.wait(timeout=timeout):
        return item.result
    if item.cancel():
        return {'status': 'error', 'error': 'bridge_timeout', 'cancelled': True,
                'message': f"Fusion's main thread did not take '{cmd}' within {timeout:g}s; "
                           f"it was cancelled and will not run."}
    return {'status': 'error', 'error': 'bridge_timeout', 'cancelled': False,
            'message': f"'{cmd}' started on Fusion's main thread but did not finish within "
                       f"{timeout:g}s; it runs to completion."}


# ── Backup Timer ─────────────────────────────────────────────────────────────


def _timer_loop():
    """Fire custom event every 200ms if work is pending. Guards against dropped events."""
    while not _stop_flag:
        time.sleep(TIMER_INTERVAL)
        if not _work_queue.empty():
            try:
                app = adsk.core.Application.get()
                app.fireCustomEvent(CUSTOM_EVENT_ID, '')
            except Exception:
                pass


# ── Fusion application events (run on the main thread) ──────────────────────

_app_handlers = []  # (event, handler): kept referenced, removed on stop()


def _add_app_handler(event, handler):
    event.add(handler)
    _app_handlers.append((event, handler))


class StartupCompletedHandler(adsk.core.ApplicationEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        _startup_complete.set()
        _publish_discovery()  # the folder event wakes a waiting `launch`


class DocumentSavedHandler(adsk.core.DocumentEventHandler):
    """A cloud save keeps the model, so it becomes the document's baseline."""

    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            model_baseline.record(_baseline_store(), args.document, adsk.fusion.Design.cast,
                                  'cloud_save', os.getpid())
        except Exception:
            futil.log(f'Fusion Bridge: recording the baseline after a save failed:\n'
                      f'{traceback.format_exc()}', force_console=True)


# ── Entry Points ─────────────────────────────────────────────────────────────


def start():
    """Called when the add-in starts (MAIN THREAD). Registers event + launches listeners."""
    global _stop_flag, _timer_thread, _custom_event, _event_handler

    if os.environ.get(_BRIDGE_ENV_KEY):
        if config.DEBUG:
            futil.log('Fusion Bridge: already running, skipping duplicate start()')
        return
    os.environ[_BRIDGE_ENV_KEY] = '1'

    _stop_flag = False

    # Register CustomEvent on the MAIN THREAD — this is critical
    app = adsk.core.Application.get()
    _custom_event = app.registerCustomEvent(CUSTOM_EVENT_ID)
    _event_handler = BridgeEventHandler()
    _custom_event.add(_event_handler)
    _handlers.append(_event_handler)  # prevent GC

    # An add-in loaded at startup hears startupCompleted; one started by hand
    # later finds startup already complete.
    _startup_complete.clear()
    if app.isStartupComplete:
        _startup_complete.set()
    else:
        _add_app_handler(app.startupCompleted, StartupCompletedHandler())
    _add_app_handler(app.documentSaved, DocumentSavedHandler())

    # Start backup timer thread
    _timer_thread = threading.Thread(target=_timer_loop, daemon=True)
    _timer_thread.start()

    # One listener per platform: Unix domain socket on macOS/Linux (no port
    # contention possible), TCP on Windows. The loop is a supervisor — bind
    # failures retry forever, never exit.
    if os.name != 'nt':
        t = threading.Thread(target=_uds_server_loop, daemon=True)
        futil.log('Fusion Bridge: starting (uds)', force_console=True)
    else:
        t = threading.Thread(target=_tcp_server_loop, daemon=True)
        futil.log(f'Fusion Bridge: starting (tcp range {PORT_RANGE_START}-{PORT_RANGE_END})',
                  force_console=True)
    t.start()
    _server_threads.append(t)


def stop():
    """Called when the add-in stops. Shuts down everything."""
    global _stop_flag, _server_socket, _custom_event, _event_handler

    os.environ.pop(_BRIDGE_ENV_KEY, None)
    _stop_flag = True

    # Unregister custom event
    if _custom_event:
        try:
            if _event_handler:
                _custom_event.remove(_event_handler)
            app = adsk.core.Application.get()
            app.unregisterCustomEvent(CUSTOM_EVENT_ID)
        except:
            pass
        _custom_event = None
        _event_handler = None

    for event, handler in _app_handlers:
        try:
            event.remove(handler)
        except Exception:
            pass
    _app_handlers.clear()
    _handlers.clear()

    # Close all server sockets
    for srv in _server_sockets:
        try:
            srv.close()
        except:
            pass
    _server_sockets.clear()
    _server_threads.clear()

    # Remove discovery + socket files
    _cleanup_discovery_files()

    futil.log('Fusion Bridge: server stopped')


# ── Listeners (supervisor loops — never exit on bind failure) ────────────────


def _accept_loop(srv, describe):
    """Accept clients until stop or socket death. Returns on socket error."""
    while not _stop_flag:
        try:
            conn, addr = srv.accept()
            t = threading.Thread(target=_handle_client, args=(conn, addr), daemon=True)
            t.start()
        except socket.timeout:
            continue
        except OSError:
            if not _stop_flag:
                futil.log(f'Fusion Bridge: {describe} listener died, will rebind',
                          force_console=True)
            return


def _uds_server_loop():
    """Serve on a Unix domain socket (macOS/Linux). Supervised: bind failures
    and listener deaths retry every BIND_RETRY_INTERVAL seconds forever."""
    while not _stop_flag:
        sock_path = _uds_path()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.settimeout(1.0)
        try:
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            if sock_path.exists():
                # Stale socket from a crashed bridge, or a live one from another
                # Fusion instance. Probe: connectable means live — leave it alone
                # and keep retrying until that instance exits.
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                probe.settimeout(0.5)
                try:
                    probe.connect(str(sock_path))
                    probe.close()
                    raise OSError('another live bridge owns the socket')
                except (ConnectionRefusedError, FileNotFoundError):
                    sock_path.unlink(missing_ok=True)  # stale — reclaim
                finally:
                    try:
                        probe.close()
                    except OSError:
                        pass
            srv.bind(str(sock_path))
            sock_path.chmod(0o600)
            srv.listen(5)
            _server_sockets.append(srv)
            _write_discovery({'transport': 'uds', 'path': str(sock_path)})
            futil.log(f'Fusion Bridge: listening on uds:{sock_path}', force_console=True)
            _accept_loop(srv, 'uds')
        except Exception as e:
            futil.log(f'Fusion Bridge: uds bind failed ({e}) — retrying in '
                      f'{BIND_RETRY_INTERVAL:.0f}s', force_console=True)
        finally:
            try:
                srv.close()
            except OSError:
                pass
            if srv in _server_sockets:
                _server_sockets.remove(srv)
        if not _stop_flag:
            time.sleep(BIND_RETRY_INTERVAL)


def _tcp_server_loop():
    """Serve on TCP 127.0.0.1 (ports 8765-8775) — the Windows endpoint.
    Supervised like the UDS loop."""
    while not _stop_flag:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.settimeout(1.0)
        try:
            port = _bind_with_fallback(srv, config.HOST)
            srv.listen(5)
            _server_sockets.append(srv)
            _write_discovery({'transport': 'tcp', 'host': config.HOST, 'port': port})
            futil.log(f'Fusion Bridge: listening on {config.HOST}:{port}', force_console=True)
            _accept_loop(srv, 'tcp')
        except Exception as e:
            futil.log(f'Fusion Bridge: tcp bind failed ({e}) — retrying in '
                      f'{BIND_RETRY_INTERVAL:.0f}s', force_console=True)
        finally:
            try:
                srv.close()
            except OSError:
                pass
            if srv in _server_sockets:
                _server_sockets.remove(srv)
        if not _stop_flag:
            time.sleep(BIND_RETRY_INTERVAL)


def _handle_client(conn, addr):
    """Handle a single TCP client connection."""
    try:
        buffer = ''
        while not _stop_flag:
            data = conn.recv(8192)
            if not data:
                break
            buffer += data.decode('utf-8')
            while '\n' in buffer:
                line, buffer = buffer.split('\n', 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    cmd_data = json.loads(line)
                except json.JSONDecodeError as e:
                    response = {'status': 'error', 'message': f'Invalid JSON: {e}'}
                    conn.sendall((json.dumps(response) + '\n').encode('utf-8'))
                    continue

                # Dispatch to main thread (blocks until done)
                result = _dispatch_to_main_thread(cmd_data)
                conn.sendall((json.dumps(result) + '\n').encode('utf-8'))
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except:
            pass


# ── Command Router (runs on MAIN THREAD via CustomEvent) ────────────────────


def _handle_command(data):
    """Route a command dict to the appropriate handler. Runs on main thread."""
    cmd = data.get('cmd', '')
    try:
        if cmd == 'ping':
            return _pong()
        elif cmd == 'record_baselines':
            return _cmd_record_baselines(data)
        elif cmd == 'model_changes':
            return _cmd_model_changes()
        elif cmd == 'close_documents':
            return _cmd_close_documents(data)
        elif cmd == 'get_document':
            return _cmd_get_document()
        elif cmd == 'list_projects':
            return _cmd_list_projects()
        elif cmd == 'list_bodies':
            return _cmd_list_bodies()
        elif cmd == 'list_components':
            return _cmd_list_components()
        elif cmd == 'export_step':
            return _cmd_export(data, 'step')
        elif cmd == 'export_stl':
            return _cmd_export(data, 'stl')
        elif cmd == 'export_f3d':
            return _cmd_export(data, 'f3d')
        elif cmd == 'open_file':
            return _cmd_open_file(data)
        elif cmd == 'search_files':
            return _cmd_search_files(data)
        elif cmd == 'exec_python':
            return _cmd_exec_python(data)
        elif cmd == 'get_bounding_box':
            return _cmd_get_bounding_box()
        elif cmd == 'get_timeline':
            return _cmd_get_timeline()
        elif cmd == 'api_call':
            return _cmd_api_call(data)
        elif cmd == 'api_docs':
            return _cmd_api_docs(data)
        elif cmd == 'online_docs':
            return _cmd_online_docs(data)
        elif cmd == 'clear_context':
            return _cmd_clear_context()
        elif cmd == 'cache_files':
            return _cmd_cache_files()
        elif cmd == 'search_cached':
            return _cmd_search_cached(data)
        else:
            return {'status': 'error', 'message': f'Unknown command: {cmd}'}
    except Exception as e:
        return {'status': 'error', 'message': str(e), 'traceback': traceback.format_exc()}


# ── Command Handlers (all run on MAIN THREAD) ───────────────────────────────


def _cmd_get_document():
    app = adsk.core.Application.get()
    doc = app.activeDocument
    if not doc:
        return {'status': 'error', 'message': 'No active document'}
    design = adsk.fusion.Design.cast(app.activeProduct)
    return {
        'status': 'ok',
        'name': doc.name,
        'bodies': design.rootComponent.bRepBodies.count if design else 0,
        'components': design.rootComponent.allOccurrences.count if design else 0,
    }


def _cmd_list_projects():
    app = adsk.core.Application.get()
    projects = [p.name for p in app.data.dataProjects]
    return {'status': 'ok', 'projects': projects}


def _cmd_list_bodies():
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return {'status': 'error', 'message': 'No active design'}
    bodies = [b.name for b in design.rootComponent.bRepBodies]
    return {'status': 'ok', 'bodies': bodies}


def _cmd_list_components():
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return {'status': 'error', 'message': 'No active design'}
    comps = [occ.name for occ in design.rootComponent.allOccurrences]
    return {'status': 'ok', 'components': comps}


def _cmd_export(data, fmt):
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return {'status': 'error', 'message': 'No active design'}

    doc = app.activeDocument
    safe_name = doc.name.replace(' ', '_').replace('/', '_')
    path = os.path.abspath(data.get('path', f'/tmp/{safe_name}.{fmt}'))

    root = design.rootComponent
    mgr = design.exportManager

    if fmt == 'step':
        opts = mgr.createSTEPExportOptions(path, root)
    elif fmt == 'stl':
        opts = mgr.createSTLExportOptions(root)
        opts.filename = path
    elif fmt == 'f3d':
        opts = mgr.createFusionArchiveExportOptions(path)
    else:
        return {'status': 'error', 'message': f'Unknown format: {fmt}'}

    mgr.execute(opts)
    size = os.path.getsize(path) if os.path.exists(path) else -1
    if size <= 0:
        return {'status': 'error', 'message': f'Fusion wrote no {fmt} file at {path}'}
    # The export keeps the model as it is now, so it becomes the baseline.
    baseline = model_baseline.record(_baseline_store(), doc, adsk.fusion.Design.cast,
                                     f'export_{fmt}', os.getpid())
    return {'status': 'ok', 'path': path, 'size': size, 'document': doc.name, 'baseline': baseline}


def _cmd_open_file(data):
    app = adsk.core.Application.get()
    ui = app.userInterface

    # Terminate any active command first (prevents conflicts)
    if ui.activeCommand != 'SelectCommand':
        ui.commandDefinitions.itemById('SelectCommand').execute()

    project_name = data.get('project', 'Default Project')
    folders = data.get('folders', [])
    file_name = data.get('file', '')

    proj = None
    for p in app.data.dataProjects:
        if p.name == project_name:
            proj = p
            break
    if not proj:
        return {'status': 'error', 'message': f'Project not found: {project_name}'}

    folder = proj.rootFolder
    for fname in folders:
        found = None
        for f in folder.dataFolders:
            if f.name == fname:
                found = f
                break
        if not found:
            return {'status': 'error', 'message': f'Folder not found: {fname}'}
        folder = found

    target = None
    for d in folder.dataFiles:
        if d.name == file_name:
            target = d
            break
    if not target:
        return {'status': 'error', 'message': f'File not found: {file_name}'}

    doc = app.documents.open(target)
    baseline = model_baseline.record(_baseline_store(), doc, adsk.fusion.Design.cast, 'open',
                                     os.getpid(), only_new_in_session=True)
    return {'status': 'ok', 'opened': doc.name, 'baseline': baseline}


def _cmd_search_files(data):
    app = adsk.core.Application.get()
    term = data.get('term', '').lower()
    results = []

    def scan(folder, path=''):
        for f in folder.dataFiles:
            full = f'{path}/{f.name}'
            if term in f.name.lower():
                results.append(full)
        for sf in folder.dataFolders:
            scan(sf, f'{path}/{sf.name}')

    for p in app.data.dataProjects:
        try:
            scan(p.rootFolder, p.name)
        except:
            pass

    return {'status': 'ok', 'term': term, 'matches': results, 'count': len(results)}


def _cmd_exec_python(data):
    code = data.get('code', '')
    session_id = data.get('session_id', 'default')
    persistent = data.get('persistent', False)

    old_stdout = sys.stdout
    sys.stdout = capture = io.StringIO()
    try:
        exec_globals = {'adsk': adsk, '__builtins__': __builtins__}
        # Restore persistent session variables if requested
        if persistent and session_id in _python_sessions:
            exec_globals.update(_python_sessions[session_id])
        exec(code, exec_globals)
        result_val = capture.getvalue()
        # Save session state if persistent
        if persistent:
            saved = {}
            for k, v in exec_globals.items():
                if k.startswith('_') or k in ('adsk', '__builtins__'):
                    continue
                try:
                    json.dumps(v)  # only save JSON-serializable values
                    saved[k] = v
                except (TypeError, ValueError):
                    saved[k] = v  # keep non-serializable in memory too
            _python_sessions[session_id] = saved
    except Exception as e:
        result_val = f'ERROR: {e}\n{traceback.format_exc()}'
    finally:
        sys.stdout = old_stdout

    result = {'status': 'ok', 'output': result_val}
    if persistent:
        result['session_id'] = session_id
        result['session_vars'] = list(_python_sessions.get(session_id, {}).keys())
    return result


def _cmd_record_baselines(data):
    """Record the fingerprint of every open document (or the active one) as its baseline."""
    app = adsk.core.Application.get()
    reason = data.get('reason')
    scope = data.get('scope', 'all')
    if not isinstance(reason, str) or not reason:
        return {'status': 'error', 'error': 'bad_request', 'message': '"reason" is required'}
    if scope not in ('all', 'active'):
        return {'status': 'error', 'error': 'bad_request', 'message': '"scope" is "all" or "active"'}
    docs = list(app.documents) if scope == 'all' else [app.activeDocument]
    store = _baseline_store()
    only_new = bool(data.get('only_new_in_session'))
    out = [model_baseline.record(store, d, adsk.fusion.Design.cast, reason, os.getpid(),
                                 only_new_in_session=only_new)
           for d in docs if d is not None]
    return {'status': 'ok', 'documents': out}


def _cmd_model_changes():
    """Per open document: would closing it without saving lose a model change?"""
    app = adsk.core.Application.get()
    store = _baseline_store()
    return {'status': 'ok', 'documents': [model_baseline.assess(store, d, adsk.fusion.Design.cast)
                                          for d in app.documents]}


def _cmd_close_documents(data):
    """Close every document without saving, as one main-thread step.

    Refuses, closing nothing, when a document would lose a model change and
    "discard_unsaved" is not true; `refused` lists those documents.
    """
    discard = data.get('discard_unsaved')
    if not isinstance(discard, bool):
        return {'status': 'error', 'error': 'bad_request',
                'message': '"discard_unsaved" must be true or false'}
    app = adsk.core.Application.get()
    store = _baseline_store()
    docs = list(app.documents)
    assessed = [model_baseline.assess(store, d, adsk.fusion.Design.cast) for d in docs]
    at_risk = [a for a in assessed if a['would_lose_changes']]
    if at_risk and not discard:
        return {'status': 'ok', 'refused': at_risk, 'closed': [], 'failed': [],
                'has_active_jobs': app.hasActiveJobs}
    closed, failed = [], []
    for d, a in zip(docs, assessed):
        (closed if d.close(False) else failed).append(a)
    return {'status': 'ok', 'refused': [], 'closed': closed, 'failed': failed,
            'has_active_jobs': app.hasActiveJobs}


def _cmd_get_bounding_box():
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return {'status': 'error', 'message': 'No active design'}
    bbox = design.rootComponent.boundingBox
    return {
        'status': 'ok',
        'min': {'x': bbox.minPoint.x, 'y': bbox.minPoint.y, 'z': bbox.minPoint.z},
        'max': {'x': bbox.maxPoint.x, 'y': bbox.maxPoint.y, 'z': bbox.maxPoint.z},
    }


def _cmd_get_timeline():
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return {'status': 'error', 'message': 'No active design'}
    tl = design.timeline
    items = []
    for i in range(tl.count):
        item = tl.item(i)
        items.append({'index': i, 'name': item.name if hasattr(item, 'name') else str(i)})
    return {'status': 'ok', 'count': tl.count, 'items': items}


# ── Generic API Call ─────────────────────────────────────────────────────────


def _resolve_api_path(path):
    """Resolve a dotted API path to an actual Fusion object/method.

    Supports:
      - "app", "ui", "design", "rootComponent" as shortcuts
      - "app.activeDocument.name" — navigate from Application.get()
      - "$sketch1.sketchCurves" — stored object references
      - "adsk.core.Point3D.create" — full module paths
    """
    if not path:
        raise ValueError('api_path is required')

    # Stored object reference ($name or $name.rest)
    if path.startswith('$'):
        parts = path[1:].split('.', 1)
        obj = _fusion_context.get(parts[0])
        if obj is None:
            raise ValueError(f"Stored object '{parts[0]}' not found. Available: {list(_fusion_context.keys())}")
        return _navigate_path(obj, parts[1]) if len(parts) > 1 else obj

    # Full module paths
    if path.startswith('adsk.core.'):
        return _navigate_path(adsk.core, path[10:])
    if path.startswith('adsk.fusion.'):
        return _navigate_path(adsk.fusion, path[12:])

    # Shortcut roots
    app = adsk.core.Application.get()
    shortcuts = {
        'app': app,
        'ui': app.userInterface,
        'design': app.activeProduct,
        'rootComponent': adsk.fusion.Design.cast(app.activeProduct).rootComponent if app.activeProduct else None,
    }

    # Exact shortcut
    if path in shortcuts:
        return shortcuts[path]

    # Shortcut prefix
    for prefix, root in shortcuts.items():
        if path.startswith(prefix + '.'):
            if root is None:
                raise ValueError(f"Cannot resolve '{prefix}' — no active product")
            return _navigate_path(root, path[len(prefix) + 1:])

    # Default: navigate from app
    return _navigate_path(app, path)


def _navigate_path(obj, path):
    """Walk a dotted attribute path from obj."""
    for part in path.split('.'):
        if not part:
            continue
        # Support collection indexing: bodies[0]
        if '[' in part:
            attr_name, idx_str = part.split('[', 1)
            idx = int(idx_str.rstrip(']'))
            obj = getattr(obj, attr_name)
            obj = obj.item(idx) if hasattr(obj, 'item') else obj[idx]
        else:
            obj = getattr(obj, part)
        if obj is None:
            raise ValueError(f"Path resolved to None at '{part}'")
    return obj


def _resolve_argument(arg):
    """Resolve an argument that might be a literal, an API path, or a constructor.

    - None/bool/int/float → pass through
    - str with '.' or '$' → try API path resolution, fall back to literal string
    - dict with "type" key → construct a Fusion object (Point3D, Vector3D, etc.)
    - list → recursively resolve each element
    """
    if arg is None or isinstance(arg, (bool, int, float)):
        return arg

    if isinstance(arg, str):
        if '.' in arg or arg.startswith('$') or arg in ('app', 'ui', 'design', 'rootComponent'):
            try:
                return _resolve_api_path(arg)
            except Exception:
                return arg  # literal string
        return arg

    if isinstance(arg, dict) and 'type' in arg:
        return _construct_object(arg)

    if isinstance(arg, list):
        return [_resolve_argument(item) for item in arg]

    return arg


def _construct_object(spec):
    """Construct a Fusion API object from a dict spec.

    Example: {"type": "Point3D", "x": 1, "y": 2, "z": 3}
             → adsk.core.Point3D.create(1, 2, 3)
    """
    obj_type = spec.get('type', '')
    cls = getattr(adsk.core, obj_type, None) or getattr(adsk.fusion, obj_type, None)
    if cls is None:
        raise ValueError(f"Unknown type: {obj_type}")

    params = {k: v for k, v in spec.items() if k != 'type'}

    if hasattr(cls, 'create'):
        if obj_type in ('Point3D', 'Vector3D'):
            return cls.create(params.get('x', 0), params.get('y', 0), params.get('z', 0))
        if obj_type == 'Point2D':
            return cls.create(params.get('x', 0), params.get('y', 0))
        if obj_type == 'ValueInput':
            if 'real' in params:
                return cls.createByReal(params['real'])
            return cls.createByString(params.get('string', params.get('value', '0')))
        return cls.create(**params)

    return cls(**params)


def _extract_result_info(result, properties=None):
    """Extract readable info from a Fusion API result object."""
    if result is None:
        return 'None'
    if isinstance(result, (str, int, float, bool)):
        return str(result)

    if properties:
        info = {}
        for prop in properties:
            try:
                val = getattr(result, prop, None)
                if hasattr(val, 'count'):
                    info[prop] = val.count
                elif hasattr(val, 'name'):
                    info[prop] = val.name
                else:
                    info[prop] = str(val) if val is not None else None
            except Exception:
                info[prop] = '<error>'
        return info

    # Default info
    try:
        if hasattr(result, 'name'):
            return f"{type(result).__name__}(name='{result.name}')"
        if hasattr(result, 'count'):
            return f"{type(result).__name__}(count={result.count})"
        if hasattr(result, 'objectType'):
            return str(result.objectType)
        return type(result).__name__
    except Exception:
        return type(result).__name__


def _cmd_api_call(data):
    """Generic API path resolver — call any Fusion 360 API method.

    Request format:
      {"cmd": "api_call",
       "api_path": "rootComponent.sketches.add",
       "args": ["rootComponent.xYConstructionPlane"],
       "kwargs": {},
       "store_as": "sketch1",
       "return_properties": ["name", "isVisible"]}
    """
    api_path = data.get('api_path', '')
    args = data.get('args', [])
    kwargs = data.get('kwargs', {})
    store_as = data.get('store_as')
    return_properties = data.get('return_properties', [])

    target = _resolve_api_path(api_path)
    resolved_args = [_resolve_argument(a) for a in args]
    resolved_kwargs = {k: _resolve_argument(v) for k, v in kwargs.items()}

    if callable(target):
        result = target(*resolved_args, **resolved_kwargs)
    else:
        result = target  # property access

    if store_as:
        _fusion_context[store_as] = result

    info = _extract_result_info(result, return_properties if return_properties else None)

    resp = {
        'status': 'ok',
        'result': info,
        'type': type(result).__name__ if result is not None else 'None',
    }
    if store_as:
        resp['stored_as'] = store_as
    resp['context_keys'] = list(_fusion_context.keys())
    return resp


def _cmd_clear_context():
    """Clear all stored objects from the api_call context."""
    count = len(_fusion_context)
    _fusion_context.clear()
    return {'status': 'ok', 'cleared': count}


# ── API Documentation (runtime introspection) ───────────────────────────────


def _cmd_api_docs(data):
    """Search the live Fusion 360 API via introspection.

    Request: {"cmd": "api_docs", "search_term": "Sketch", "category": "class_name", "max_results": 5}
    Categories: class_name, member_name, description, all
    """
    search_term = data.get('search_term', '')
    category = data.get('category', 'class_name')
    max_results = data.get('max_results', 5)

    if not search_term:
        return {'status': 'error', 'message': 'search_term is required'}

    search_lower = search_term.lower()
    if search_lower.startswith('adsk.'):
        search_lower = search_lower[5:]

    # Split namespace.class.member if dotted
    namespace_prefix = None
    if '.' in search_lower:
        parts = search_lower.split('.', 1)
        namespace_prefix = parts[0]
        search_lower = parts[1]
        if '.' in search_lower:
            parts2 = search_lower.split('.', 1)
            search_lower = parts2[1]  # member name portion

    if category != 'description':
        search_lower = search_lower.split()[0] if search_lower else ''

    exact = []
    partial = []

    def short_doc(member, name):
        doc = getattr(member, '__doc__', '') or ''
        first = doc[:doc.find('.')].strip() if '.' in doc else doc.strip()
        return {'name': name, 'doc': first[:200]}

    def class_info(cls, ns):
        doc = (cls.__doc__ or '')[:500]
        props = []
        funcs = []
        for mname, mobj in cls.__dict__.items():
            if mname.startswith('_') or mname in ('thisown', 'cast'):
                continue
            if isinstance(mobj, property):
                props.append(short_doc(mobj, mname))
            elif isinstance(mobj, FunctionType):
                funcs.append(short_doc(mobj, mname))
        result = {'type': 'class', 'name': cls.__name__, 'namespace': f'adsk.{ns}', 'doc': doc}
        if props:
            result['properties'] = props[:15]
        if funcs:
            result['functions'] = funcs[:15]
        return result

    def func_info(func, cls_name, ns):
        result = {'type': 'function', 'name': func.__name__, 'class': cls_name, 'namespace': f'adsk.{ns}'}
        doc = (func.__doc__ or '')[:500]
        if doc:
            result['doc'] = doc
        try:
            sig = str(inspect.signature(func))
            sig = sig.replace('(self, ', '(').replace('(self)', '()')
            result['signature'] = sig
        except Exception:
            pass
        return result

    def prop_info(prop, pname, cls_name, ns):
        result = {'type': 'property', 'name': pname, 'class': cls_name, 'namespace': f'adsk.{ns}'}
        doc = (prop.__doc__ or '')[:500]
        if doc:
            result['doc'] = doc
        if prop.fset is None:
            result['readonly'] = True
        return result

    import adsk as adsk_root
    for ns_name, ns_mod in adsk_root.__dict__.items():
        if ns_name.startswith('_') or not isinstance(ns_mod, ModuleType):
            continue
        if namespace_prefix and namespace_prefix != ns_name.lower():
            continue

        for cls_name, cls_obj in ns_mod.__dict__.items():
            if cls_name.startswith('_') or not isinstance(cls_obj, type):
                continue

            cls_lower = cls_name.lower()

            if category in ('class_name', 'all'):
                if search_lower == cls_lower:
                    exact.append(('class', ns_name, cls_obj, None))
                elif search_lower in cls_lower:
                    partial.append(('class', ns_name, cls_obj, None))

            if category in ('description', 'all'):
                if search_lower in (cls_obj.__doc__ or '').lower():
                    partial.append(('class', ns_name, cls_obj, None))

            if category in ('member_name', 'description', 'all'):
                for mname, mobj in cls_obj.__dict__.items():
                    if mname.startswith('_') or mname in ('thisown', 'cast'):
                        continue
                    if not isinstance(mobj, (property, FunctionType)):
                        continue
                    if category in ('member_name', 'all') and search_lower in mname.lower():
                        bucket = exact if search_lower == mname.lower() else partial
                        bucket.append(('member', ns_name, cls_obj, mobj))
                    if category in ('description', 'all') and search_lower in (mobj.__doc__ or '').lower():
                        partial.append(('member', ns_name, cls_obj, mobj))

            if len(exact) >= max_results:
                break
        if len(exact) >= max_results:
            break

    results = []
    for match_type, ns_name, cls_obj, member_obj in (exact + partial)[:max_results]:
        if match_type == 'class':
            results.append(class_info(cls_obj, ns_name))
        elif isinstance(member_obj, property):
            pname = next((n for n, m in cls_obj.__dict__.items() if m is member_obj), '?')
            results.append(prop_info(member_obj, pname, cls_obj.__name__, ns_name))
        elif isinstance(member_obj, FunctionType):
            results.append(func_info(member_obj, cls_obj.__name__, ns_name))

    if not results:
        return {'status': 'ok', 'results': [], 'message': f"No results for '{search_term}' in category '{category}'"}
    return {'status': 'ok', 'results': results}


# ── Online Documentation (Autodesk cloudhelp) ───────────────────────────────


def _cmd_online_docs(data):
    """Fetch rich API docs from Autodesk's cloudhelp pages.

    Request: {"cmd": "online_docs", "class_name": "ExtrudeFeatures", "member_name": "createInput"}
    """
    class_name = data.get('class_name', '')
    member_name = data.get('member_name', '')

    if not class_name:
        return {'status': 'error', 'message': 'class_name is required'}

    base_url = 'https://help.autodesk.com/cloudhelp/ENU/Fusion-360-API/files'
    filename = f"{class_name}_{member_name}.htm" if member_name else f"{class_name}.htm"
    url = f"{base_url}/{filename}"

    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'FusionBridge/1.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode('utf-8')

        result = {'url': url, 'class_name': class_name}
        if member_name:
            result['member_name'] = member_name

        # Description
        m = re.search(r'<h2[^>]*>\s*Description\s*</h2>\s*<p>(.*?)</p>', html, re.DOTALL | re.IGNORECASE)
        if m:
            result['description'] = re.sub(r'<[^>]+>', '', m.group(1)).strip()

        # Parameters table
        m = re.search(r'<h2[^>]*>\s*Parameters\s*</h2>(.*?)<h2', html, re.DOTALL | re.IGNORECASE)
        if m:
            params = []
            rows = re.findall(r'<tr[^>]*>(.*?)</tr>', m.group(1), re.DOTALL)
            for row in rows[1:]:
                cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)
                if len(cells) >= 3:
                    params.append({
                        'name': re.sub(r'<[^>]+>', '', cells[0]).strip(),
                        'type': re.sub(r'<[^>]+>', '', cells[1]).strip(),
                        'description': re.sub(r'<[^>]+>', '', cells[2]).strip(),
                    })
            if params:
                result['parameters'] = params

        # Return value
        m = re.search(r'<h2[^>]*>\s*Return Value\s*</h2>(.*?)<h2', html, re.DOTALL | re.IGNORECASE)
        if m:
            rows = re.findall(r'<tr[^>]*>(.*?)</tr>', m.group(1), re.DOTALL)
            for row in rows[1:]:
                cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)
                if len(cells) >= 2:
                    result['return_type'] = re.sub(r'<[^>]+>', '', cells[0]).strip()
                    result['return_description'] = re.sub(r'<[^>]+>', '', cells[1]).strip()
                    break

        # Python syntax
        m = re.search(r'returnValue\s*=\s*\w+\.<strong>(\w+)</strong>\((.*?)\)', html)
        if m:
            result['syntax'] = f"{m.group(1)}({m.group(2)})"

        return {'status': 'ok', **result}

    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {'status': 'error', 'message': f'Page not found: {url}', 'suggestion': 'Try different spelling or use api_docs for introspection'}
        return {'status': 'error', 'message': f'HTTP {e.code}: {e}'}
    except Exception as e:
        return {'status': 'error', 'message': str(e)}


# ── File Cache ───────────────────────────────────────────────────────────────

CACHE_PATH = '/tmp/f360_file_cache.json'


def _cmd_cache_files():
    """Scan all projects and folders, write a cache file for instant search later."""
    app = adsk.core.Application.get()
    entries = []
    project_count = 0
    folder_count = 0

    def scan(folder, project_name, path_parts):
        nonlocal folder_count
        folder_count += 1
        for f in folder.dataFiles:
            entries.append({
                'project': project_name,
                'folders': list(path_parts),
                'name': f.name,
                'path': '/'.join([project_name] + list(path_parts) + [f.name]),
                'id': f.id if hasattr(f, 'id') else None,
            })
        for sf in folder.dataFolders:
            scan(sf, project_name, path_parts + [sf.name])

    for p in app.data.dataProjects:
        project_count += 1
        try:
            scan(p.rootFolder, p.name, [])
        except Exception:
            pass

    import datetime
    cache = {
        'timestamp': datetime.datetime.utcnow().isoformat() + 'Z',
        'projects': project_count,
        'folders_scanned': folder_count,
        'file_count': len(entries),
        'files': entries,
    }

    with open(CACHE_PATH, 'w') as f:
        json.dump(cache, f)

    return {
        'status': 'ok',
        'projects': project_count,
        'folders_scanned': folder_count,
        'file_count': len(entries),
        'cache_path': CACHE_PATH,
    }


def _cmd_search_cached(data):
    """Search the file cache. Falls back to live scan if no cache exists."""
    term = data.get('term', '').lower()
    if not term:
        return {'status': 'error', 'message': 'term is required'}

    if not os.path.exists(CACHE_PATH):
        return {'status': 'error', 'message': 'No cache exists. Run cache_files first.', 'hint': 'Send {"cmd": "cache_files"} to build the index.'}

    with open(CACHE_PATH) as f:
        cache = json.load(f)

    matches = []
    for entry in cache.get('files', []):
        if term in entry['name'].lower():
            matches.append(entry)

    return {
        'status': 'ok',
        'term': term,
        'matches': matches,
        'count': len(matches),
        'cache_timestamp': cache.get('timestamp', '?'),
        'total_files_in_cache': cache.get('file_count', 0),
    }
