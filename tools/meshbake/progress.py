"""Machine-readable progress for tools/meshbake/bake_ui.py.

With MESHBAKE_PROGRESS set, stages print
    @S text                 a new sub-step within the stage
    @P done total [text]    progress through the current sub-step
on stdout (rate-limited to ~5 lines a second, final line always). Without it
these do nothing, so the tools print as before.
"""
import os
import time

ON = bool(os.environ.get("MESHBAKE_PROGRESS"))
_last = 0.0


def step(text):
    if ON:
        print("@S " + text, flush=True)


def report(done, total, text=""):
    global _last
    if not ON:
        return
    now = time.monotonic()
    if done < total and now - _last < 0.2:
        return
    _last = now
    print("@P %d %d %s" % (done, total, text), flush=True)
