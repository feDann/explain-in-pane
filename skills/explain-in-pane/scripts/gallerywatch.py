"""Wake the gallery's file protocol on directory changes. Timeouts still cover in-place edits."""
import os
import select
import sys
import time


def write(path, content):
    """Publish a complete file and wake any gallery watchers."""
    parent, name = os.path.split(path)
    tmp = os.path.join(parent, f".{name}.tmp")
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, path)


class GalleryWatch:
    def __init__(self, path):
        self.fd = None
        self.queue = None
        try:
            if hasattr(select, "kqueue"):
                self.fd = os.open(path, os.O_RDONLY)
                self.queue = select.kqueue()
                event = select.kevent(self.fd, filter=select.KQ_FILTER_VNODE,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                      fflags=select.KQ_NOTE_WRITE)
                self.queue.control([event], 0, 0)
            elif sys.platform.startswith("linux"):
                import ctypes
                libc = ctypes.CDLL(None)
                fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                if fd >= 0:
                    self.fd = fd
                    # IN_MOVED_TO and IN_CLOSE_WRITE cover atomic renames and direct writes.
                    if libc.inotify_add_watch(fd, os.fsencode(path), 0x80 | 0x08) < 0:
                        self.close()
        except (OSError, AttributeError, ImportError):
            self.close()

    def until(self, read, timeout):
        """Read immediately, then on notifications or the fallback timer, until truthy."""
        deadline = time.monotonic() + timeout
        while True:
            result = read()
            remaining = deadline - time.monotonic()
            if result or remaining <= 0:
                return result
            self.wait([], min(.03, remaining))

    def wait(self, readers, timeout):
        source = self.queue if self.queue is not None else self.fd
        inputs = readers if source is None else [*readers, source]
        ready = select.select(inputs, [], [], timeout)[0]
        if source in ready:
            if self.queue is not None:
                self.queue.control(None, 1, 0)
            else:
                os.read(self.fd, 65536)
            ready.remove(source)
        return ready

    def close(self):
        if self.queue is not None:
            self.queue.close()
            self.queue = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
