"""Stop hook loader for the goal graph (sessionbrowser/goals/hook.py).

Installed as ~/.claude/hooks/goals_stop.py and registered in ~/.claude/settings.json under hooks.Stop (async):
    "<uv python>/pythonw.exe" -I "C:/Users/<you>/.claude/hooks/goals_stop.py"
It lives outside the repo on purpose: when the repo is on a branch without the package, or a file of it is
half-edited, the hook writes one line to hook.log and exits 0 instead of failing after every turn of every session.
GOALS_REPO must name the folder of the session-browser checkout (set it in the hook command's environment);
GOALS_DIR overrides the goals folder.
"""
import os
import sys

REPO = os.environ.get("GOALS_REPO") or ""

try:
    if not REPO:
        raise RuntimeError("GOALS_REPO is not set")
    sys.path.append(REPO)  # after the standard library: a file in the repo root never shadows a stdlib module
    from sessionbrowser.goals.hook import main
except BaseException as e:
    try:
        import time
        root = os.environ.get("GOALS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "goals")
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, "hook.log"), "ab") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] loader: {type(e).__name__}: {e} "
                    f"(repo {REPO})\n".encode("utf-8", "replace"))
    except BaseException:
        pass
    sys.exit(0)

sys.exit(main())
