"""One status of a session for the list: live, active (not settled), settled or snoozed (None: nobody knows).

Live comes from the session's own transcript, so it works for every app (terminal, VS Code, Desktop, T3 Code):
Claude Code appends to the file while it works. The other states come from T3 Code.

Archive is not a status. Claude Desktop's archive is a switch that hides a session from the list (the «+ archived»
box and the Desktop column say it), and a session archived in T3 is a closed one."""

LIVE_S = 120  # a transcript written within this many seconds belongs to a session that is working right now
SKEW_S = 5  # a file time this far ahead of our clock still counts as "just now"; further ahead is a broken clock


def combine(t3_state=None, idle_s=None):
    """(status, [sources]). Live wins over T3's own state (a settled T3 thread that someone resumed in a terminal is
    working); a T3 archive counts as settled, and the source names it."""
    if idle_s is not None and -SKEW_S <= idle_s < LIVE_S:
        return "live", ["session file"]
    if t3_state == "archived":
        return "settled", ["T3 Code (archived)"]
    if t3_state:
        return t3_state, ["T3 Code"]
    return None, []
