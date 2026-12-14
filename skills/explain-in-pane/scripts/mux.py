#!/usr/bin/env python3
"""The terminal multiplexers the explain pane can open in: Rex, herdr and the herdr desktop app.

show.py reaches a multiplexer only through a `Mux` in REGISTRY, the way it reaches a viewer only
through renderer.REGISTRY. A `Mux` answers seven questions, all about panes (Rex calls them blocks):

  present(env)                 The agent's own pane id when `env` says the agent runs inside this
                               multiplexer, else None. Reads `env` only and runs nothing.
  pane_pid(pane)               The pid of the process `pane` started (its shell), or None when the
                               multiplexer does not say. Asked only when more than one multiplexer
                               is present.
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

    @classmethod
    def present(cls, env):
        return env.get("REX_BLOCK") or None

    @property
    def scope(self):
        session = self.env.get("REX_SESSION")
        return ["-s", session] if session else []

    def pane_pid(self, pane):
        out = run(["rex", "block", "call", *self.scope, "-b", pane, "process"])
        return (json.loads(out).get("child") or {}).get("pid")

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
