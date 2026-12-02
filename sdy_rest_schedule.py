"""Fixed rest times from Smart Checksheet (topic checksheet/rest_schedule).

The server sends the running shift's rest windows; the Pi rests by its own clock, so a rest still starts
and ends on time when the network or the server is down. Receiving the same schedule twice is harmless.
"""

MAX_WINDOWS = 6


def empty_rest():
    return {"active": False, "start_ms": None, "end_ms": None}


def parse_schedule(data, line_code):
    """Check a checksheet/rest_schedule message; raise ValueError with a short reason."""
    if not isinstance(data, dict):
        raise ValueError("Rest schedule must be a JSON object.")
    if data.get("line_code") != line_code:
        raise ValueError("Rest schedule is for another line.")
    shift_id = str(data.get("shift_id") or "").strip()
    schedule_id = str(data.get("schedule_id") or "").strip()
    if not shift_id or not schedule_id:
        raise ValueError("Rest schedule needs shift_id and schedule_id.")
    raw = data.get("windows")
    if not isinstance(raw, list) or len(raw) > MAX_WINDOWS:
        raise ValueError("Rest schedule windows must be a short list.")
    windows = []
    for item in raw:
        try:
            start, end = int(item["start_ms"]), int(item["end_ms"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Each rest window needs start_ms and end_ms.")
        if end <= start:
            raise ValueError("A rest window must end after it starts.")
        windows.append([start, end])
    return {"shift_id": shift_id, "schedule_id": schedule_id, "windows": sorted(windows)}


def holds_schedule(schedule, shift_id):
    """True when this shift's rests come from the checksheet (manual Rest/Normal is then ignored)."""
    return bool(schedule) and shift_id != "NO PROD" and schedule.get("shift_id") == shift_id


def window_at(schedule, shift_id, now_ms):
    if not holds_schedule(schedule, shift_id):
        return None
    for start, end in schedule["windows"]:
        if start <= now_ms < end:
            return [start, end]
    return None


def rest_step(rest, schedule, shift_id, now_ms):
    """Return (new rest state, "start" | "end" | None) for this moment."""
    rest = dict(rest or empty_rest())
    window = window_at(schedule, shift_id, now_ms)
    if window and not rest["active"]:
        return {"active": True, "start_ms": window[0], "end_ms": window[1]}, "start"
    if rest["active"] and not window:
        return empty_rest(), "end"
    if rest["active"] and window[1] != rest["end_ms"]:
        rest["end_ms"] = window[1]
    return rest, None
