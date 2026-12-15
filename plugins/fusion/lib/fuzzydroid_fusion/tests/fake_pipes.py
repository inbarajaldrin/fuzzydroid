"""In-memory named pipes with the calls winpipe makes of Windows (winpipe.Win32),
so the pipe server, the client and the bridge's use of them run on any OS.

Like Windows: a name exists while a server holds an instance of it; creating
a first instance of an existing name is refused (FILE_FLAG_FIRST_PIPE_INSTANCE);
a client takes a free instance or waits while all are busy; a pipe whose
security descriptor refuses the client's account refuses the open; a client
reads the pipe's owner (the account that created it, unless its descriptor
names another), access list and integrity level, and which process, of which
account, serves its instance; every wait ends on the server's stop event or
the caller's deadline.
"""
import re
import threading
import time

from fuzzydroid_fusion.core import winpipe

ALICE = "S-1-5-21-1111111111-2222222222-3333333333-1001"  # EXAMPLE\alice
_ALIASES = {"SY": winpipe.SYSTEM, "BA": winpipe.ADMINISTRATORS, "WD": "S-1-1-0"}
_RIGHTS = {"GA": 0x10000000, "GR": 0x80000000, "GW": 0x40000000, "FA": 0x1F01FF}


_LEVELS = {"LW": 0x1000, "ME": 0x2000, "HI": 0x3000, "SI": 0x4000}


def parse_sddl(sddl, creator, creator_level=None):
    """The owner, access list and integrity level a pipe created with the
    descriptor `sddl` by the account `creator`, running at `creator_level`,
    has: (owner, [(type, flags, mask, SID)] or None, level or None). As on
    Windows, what a process below medium creates carries its level."""
    owner = re.match(r"O:(S-[\d-]+|SY|BA)", sddl)
    owner = _ALIASES.get(owner.group(1), owner.group(1)) if owner else creator
    label = re.search(r"S:\(ML;;[A-Z]*;;;(LW|ME|HI|SI)\)", sddl)
    level = _LEVELS[label.group(1)] if label else None
    if creator_level is not None and creator_level < 0x2000:
        level = creator_level if level is None else min(level, creator_level)
    dacl = sddl.split("S:", 1)[0]
    if "D:NO_ACCESS_CONTROL" in dacl:
        return owner, None, level
    aces = []
    for kind, flags, rights, sid in re.findall(r"\((A|D);([A-Z]*);([^;]*);;;([^)]*)\)", dacl):
        mask = _RIGHTS[rights] if rights in _RIGHTS else int(rights, 16)
        aces.append((0 if kind == "A" else 1, 0x3 if flags == "OICI" else 0, mask,
                     _ALIASES.get(sid, sid)))
    return owner, aces, level


class _Instance:
    def __init__(self, name, security, holder):
        self.name, self.security, self.holder = name, security, holder
        self.server_open, self.client_open, self.connected = True, False, False
        self.to_server, self.to_client = bytearray(), bytearray()


class _End:
    def __init__(self, instance, side):
        self.instance, self.side = instance, side


class FakePipes:
    def __init__(self, sid=ALICE, stopped=OSError):
        self.sid = sid
        self.stopped = stopped  # the exception a stopped wait raises (winpipe.Stopped)
        self.cond = threading.Condition()
        self.instances = {}  # name -> [_Instance]
        self.refuse = set()  # names whose security descriptor refuses this account
        # The process that creates a pipe: of this account, unless a test says otherwise.
        self.server_process = winpipe.Holder(4242, sid, "C:\\fusion\\Fusion360.exe")
        # The account a created pipe is owned by: the creating process's, unless a test says
        # otherwise (an elevated process's pipe is owned by the Administrators group).
        self.creator = None
        # The integrity level of the process that creates a pipe: medium, unless a test says
        # otherwise (a sandboxed process runs at low).
        self.creator_level = None
        self.events = []  # every stop event made, to tell which were closed

    # winpipe's calls

    def user_sid(self):
        return self.sid

    def event(self):
        event = threading.Event()
        event.closed = False
        self.events.append(event)
        return event

    def set(self, event):
        with self.cond:
            event.set()
            self.cond.notify_all()

    def create(self, name, security, first):
        with self.cond:
            if first and self.live(name):
                raise PermissionError(13, "Access is denied", name)
            instance = _Instance(name, security, self.server_process)
            instance.owner_and_access = parse_sddl(security,
                                                   self.creator or self.server_process.account,
                                                   self.creator_level)
            self.instances.setdefault(name, []).append(instance)
            self.cond.notify_all()
            return _End(instance, "server")

    def connect(self, end, stop):
        assert not stop.closed, "waited on a closed event"
        with self.cond:
            self.cond.wait_for(lambda: end.instance.connected or stop.is_set())
            return end.instance.connected

    def open(self, name, timeout):
        def state():
            live = self.live(name)
            if not live:
                return "missing"
            if name in self.refuse:
                return "refused"
            free = [i for i in live if not i.connected]
            return free[0] if free else None

        with self.cond:
            self.cond.wait_for(lambda: state() is not None, timeout)
            found = state()
            if found == "missing":
                raise FileNotFoundError(2, "The system cannot find the file specified", name)
            if found == "refused":
                raise PermissionError(13, "Access is denied", name)
            if found is None:
                raise TimeoutError(f"every instance of {name} stayed busy")
            found.connected = found.client_open = True
            self.cond.notify_all()
            return _End(found, "client")

    def read(self, end, size, stop, timeout):
        assert stop is None or not stop.closed, "waited on a closed event"
        i = end.instance
        inbox = i.to_server if end.side == "server" else i.to_client

        def peer_gone():
            return not (i.client_open if end.side == "server" else i.server_open)

        with self.cond:
            ready = self.cond.wait_for(
                lambda: inbox or peer_gone() or (stop is not None and stop.is_set()), timeout)
            if inbox:
                data = bytes(inbox[:size])
                del inbox[:size]
                return data
            if peer_gone():
                return b""
            if ready:
                raise self.stopped("the server stopped")
            raise TimeoutError("read timed out")

    def write(self, end, data, stop, timeout):
        i = end.instance
        with self.cond:
            if not (i.client_open if end.side == "server" else i.server_open):
                raise BrokenPipeError(32, "The pipe is being closed")
            (i.to_client if end.side == "server" else i.to_server).extend(data)
            self.cond.notify_all()

    def server(self, end):
        return end.instance.holder

    def security(self, end):
        return end.instance.owner_and_access

    def close(self, end):
        with self.cond:
            if isinstance(end, threading.Event):
                assert not end.closed, "an event closed twice"
                end.closed = True
            elif end.side == "server":
                end.instance.server_open = False
            else:
                end.instance.client_open = False
            self.cond.notify_all()

    # For the tests

    def live(self, name):
        """The instances of `name` a server still holds."""
        return [i for i in self.instances.get(name, []) if i.server_open]

    def wait_until(self, condition, seconds=5.0):
        deadline = time.monotonic() + seconds
        with self.cond:
            while not condition():
                left = deadline - time.monotonic()
                assert left > 0, "timed out"
                self.cond.wait(min(left, 0.05))
