"""Tests for the terminal multiplexers show.py opens the explain pane in: python3 -m unittest tests.test_mux

Detection from the environment, the commands each multiplexer gets (a fake `rex` and `herdr` on
PATH record them), and show.py's side: when it opens, reuses and replaces the pane, and what
`--keys` and `--read` do. FakeMux is the smallest multiplexer, and a template for a new one.
"""
import atexit
import contextlib
import io
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "skills", "explain-in-pane", "scripts")
sys.path.insert(0, SCRIPTS)
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import mux as mx  # noqa: E402
import renderer as rd  # noqa: E402
import show  # noqa: E402

REX_ENV = {"REX_BLOCK": "block:b1", "REX_SESSION": "session:s1"}
HERDR_ENV = {"HERDR_ENV": "1", "HERDR_PANE_ID": "w1-2"}
HERDR_APP_ENV = {"HC_TERMINAL_ID": "t1"}


class Fake:
    """A stand-in for a multiplexer's command: an executable that appends its argv, as a JSON
    line, to `calls`, and answers with the next canned (stdout, status) in `replies` (the last
    one repeats). Put `Fake.path` in front of PATH to use it."""

    def __init__(self, test, command, replies):
        self.dir = tempfile.mkdtemp(prefix="explain-in-pane-fake-")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.calls_file = os.path.join(self.dir, "calls")
        replies_file = os.path.join(self.dir, "replies")
        with open(replies_file, "w") as f:
            json.dump([[out, status] for out, status in replies], f)
        script = os.path.join(self.dir, command)
        with open(script, "w") as f:
            f.write(f"#!{sys.executable}\n" + (
                "import json, sys\n"
                f"calls, replies = {self.calls_file!r}, json.load(open({replies_file!r}))\n"
                "with open(calls, 'a') as f:\n"
                "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "n = sum(1 for _ in open(calls))\n"
                "out, status = replies[min(n, len(replies)) - 1]\n"
                "sys.stdout.write(out)\n"
                "sys.exit(status)\n"))
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        patcher = mock.patch.dict(os.environ, PATH=self.dir + os.pathsep + os.environ["PATH"])
        patcher.start()
        test.addCleanup(patcher.stop)

    @property
    def calls(self):
        try:
            with open(self.calls_file) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []


class TestDetect(unittest.TestCase):
    def test_each_multiplexer_finds_the_agents_pane_in_its_variables(self):
        self.assertEqual(mx.Rex.present(REX_ENV), "block:b1")
        self.assertEqual(mx.Herdr.present(HERDR_ENV), "w1-2")

    def test_nothing_is_found_without_the_variables(self):
        self.assertIsNone(mx.detect({}))
        self.assertIsNone(mx.detect({"HERDR_PANE_ID": "w1-2"}), "herdr also needs HERDR_ENV=1")
        self.assertIsNone(mx.detect({"HERDR_ENV": "1"}), "and a pane")
        self.assertIsNone(mx.detect({"REX_SESSION": "session:s1"}), "Rex needs a block")

    def test_detect_returns_the_multiplexer_bound_to_the_environment(self):
        found = mx.detect(REX_ENV)
        self.assertIsInstance(found[0], mx.Rex)
        self.assertEqual(found[1], "block:b1")
        self.assertIsInstance(mx.detect(HERDR_ENV)[0], mx.Herdr)

    def test_with_one_present_it_is_that_one_and_no_command_runs(self):
        with mock.patch.object(mx, "run", side_effect=AssertionError("a command ran")), \
                mock.patch.object(mx, "ancestry", side_effect=AssertionError("ps ran")):
            self.assertEqual(mx.detect(REX_ENV)[0].name, "rex")
            self.assertEqual(mx.detect(HERDR_ENV)[0].name, "herdr")

    # Nested: this process (100) runs in Inner's pane, whose shell is 80. Inner itself runs in
    # Outer's pane, whose shell is 60, so the agent's environment has both sets of variables.
    CHAIN = [100, 95, 90, 80, 70, 60, 1]

    def nested(self, inner_pid=80, outer_pid=60):
        def kind(name, var, pid):
            def pane_pid(self, pane):
                if isinstance(pid, Exception):
                    raise pid
                return pid
            return type(name, (mx.Mux,), {"name": name.lower(), "pane_pid": pane_pid,
                                          "present": classmethod(lambda cls, env: env.get(var))})
        return kind("Inner", "INNER", inner_pid), kind("Outer", "OUTER", outer_pid)

    def detect(self, registry):
        with mock.patch.object(mx, "ancestry", return_value=self.CHAIN):
            return mx.detect({"INNER": "i1", "OUTER": "o1"}, registry)

    def test_nested_the_pane_nearest_the_agent_wins_whatever_the_order(self):
        inner, outer = self.nested()
        for registry in ((inner, outer), (outer, inner)):
            found = self.detect(registry)
            self.assertEqual((found[0].name, found[1]), ("inner", "i1"), registry)

    def test_a_multiplexer_that_cannot_say_is_left_out(self):
        for pid in (None, mx.MuxError("no server"), 12345):    # 12345: not an ancestor
            inner, outer = self.nested(inner_pid=pid)
            for registry in ((inner, outer), (outer, inner)):
                self.assertEqual(self.detect(registry)[0].name, "outer", (pid, registry))

    def test_when_none_can_say_it_raises_rather_than_guess(self):
        inner, outer = self.nested(inner_pid=None, outer_pid=mx.MuxError("no server"))
        with self.assertRaisesRegex(mx.MuxError, "inside inner and outer, and none of them says"):
            self.detect((inner, outer))

    def test_ancestry_runs_from_this_process_up(self):
        chain = mx.ancestry(os.getpid())
        self.assertEqual(chain[:2], [os.getpid(), os.getppid()])
        self.assertEqual(len(chain), len(set(chain)))

    def test_a_multiplexer_added_to_the_registry_is_detected(self):
        self.assertEqual(mx.detect({"FAKE": "p1"}, (mx.Rex, FakeMux))[0].name, "fake")

    def test_mux_py_prints_the_name_or_exits_1(self):
        import subprocess
        run = lambda env: subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "mux.py")],  # noqa: E731
                                         env=env, capture_output=True, text=True)
        r = run({"PATH": os.environ["PATH"], **REX_ENV})
        self.assertEqual((r.returncode, r.stdout), (0, "rex\n"))
        r = run({"PATH": os.environ["PATH"]})
        self.assertEqual((r.returncode, r.stdout), (1, ""))

    def test_mux_py_exits_1_when_it_cannot_tell_which_multiplexer_holds_it(self):
        import subprocess
        Fake(self, "rex", [("", 1)])
        Fake(self, "herdr", [("", 1)])
        r = subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "mux.py")],
                           env={"PATH": os.environ["PATH"], **REX_ENV, **HERDR_ENV},
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("inside rex and herdr", r.stderr)


class TestRex(unittest.TestCase):
    def rex(self, *replies, env=REX_ENV):
        fake = Fake(self, "rex", replies)
        return mx.Rex(env), fake

    def test_window_of_reads_the_blocks_window(self):
        m, fake = self.rex((json.dumps({"block": {"window_id": "window:w9"}}), 0))
        self.assertEqual(m.window_of("block:b2"), "window:w9")
        self.assertEqual(fake.calls, [["block", "inspect", "-s", "session:s1", "block:b2", "--json"]])

    def test_window_of_is_none_for_a_block_that_is_gone_and_an_error_otherwise(self):
        m = mx.Rex(REX_ENV)
        with mock.patch.object(mx, "run", side_effect=mx.MuxError('block target "b" not found')):
            self.assertIsNone(m.window_of("block:b2"))
        with mock.patch.object(mx, "run", side_effect=mx.MuxError("cannot connect to server")):
            with self.assertRaises(mx.MuxError):
                m.window_of("block:b2")

    def test_open_splits_right_without_focus_and_returns_the_new_block(self):
        m, fake = self.rex((json.dumps({"block_ids": ["block:new"]}), 0))
        self.assertEqual(m.open("block:b1", ["python3", "pane.py", "/g r", "cells"], "explain"),
                         "block:new")
        self.assertEqual(fake.calls, [["split", "-s", "session:s1", "-b", "block:b1", "--split=right",
                                       "--ratio", "50", "--focus=false", "--label", "explain",
                                       "--json", "--", "python3", "pane.py", "/g r", "cells"]])

    def test_keys_are_sent_as_exact_text_and_the_screen_is_read_trimmed(self):
        m, fake = self.rex(("", 0), ("the screen\n", 0))
        m.send_keys("block:b2", "G")
        self.assertEqual(m.read("block:b2"), "the screen\n")
        self.assertEqual(fake.calls, [["send", "-s", "session:s1", "-b", "block:b2", "G"],
                                      ["capture", "-s", "session:s1", "-b", "block:b2", "--trim"]])

    def test_pane_pid_is_the_blocks_child(self):
        reply = {"last_exit": None, "child": {"pid": 82625, "name": "login"},
                 "foreground": {"pid": 88466}, "ancestors": [{"pid": 82627}, {"pid": 82625}]}
        m, fake = self.rex((json.dumps(reply), 0))
        self.assertEqual(m.pane_pid("block:b1"), 82625)
        self.assertEqual(fake.calls, [["block", "call", "-s", "session:s1", "-b", "block:b1",
                                       "process"]])

    def test_close_never_raises(self):
        m, fake = self.rex(("", 3))
        m.close("block:b2")
        self.assertEqual(fake.calls, [["block", "close", "-s", "session:s1", "block:b2"]])

    def test_without_a_session_the_commands_are_not_scoped(self):
        m, fake = self.rex(("", 0), env={"REX_BLOCK": "block:b1"})
        m.send_keys("block:b2", "l")
        self.assertEqual(fake.calls, [["send", "-b", "block:b2", "l"]])

    def test_a_failing_command_names_itself_and_says_why(self):
        m, fake = self.rex(("", 1))
        with self.assertRaisesRegex(mx.MuxError, "^rex send: exit status 1$"):
            m.send_keys("block:b2", "l")
        with mock.patch("subprocess.run",
                        return_value=mock.Mock(returncode=3, stdout="", stderr="Error: gone\n")):
            with self.assertRaisesRegex(mx.MuxError, "^rex block inspect: Error: gone$"):
                m.window_of("block:b2")

    def test_a_missing_binary_is_a_mux_error(self):
        with mock.patch.dict(os.environ, PATH=""):
            with self.assertRaisesRegex(mx.MuxError, "rex: command not found"):
                mx.Rex(REX_ENV).send_keys("block:b2", "l")


class TestRexAnchor(unittest.TestCase):
    env = {**REX_ENV, "CODEX_THREAD_ID": "thread"}

    def setUp(self):
        chain = mock.patch.object(mx, "ancestry", return_value=[100, 80, 1])
        chain.start()
        self.addCleanup(chain.stop)

    def test_direct_agent_needs_only_its_inherited_block(self):
        for marker in ({"CODEX_THREAD_ID": "t"}, {"CLAUDECODE": "1"}):
            mux = mx.Rex({**REX_ENV, **marker})
            with mock.patch.object(mx, "run", return_value='{"child":{"pid":80}}') as run:
                self.assertEqual(mux.resolve_anchor("block:b1"), "block:b1")
                run.assert_called_once()

    def test_live_shell_in_project_does_not_steal_detached_agent_drawings(self):
        # Both sessions have the project open. The inherited block is a shell, and
        # even whoami returns its IDs. Only the second session runs the right agent.
        def rex(args):
            if args[1] == "whoami":
                return json.dumps(dict(host_id="local", session_id="session:s1", block_id="block:b1"))
            if args[1] == "ls":
                return json.dumps(dict(sessions=[dict(session_id=s) for s in ("session:s1", "session:s2")]))
            if args[1:3] == ["block", "ls"]:
                terminal = dict(placement="placed", host_id="local", creator_name="com.superlogical.terminal")
                names = ["b1", "other"] if args[4] == "session:s1" else ["b2", "claude"]
                blocks = [dict(terminal, block_id="block:" + name) for name in names]
                blocks.append(dict(terminal, block_id="remote", host_id="remote"))
                blocks.append(dict(terminal, block_id="gone", placement="detached"))
                return json.dumps(dict(blocks=blocks))
            if args[1:3] == ["block", "call"]:
                name = {"block:b1": "zsh", "block:b2": "codex", "block:other": "codex",
                        "block:claude": "claude"}[args[-2]]
                cwd = "/different" if args[-2] == "block:other" else os.getcwd()
                return json.dumps(dict(child=dict(pid=777), foreground=dict(argv0=name, cwd=cwd)))
            raise AssertionError(args)

        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(mx, "run", rex):
            mux, pane = show.where()
            self.assertEqual((mux.scope, pane), (["-s", "session:s2"], "block:b2"))
            self.assertTrue(show.gallery(mux, pane).endswith("/rex-block_b2"))
            self.assertEqual(os.environ["REX_SESSION"], "session:s1")

    def test_actual_process_ancestor_wins_over_directory_match(self):
        mux = mx.Rex(self.env)
        terminals = [("s1", "decoy", dict(foreground=dict(name="codex", cwd=os.getcwd()))),
                     ("s2", "actual", dict(child=dict(pid=80)))]
        with mock.patch.object(mux, "pane_pid", return_value=None), \
                mock.patch.object(mux, "_terminals", return_value=terminals):
            self.assertEqual(mux.resolve_anchor("stale"), "actual")
            self.assertEqual(mux.scope, ["-s", "s2"])

    def test_unknown_or_ambiguous_agent_stops_before_gallery_access(self):
        proc = dict(foreground=dict(name="codex", cwd=os.getcwd()))
        for candidates in ([], [("s1", "block:b1", proc), ("s2", "b2", proc)]):
            with mock.patch.dict(os.environ, self.env, clear=True), \
                    mock.patch.object(mx.Rex, "pane_pid", return_value=777), \
                    mock.patch.object(mx.Rex, "_terminals", return_value=candidates), \
                    mock.patch.object(show, "gallery", side_effect=AssertionError("touched gallery")), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                for args in (["--read"], ["--keys", "q"], ["-"]):
                    with mock.patch.object(sys, "stdin", io.StringIO("# Demo\n")):
                        self.assertEqual(show.main(args), 3)
                self.assertIn("EXPLAIN_PANE_REX_BLOCK", err.getvalue())

    def test_reuse_is_per_thread_and_requires_the_same_live_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(self.env, TMPDIR=tmp)
            fg = dict(pid=500, name="codex", cwd=os.getcwd())
            proc = dict(foreground=fg)
            match = ("session:s2", "block:b2", proc)
            with mock.patch.object(mx.Rex, "pane_pid", return_value=777), \
                    mock.patch.object(mx.Rex, "_terminals", return_value=[match]) as scan:
                self.assertEqual(mx.Rex(env).resolve_anchor("block:b1"), "block:b2")
                scan.return_value = []
                with mock.patch.object(mx.Rex, "_process", return_value=proc) as check:
                    mux = mx.Rex(env)
                    self.assertEqual(mux.resolve_anchor("block:b1"), "block:b2")
                    self.assertEqual(mux.session, "session:s2")
                    check.assert_called_once_with("session:s2", "block:b2")
                    self.assertEqual(scan.call_count, 1)
                    other = dict(env, CODEX_THREAD_ID="another-thread")
                    with self.assertRaises(mx.MuxError):
                        mx.Rex(other).resolve_anchor("block:b1")
                    for changed in (dict(pid=501), dict(name="zsh"), dict(cwd="/different")):
                        check.return_value = dict(foreground={**fg, **changed})
                        with self.assertRaises(mx.MuxError):
                            mx.Rex(env).resolve_anchor("block:b1")

    def test_stale_block_with_claude_in_another_tab(self):
        mux = mx.Rex({**REX_ENV, "CLAUDECODE": "1"})
        proc = dict(foreground=dict(name="2.1.345", argv0="claude", cwd=os.getcwd()))
        with mock.patch.object(mx, "run", side_effect=mx.MuxError("block not found")), \
                mock.patch.object(mux, "_terminals", return_value=[("session:s2", "block:b2", proc)]):
            self.assertEqual(mux.resolve_anchor("block:b1"), "block:b2")
            self.assertEqual(mux.session, "session:s2")

    def test_explicit_target_requires_both_ids(self):
        env = dict(self.env, EXPLAIN_PANE_REX_BLOCK="block:chosen")
        with self.assertRaises(mx.MuxError):
            mx.Rex(env).resolve_anchor("block:b1")
        mux = mx.Rex(dict(env, EXPLAIN_PANE_REX_SESSION="session:chosen"))
        self.assertEqual(mux.resolve_anchor("block:b1"), "block:chosen")
        self.assertEqual(mux.scope, ["-s", "session:chosen"])


class TestHerdr(unittest.TestCase):
    def herdr(self, *replies):
        fake = Fake(self, "herdr", [(json.dumps({"result": r}) if r is not None else "", s)
                                    for r, s in replies])
        return mx.Herdr(HERDR_ENV), fake

    def test_open_splits_names_the_pane_and_execs_the_command_in_it(self):
        m, fake = self.herdr(({"pane": {"pane_id": "w1-3"}}, 0), ({}, 0), ({}, 0))
        self.assertEqual(m.open("w1-2", ["python3", "pane.py", "/a b/g", "cells"], "explain"), "w1-3")
        calls = fake.calls
        self.assertEqual(calls[0], ["pane", "split", "w1-2", "--direction", "right", "--ratio", "0.5",
                                    "--no-focus"])
        self.assertEqual(calls[1], ["pane", "rename", "w1-3", "explain"])
        self.assertEqual(calls[2][:3], ["pane", "run", "w1-3"])
        self.assertEqual(shlex.split(calls[2][3]), ["exec", "python3", "pane.py", "/a b/g", "cells"])

    def test_window_of_is_the_tab_or_none_for_a_pane_that_is_gone(self):
        m, fake = self.herdr(({"pane": {"tab_id": "t1"}}, 0), (None, 1))
        self.assertEqual(m.window_of("w1-3"), "t1")
        self.assertIsNone(m.window_of("w1-3"))

    def test_pane_pid_is_the_panes_shell(self):
        m, fake = self.herdr(({"type": "pane_process_info", "process_info": {
            "pane_id": "w1-2", "shell_pid": 4242, "foreground_processes": [{"pid": 4300}]}}, 0),
            ({"type": "pane_process_info", "process_info": {"pane_id": "w1-2", "shell_pid": None}}, 0))
        self.assertEqual(m.pane_pid("w1-2"), 4242)
        self.assertIsNone(m.pane_pid("w1-2"))
        self.assertEqual(fake.calls[0], ["pane", "process-info", "--pane", "w1-2"])

    def test_keys_are_pressed_one_by_one_and_the_visible_screen_is_read(self):
        m, fake = self.herdr((None, 0), (None, 0))
        m.send_keys("w1-3", "gg")
        m.read("w1-3")
        self.assertEqual(fake.calls, [["pane", "send-keys", "w1-3", "g", "g"],
                                      ["pane", "read", "w1-3", "--source", "visible"]])


class TestHerdrApp(unittest.TestCase):
    # What `herdr-app ls` prints: terminal t1 (the agent) and t2 in tab tb1, in panes p1 and p2.
    LS = json.dumps({"spaces": [{"id": "sp1", "tabs": [{"id": "tb1", "terminals": [
        {"terminal": "t1", "pane": "p1"}, {"terminal": "t2", "pane": "p2"}]}]}]})

    def app(self, *replies):
        """The multiplexer with a fake `herdr-app` that answers `ls` first, then `replies`."""
        return mx.HerdrApp(HERDR_APP_ENV), Fake(self, "herdr-app", [(self.LS, 0), *replies])

    def test_it_is_found_from_the_desktop_apps_terminal_variable(self):
        self.assertEqual(mx.HerdrApp.present(HERDR_APP_ENV), "t1")
        self.assertIsNone(mx.HerdrApp.present({}))
        self.assertIsInstance(mx.detect(HERDR_APP_ENV)[0], mx.HerdrApp)

    def test_open_splits_the_agents_pane_names_it_and_gives_focus_back(self):
        m, fake = self.app((json.dumps({"pane": "p3", "terminal": "t3"}), 0), ("{}", 0), ("{}", 0))
        self.assertEqual(m.open("t1", ["python3", "pane.py", "/a b/g"], "explain"), "t3")
        calls = fake.calls
        self.assertEqual(calls[0], ["ls"])
        self.assertEqual(calls[1][:6], ["do", "pane.split", "--direction", "right", "--pane", "p1"])
        self.assertEqual(json.loads(calls[1][7]), ["python3", "pane.py", "/a b/g"])
        self.assertEqual(calls[2], ["do", "pane.rename", "--pane", "p3", "--name", "explain"])
        self.assertEqual(calls[3], ["do", "pane.focus", "--pane", "p1"])

    def test_open_fails_when_no_pane_shows_the_agent(self):
        m, fake = self.app()
        with self.assertRaisesRegex(mx.MuxError, "no pane shows terminal t9"):
            m.open("t9", ["true"], "explain")

    def test_window_of_is_the_tab_or_none_for_a_terminal_without_a_pane(self):
        m, fake = self.app()
        self.assertEqual(m.window_of("t2"), "tb1")
        self.assertIsNone(m.window_of("t9"))

    def test_close_closes_the_terminals_pane_and_never_raises(self):
        m, fake = self.app(("", 0))
        m.close("t2")
        self.assertEqual(fake.calls[1], ["do", "pane.close", "--pane", "p2"])
        m, fake = self.app(("", 1))
        m.close("t2")

    def test_keys_reading_and_the_pid_go_through_hc(self):
        m = mx.HerdrApp(HERDR_APP_ENV)
        fake = Fake(self, "hc", [("", 0), ("screen", 0), (json.dumps({"pid": 4242}), 0)])
        m.send_keys("t2", "gg")
        self.assertEqual(m.read("t2"), "screen")
        self.assertEqual(m.pane_pid("t1"), 4242)
        self.assertEqual(fake.calls, [["keys", "t2", "g", "g"], ["read", "t2"],
                                      ["get", "t1", "--json"]])

    def test_herdr_inside_the_desktop_app_is_herdr(self):
        # The herdr TUI in a desktop-app terminal: both sets of variables, herdr's pane is nearer.
        Fake(self, "herdr", [(json.dumps({"result": {"process_info": {"shell_pid": 80}}}), 0)])
        Fake(self, "hc", [(json.dumps({"pid": 60}), 0)])
        with mock.patch.object(mx, "ancestry", return_value=[100, 80, 70, 60, 1]):
            self.assertEqual(mx.detect({**HERDR_ENV, **HERDR_APP_ENV})[0].name, "herdr")


class FakeMux(mx.Mux):
    """The smallest multiplexer: panes are numbered, and `window` says where each one is. A pane
    that is not in it is gone."""
    name = "fake"
    opened = []         # (anchor, argv, label) of every open
    window = {}         # pane -> window; a pane that is not in it is gone
    keys = []
    closed = []

    @classmethod
    def present(cls, env):
        return env.get("FAKE") or None

    def window_of(self, pane):
        return self.window.get(pane)

    def open(self, anchor, argv, label):
        pane = f"p{len(self.opened) + 2}"
        self.opened.append((anchor, argv, label))
        self.window[pane] = self.window[anchor]
        open(os.path.join(argv[2], "focus")).close()   # the viewer reads it as it starts
        return pane

    def close(self, pane):
        self.closed.append(pane)
        self.window.pop(pane, None)

    def send_keys(self, pane, text):
        self.keys.append((pane, text))

    def read(self, pane):
        return f"screen of {pane}\n"


class Viewer(threading.Thread):
    """Answers the page requests of show.py as a viewer does: `shown` for each new `focus`, and
    `renderer` once a `switch-to` is there."""

    def __init__(self, gallery):
        super().__init__(daemon=True)
        self.gallery, self.stop, self.last = gallery, threading.Event(), None

    def read(self, name):
        try:
            with open(os.path.join(self.gallery, name)) as f:
                return f.read().split()
        except FileNotFoundError:
            return None

    def run(self):
        while not self.stop.wait(0.01):
            focus, to = self.read("focus"), self.read("switch-to")
            if to:
                show.write(os.path.join(self.gallery, "renderer"), to[0] + "\n")
            if focus and focus[1] != self.last:
                self.last = focus[1]
                show.write(os.path.join(self.gallery, "shown"), f"{focus[1]} ok\n")


class TestShow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = mock.patch.dict(os.environ, TMPDIR=tmp, FAKE="p1")
        env.start()
        self.addCleanup(env.stop)
        for attr, empty in (("opened", []), ("keys", []), ("closed", []), ("window", {"p1": "w1"})):
            patch = mock.patch.object(FakeMux, attr, empty)
            patch.start()
            self.addCleanup(patch.stop)
        self.mux = FakeMux(os.environ)
        self.gallery = show.gallery(self.mux, "p1")
        os.makedirs(self.gallery)
        viewer = Viewer(self.gallery)
        viewer.start()
        self.addCleanup(viewer.stop.set)
        self.alive = False
        alive = mock.patch.object(show, "pane_alive", lambda g: self.alive)
        alive.start()
        self.addCleanup(alive.stop)
        registry = mock.patch.object(mx, "REGISTRY", (FakeMux,))
        registry.start()
        self.addCleanup(registry.stop)

    def page(self, title="One"):
        return show.collect([], f"# {title}\n\ntext\n")

    def call(self, title="One"):
        return show.show(self.page(title), "cells", self.mux, "p1")

    def test_the_gallery_is_per_multiplexer_and_agent_pane(self):
        self.assertTrue(self.gallery.endswith(os.path.join("explain-in-pane", "fake-p1")))
        self.assertNotEqual(show.gallery(mx.Rex({}), "block:b1"), show.gallery(mx.Herdr({}), "block:b1"))
        self.assertEqual(os.path.basename(show.gallery(mx.Rex({}), "block:01a/b")), "rex-block_01a_b")

    def test_with_no_pane_it_opens_one_beside_the_agent_running_pane_py_on_the_gallery(self):
        self.assertEqual(self.call(), 0)
        (anchor, argv, label), = FakeMux.opened
        self.assertEqual((anchor, label), ("p1", "explain"))
        self.assertEqual(argv, rd.pane_argv("cells", self.gallery))
        self.assertEqual(show.remembered(self.gallery), "p2")
        self.assertEqual(os.listdir(self.gallery).count("one.md"), 1)

    def test_the_page_request_is_written_before_the_pane_opens(self):
        # FakeMux.open opens `focus`, as a viewer does when it starts: a missing file raises.
        self.assertEqual(self.call(), 0)

    def test_a_viewer_that_is_running_is_reused(self):
        self.call()
        self.alive = True
        self.assertEqual(self.call("Two"), 0)
        self.assertEqual(len(FakeMux.opened), 1)
        self.assertEqual(FakeMux.closed, [])
        with open(os.path.join(self.gallery, "order")) as f:
            self.assertEqual(f.read().split(), ["one.md", "two.md"])

    def test_repeated_markdown_keeps_page_and_order_but_renews_focus(self):
        self.call()
        self.alive = True
        def files():
            return [os.stat(os.path.join(self.gallery, name)).st_ino
                    for name in ("order", "one.md", "focus")]

        before = files()
        self.assertEqual(self.call(), 0)
        after = files()
        self.assertEqual(before[:2], after[:2])
        self.assertNotEqual(before[2], after[2])
        revised = show.collect([], "# One\nUpdated\n")
        self.assertEqual(show.show(revised, "cells", self.mux, "p1"), 0)
        with open(os.path.join(self.gallery, "one.md")) as f:
            self.assertIn("Updated", f.read())

    def test_the_pages_of_a_closed_pane_are_forgotten(self):
        self.call()
        FakeMux.window.pop("p2")              # the user pressed q
        self.assertEqual(self.call("Two"), 0)
        self.assertEqual(len(FakeMux.opened), 2)
        with open(os.path.join(self.gallery, "order")) as f:
            self.assertEqual(f.read().split(), ["two.md"])

    def test_a_pane_that_is_open_but_not_running_the_viewer_is_closed_and_replaced(self):
        self.call()
        self.assertEqual(self.call("Two"), 0)  # p2 is in the window, but alive is False
        self.assertEqual(FakeMux.closed, ["p2"])
        self.assertEqual(show.remembered(self.gallery), "p3")

    def test_a_pane_in_another_window_is_not_the_explain_pane(self):
        self.call()
        self.alive = True
        FakeMux.window["p2"] = "w2"
        self.assertEqual(self.call("Two"), 0)
        self.assertEqual(len(FakeMux.opened), 2)

    def test_asking_for_another_renderer_presses_r_in_the_open_pane(self):
        self.call()
        self.alive = True
        with open(os.path.join(self.gallery, "renderer"), "w") as f:
            f.write("cells\n")
        self.assertEqual(show.show(self.page("Two"), "pixel", self.mux, "p1", switch=True), 0)
        self.assertEqual(FakeMux.keys, [("p2", "r")])

    def drive(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = show.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_keys_and_read_go_to_the_open_pane(self):
        self.call()
        self.assertEqual(self.drive("--keys", "l"), (0, "", ""))
        self.assertEqual(FakeMux.keys, [("p2", "l")])
        self.assertEqual(self.drive("--read"), (0, "screen of p2\n", ""))

    def test_keys_and_read_refuse_a_viewer_in_another_tab(self):
        self.call()
        FakeMux.window["p2"] = "elsewhere"
        for args in (("--keys", "q"), ("--read",)):
            self.assertEqual(self.drive(*args)[0], 4)
        self.assertEqual(FakeMux.keys, [])

    def test_keys_and_read_say_so_when_no_pane_is_open(self):
        for argv in (("--keys", "l"), ("--read",)):
            code, out, err = self.drive(*argv)
            self.assertEqual((code, out), (4, ""))
            self.assertIn("no explain pane is open", err)
        self.call()
        FakeMux.window.pop("p2")
        self.assertEqual(self.drive("--read")[0], 4)

    def test_keys_and_read_stand_alone(self):
        for argv in (("--keys",), ("--keys", "l", "--read"), ("--read", "--plain"),
                     ("--keys", "l", "x.md"), ("--read", "--renderer", "cells")):
            self.assertEqual(self.drive(*argv)[0], 2, argv)

    def test_outside_a_multiplexer_it_exits_3_and_names_the_supported_ones(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("FAKE")
            for argv in (("--read",), ("--keys", "l"), ("-",)):
                with mock.patch("sys.stdin", io.StringIO("# T\n\ntext\n")):
                    code, out, err = self.drive(*argv)
                self.assertEqual(code, 3, argv)
                self.assertIn("not inside a terminal multiplexer (fake)", err)

    def test_when_it_cannot_tell_which_multiplexer_it_exits_3_and_says_so(self):
        with mock.patch.object(mx, "detect", side_effect=mx.MuxError("inside rex and herdr, and none")):
            for argv in (("--read",), ("-",)):
                with mock.patch("sys.stdin", io.StringIO("# T\n\ntext\n")):
                    code, out, err = self.drive(*argv)
                self.assertEqual(code, 3, argv)
                self.assertIn("inside rex and herdr", err)
        self.assertEqual(FakeMux.opened, [])

    def test_a_failing_multiplexer_command_exits_7_with_its_message(self):
        with mock.patch.object(FakeMux, "open", side_effect=mx.MuxError("boom")):
            with mock.patch("sys.stdin", io.StringIO("# T\n\ntext\n")):
                code, out, err = self.drive("-")
        self.assertEqual((code, err), (7, "boom\n"))


if __name__ == "__main__":
    unittest.main()
