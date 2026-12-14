#!/usr/bin/env python3
"""The terminal multiplexers the explain pane can open in: Rex, herdr and the herdr desktop app.

show.py reaches a multiplexer only through a `Mux` in REGISTRY, the way it reaches a viewer only
through renderer.REGISTRY. A `Mux` answers these questions, all about panes (Rex calls them blocks):

  present(env)                 The agent's own pane id when `env` says the agent runs inside this
                               multiplexer, else None. Reads `env` only and runs nothing.
  resolve_anchor(pane)         Verify or replace the inherited id before using a gallery.
  pane_pid(pane)               The pid of the process `pane` started (its shell), or None when the
                               multiplexer does not say. Used for nested multiplexers and Rex
                               anchor verification.
  window_of(pane)              The id of the tab that holds `pane`, or None once the pane is gone.
  open(anchor, argv, label)    A new pane to the right of `anchor`, half its width, that does not
                               take focus, runs `argv` and closes when it exits. Returns its id.
  close(pane)                  Closes a pane that `open` returned, if it can; failing is fine.
  send_keys(pane, text)        Types `text` into `pane`, as if the user pressed those keys. It is
                               what `show.py --keys` and the `r` swap send to the viewer.
  read(pane)                   What `pane` shows, as plain text.

A pane id is a string that the other commands accept, so it is stored in the gallery. Each method
raises MuxError when the multiplexer's command fails.

To add a multiplexer, subclass Mux, give it a `name`, and append it to REGISTRY. A fake one in
tests/test_mux.py is a template. The order of REGISTRY does not matter: no multiplexer is the
default. When only one finds its variables, that is the one. When several do, because one runs
inside another and its panes inherit the outer one's variables, each is asked for its pane's pid,
and the one whose pane is the nearest ancestor of this process holds the agent. When none can say,
detect() raises MuxError rather than guess.

`mux.py` prints the name of the multiplexer this shell runs in and exits 0, or prints nothing on
stdout and exits 1.
"""
import json
import os
import shlex
import subprocess
import sys

class MuxError(RuntimeError):
    """A multiplexer command failed. The message says which and why."""


def run(argv):
    """The stdout of the command `argv`; MuxError when it is missing or exits non-zero."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True)
    except FileNotFoundError:
        raise MuxError(f"{argv[0]}: command not found") from None
    if r.returncode:
        command = " ".join(a for a in argv[:3] if not a.startswith("-"))    # `rex split`, not its options
        why = r.stderr.strip() or r.stdout.strip() or f"exit status {r.returncode}"
        raise MuxError(f"{command}: {why}")
    return r.stdout


class Mux:
    name = ""       # for the gallery's folder name and messages

    def __init__(self, env):
        self.env = env

    @classmethod
    def present(cls, env):
        raise NotImplementedError

    def resolve_anchor(self, pane):
        """Called by show.py, leaving the session-start probe cheap."""
        return pane

    def pane_pid(self, pane):
        """None: this multiplexer cannot say which process a pane runs."""
        return None

    def window_of(self, pane):
        raise NotImplementedError

    def open(self, anchor, argv, label):
        raise NotImplementedError

    def close(self, pane):
        """Does nothing unless a subclass can close a pane."""

    def send_keys(self, pane, text):
        raise NotImplementedError

    def read(self, pane):
        raise NotImplementedError


class Rex(Mux):
    """Rex: `rex` finds its server through $REX_SERVER, and a pane is a block."""
    name = "rex"

    def __init__(self, env):
        super().__init__(env)
        self.session = env.get("REX_SESSION")

    @classmethod
    def present(cls, env):
        return env.get("REX_BLOCK") or None

    @property
    def scope(self):
        return ["-s", self.session] if self.session else []

    @staticmethod
    def _process(session, pane):
        scope = ["-s", session] if session else []
        try:
            return json.loads(run(["rex", "block", "call", *scope, "-b", pane, "process"]))
        except MuxError as e:
            if "not found" in str(e) and "command not found" not in str(e):
                return {}  # stale inherited block, or a terminal closed during lookup
            raise

    def pane_pid(self, pane):
        return (self._process(self.session, pane).get("child") or {}).get("pid")

    def _terminals(self):
        """Pids and working directories are meaningful only on the same host."""
        host = json.loads(run(["rex", "whoami", "--json"]))["host_id"]
        if not host:
            raise MuxError("Rex did not identify this host")
        for item in json.loads(run(["rex", "ls", "--json"]))["sessions"]:
            session = item["session_id"]
            listing = json.loads(run(["rex", "block", "ls", "-s", session, "--json"]))
            for b in listing["blocks"]:
                if (b.get("placement") == "placed" and b.get("host_id") == host
                        and b.get("creator_name") == "com.superlogical.terminal"):
                    block = b["block_id"]
                    yield session, block, self._process(session, block)

    def _binding(self):
        """A detached Codex thread can reuse its match while the same agent is running."""
        thread = self.env.get("CODEX_THREAD_ID")
        if not thread:
            return None
        import hashlib
        import tempfile
        key = json.dumps([self.env.get("REX_SERVER"), thread, os.getcwd()])
        digest = hashlib.sha256(key.encode()).hexdigest()
        return os.path.join(self.env.get("TMPDIR") or tempfile.gettempdir(),
                            "explain-in-pane", "thread-" + digest)

    @staticmethod
    def _remember(path, target):
        if not path or not target[2]:
            return
        import tempfile
        try:
            parent = os.path.dirname(path)
            os.makedirs(parent, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=parent, delete=False) as f:
                json.dump(target, f)
            os.replace(f.name, path)
        except OSError:
            pass  # optional, scan again on the next request

    @staticmethod
    def _matches(fg, agent):
        return (any(os.path.basename(fg.get(k) or "") == agent for k in ("argv0", "name"))
                and fg.get("cwd") and os.path.realpath(fg["cwd"]) == os.getcwd())

    def _bound_block(self, path, agent):
        if not path:
            return None
        try:
            with open(path) as f:
                session, block, pid = json.load(f)
        except (OSError, ValueError, TypeError):
            return None
        if not (isinstance(session, str) and session.startswith("session:") and
                isinstance(block, str) and block.startswith("block:") and isinstance(pid, int)):
            return None
        fg = self._process(session, block).get("foreground") or {}
        if fg.get("pid") == pid and self._matches(fg, agent):
            self.session = session
            return block
        return None

    def resolve_anchor(self, pane):
        """An agent's tool server can inherit a live Rex block from an unrelated tab."""
        session = self.env.get("EXPLAIN_PANE_REX_SESSION")
        block = self.env.get("EXPLAIN_PANE_REX_BLOCK")
        if session is not None or block is not None:
            if not ((session or "").startswith("session:") and (block or "").startswith("block:")):
                raise MuxError("set both EXPLAIN_PANE_REX_SESSION and EXPLAIN_PANE_REX_BLOCK "
                               "to full Rex ids")
            self.session = session
            return block

        if self.env.get("CODEX_THREAD_ID") or self.env.get("CODEX_SESSION_ID"):
            agent = "codex"
        elif self.env.get("CLAUDECODE") or self.env.get("CLAUDE_CODE_ENTRYPOINT"):
            agent = "claude"
        else:
            return pane  # ordinary shell invocation

        try:
            chain = ancestry(os.getpid())
            if self.pane_pid(pane) in chain:
                return pane

            # A detached tool server has no terminal in its ancestry. The selected
            # tab, whoami's inherited ids and a shell in the same directory can
            # all point to the wrong place. Require a unique foreground agent.
            binding = self._binding()
            bound = self._bound_block(binding, agent)
            if bound:
                return bound
            matches = []
            for session, block, proc in self._terminals():
                if (proc.get("child") or {}).get("pid") in chain:
                    self.session = session
                    return block
                fg = proc.get("foreground") or {}
                if self._matches(fg, agent):
                    matches.append((session, block, fg.get("pid")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise MuxError(f"cannot verify the Rex agent pane: {e}") from e
        if len(matches) != 1:
            raise MuxError(f"found {len(matches)} Rex panes running {agent} in {os.getcwd()}. "
                           "Set EXPLAIN_PANE_REX_SESSION and EXPLAIN_PANE_REX_BLOCK "
                           "to the intended agent's full ids")
        self._remember(binding, matches[0])
        self.session, block, _ = matches[0]
        return block

    def window_of(self, pane):
        try:
            out = run(["rex", "block", "inspect", *self.scope, pane, "--json"])
        except MuxError as e:
            if "not found" in str(e):
                return None
            raise
        return json.loads(out)["block"]["window_id"]

    def open(self, anchor, argv, label):
        out = run(["rex", "split", *self.scope, "-b", anchor, "--split=right", "--ratio", "50",
                   "--focus=false", "--label", label, "--json", "--", *argv])
        return json.loads(out)["block_ids"][0]

    def close(self, pane):
        try:
            run(["rex", "block", "close", *self.scope, pane])
        except MuxError:
            pass

    def send_keys(self, pane, text):
        run(["rex", "send", *self.scope, "-b", pane, text])

    def read(self, pane):
        return run(["rex", "capture", *self.scope, "-b", pane, "--trim"])


class Herdr(Mux):
    """herdr: a pane has a shell, which the viewer's command replaces with `exec`."""
    name = "herdr"

    @classmethod
    def present(cls, env):
        return env.get("HERDR_PANE_ID") if env.get("HERDR_ENV") == "1" else None

    def call(self, *args):
        out = run(["herdr", *args])
        try:
            return json.loads(out)["result"]
        except (ValueError, KeyError, TypeError):
            return None

    def pane_pid(self, pane):
        result = self.call("pane", "process-info", "--pane", pane) or {}
        return (result.get("process_info") or {}).get("shell_pid")

    def window_of(self, pane):
        try:
            return self.call("pane", "get", pane)["pane"]["tab_id"]
        except (MuxError, KeyError, TypeError):
            return None

    def open(self, anchor, argv, label):
        pane = self.call("pane", "split", anchor, "--direction", "right", "--ratio", "0.5",
                         "--no-focus")["pane"]["pane_id"]
        try:
            self.call("pane", "rename", pane, label)
        except MuxError:
            pass
        self.call("pane", "run", pane, "exec " + shlex.join(argv))
        return pane

    def close(self, pane):
        try:
            run(["herdr", "pane", "close", pane])
        except MuxError:
            pass

    def send_keys(self, pane, text):
        run(["herdr", "pane", "send-keys", pane, *text])

    def read(self, pane):
        return run(["herdr", "pane", "read", pane, "--source", "visible"])


class HerdrApp(Mux):
    """The Herdr desktop app: terminals run in herdr-core (`hc`), and the window (`herdr-app`)
    lays them out in panes. A pane id here is the terminal's address (t1x), as $HC_TERMINAL_ID
    gives it, because `hc` takes it and it stays the same while the window moves panes around;
    the window's own pane id is looked up when a window command needs it."""
    name = "herdr-app"

    @classmethod
    def present(cls, env):
        return env.get("HC_TERMINAL_ID") or None

    def where(self, terminal):
        """(app pane id, tab id) of `terminal`, or None when no pane shows it."""
        for space in json.loads(run(["herdr-app", "ls"])).get("spaces", []):
            for tab in space.get("tabs", []):
                for t in tab.get("terminals", []):
                    if t.get("terminal") == terminal:
                        return t.get("pane"), tab.get("id")
        return None

    def pane_pid(self, pane):
        try:
            return json.loads(run(["hc", "get", pane, "--json"])).get("pid")
        except ValueError:
            return None

    def window_of(self, pane):
        found = self.where(pane)
        return found[1] if found else None

    def do(self, command, **args):
        argv = ["herdr-app", "do", command]
        for key, value in args.items():
            argv += ["--" + key, value]
        out = run(argv)
        try:
            return json.loads(out)
        except ValueError:
            return {}

    def open(self, anchor, argv, label):
        found = self.where(anchor)
        if not found:
            raise MuxError(f"herdr-app: no pane shows terminal {anchor}")
        new = self.do("pane.split", direction="right", pane=found[0], argv=json.dumps(argv))
        try:
            self.do("pane.rename", pane=new.get("pane", ""), name=label)
        except MuxError:
            pass
        try:   # pane.split has no option to leave focus where it was: give it back
            self.do("pane.focus", pane=found[0])
        except MuxError:
            pass
        return new["terminal"]

    def close(self, pane):
        try:
            found = self.where(pane)
            if found:
                self.do("pane.close", pane=found[0])
        except MuxError:
            pass

    def send_keys(self, pane, text):
        run(["hc", "keys", pane, *text])

    def read(self, pane):
        return run(["hc", "read", pane])     # the screen only: --lines defaults to 0


REGISTRY = (Rex, Herdr, HerdrApp)


def names():
    return [m.name for m in REGISTRY]


def ancestry(pid):
    """`pid`, its parent, and so on up to the first process: a list of pids."""
    out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid="], capture_output=True,
                         text=True).stdout
    parent = dict(tuple(map(int, line.split())) for line in out.splitlines() if line.strip())
    chain = []
    while pid and pid not in chain:
        chain.append(pid)
        pid = parent.get(pid)
    return chain


def detect(env, registry=None, me=None):
    """(the multiplexer, the agent's pane id) for the shell `env` describes, or None outside any.
    `me` is the process to place, this one by default. MuxError when several multiplexers are
    present and none of them says it holds `me`."""
    found = [(cls(env), pane) for cls in (REGISTRY if registry is None else registry)
             for pane in [cls.present(env)] if pane]
    if len(found) < 2:
        return found[0] if found else None
    chain = ancestry(os.getpid() if me is None else me)
    depth = {}
    for i, (mux, pane) in enumerate(found):
        try:
            pid = mux.pane_pid(pane)
        except (MuxError, ValueError, AttributeError):
            continue
        if pid in chain:
            depth[i] = chain.index(pid)
    if not depth:
        raise MuxError(f"inside {' and '.join(m.name for m, _ in found)}, and none of them says "
                       "this process runs in its pane")
    return found[min(depth, key=depth.get)]


def main():
    try:
        found = detect(os.environ)
    except MuxError as e:
        print(e, file=sys.stderr)
        return 1
    if found:
        print(found[0].name)
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
