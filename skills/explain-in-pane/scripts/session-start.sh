#!/bin/sh
# Session-start hook: inside a terminal multiplexer (Rex, herdr), tell the agent it can draw
# explanations in a side pane. Wire it to whatever your harness runs at session start and adds to
# the agent's context. Prints nothing outside one, so the explain-in-pane skill is not used where
# it cannot draw. mux.py says which multiplexer this is: see its REGISTRY for the supported ones.
mux=$(python3 -B "$(dirname "$0")/mux.py" 2>/dev/null) && [ -n "$mux" ] || exit 0
cat <<MSG
This session runs inside $mux, so the explain-in-pane skill can draw in a pane beside this one. Use it on your own, without being asked, when an answer explains something with several moving parts: a flow between components, a sequence of calls, quantities against a limit, a before and after, or a comparison of options. Load the skill, draw the explanation, and keep the text reply to 2 or 3 sentences. Answer in text only for short answers, code changes and status updates.
MSG
