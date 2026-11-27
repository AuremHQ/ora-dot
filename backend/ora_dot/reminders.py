"""Natural-language reminders (v2 item 7.5).

"remind me tomorrow at 9" becomes a real scheduled task — the same
task the manual form creates, with the same one-time approval. This
module only PARSES words into a schedule; it never runs anything.

What it understands (English, plus a few Hinglish words Teji uses —
kal = tomorrow, aaj = today, baje = o'clock, subah = morning,
shaam = evening):
- "remind me tomorrow at 9" / "tomorrow at 9:30 pm" -> once, tomorrow
- "remind me to call Alex tomorrow at 9am" -> once, instruction "Call Alex"
- "every day at 7:30" / "every morning at 8" -> daily
- "every Monday at 9" -> weekly
- "every weekday at 8" -> cron, Mon-Fri
- "in 30 minutes" / "in 2 hours" -> once, now + delay
- "every hour" / "every 30 minutes" -> interval
- "next Friday at 3pm" / "Friday at 3pm" -> once, next Friday
- "remind me at 9" (no day) -> once, today at 9 if it is still ahead,
  otherwise tomorrow at 9

Times are the PC's LOCAL time — the user's time, not UTC. A reminder
for "9" must fire at the user's 9am, never 4am.

Returns None when the words do not name a time: the caller then
tells the user plainly what it did not understand, with examples,
instead of inventing a schedule.
"""

import re
from datetime import datetime, timedelta

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

REMINDER_EXAMPLES = [
    "remind me tomorrow at 9",
    "remind me to call Alex tomorrow at 9am",
    "every weekday at 8",
    "every Monday at 9",
    "in 30 minutes",
    "every day at 7:30",
]

# A time of day: "9", "9am", "9 pm", "9:30", "21:00", "9 baje".
_TIME_RE = r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[aA][mM]|[pP][mM])?\s*(?:baje)?"


def _parse_time(match: re.Match) -> tuple[int, int] | None:
    """One clock time from a regex match -> (hour, minute), 24-hour."""
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    ampm = (match.group("ampm") or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _find_time(text: str) -> tuple[tuple[int, int] | None, re.Match | None]:
    """The first clock time in the text, honouring subah/shaam."""
    m = re.search(_TIME_RE, text)
    if m is None:
        return None, None
    parsed = _parse_time(m)
    if parsed is None:
        return None, None
    hour, minute = parsed
    # "subah 9 baje" is morning, "shaam 5 baje" is evening — only when
    # no am/pm was given, so an explicit "9pm" always wins.
    if not m.group("ampm"):
        before = text[:m.start()].lower()
        if re.search(r"\b(shaam|sham|evening|raat)\b", before):
            if hour < 12:
                hour += 12
    return (hour, minute), m


def _thing(text: str, time_match: re.Match | None) -> str:
    """What the reminder is about: the words minus the time expression
    and the day words. "remind me to call Alex tomorrow at 9" ->
    "call Alex"."""
    rest = text
    if time_match is not None:
        rest = rest[:time_match.start()] + rest[time_match.end():]
    rest = re.sub(
        r"\b(tomorrow|today|kal|aaj|next|every|daily|weekday|weekdays"
        r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
        r"|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|morning|evening"
        r"|subah|shaam|sham|raat|at|in)\b", " ", rest, flags=re.IGNORECASE)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.")
    return rest


def _name_and_instruction(text: str, time_match: re.Match | None) -> tuple[str, str]:
    """Name + instruction for the task. The "to <thing>" part is the
    job; with no "to", the whole reminder is the job — at run time the
    agent's reply IS the reminder, and it waits as a draft (7.10)."""
    thing = _thing(text, time_match)
    # "remind me to call Alex ..." — keep only what follows "to".
    m = re.search(r"\bto\s+(.+)$", thing, flags=re.IGNORECASE)
    if m:
        thing = m.group(1).strip()
    thing = re.sub(r"^(remind me|remind us|please|set a reminder)\s*",
                   "", thing, flags=re.IGNORECASE).strip(" ,.")
    # Leftovers that are only schedule words ("day", "2 hours") say
    # nothing about the job — fall back to the whole sentence below.
    thing = re.sub(
        r"\b(day|days|daily|hour|hours|hr|hrs|minute|minutes|min|mins)\b",
        " ", thing, flags=re.IGNORECASE)
    thing = re.sub(r"\b\d+\b", " ", thing)
    thing = re.sub(r"\s+", " ", thing).strip(" ,.")
    if not thing:
        # No "to <thing>" — the reminder is the job itself. Keep the
        # original words minus the "remind me" opener, so the run's
        # reply still says what it is about ("tomorrow at 9").
        thing = re.sub(r"^(remind me|remind us|please|set a reminder)\s*",
                       "", text.strip(), flags=re.IGNORECASE).strip(" ,.")
    if not thing:
        thing = text.strip()
    short = thing[:40]
    return f"Reminder: {short}", f"Remind me: {thing}"


def _once(dt: datetime) -> dict:
    return {"schedule_kind": "once",
            "schedule_value": dt.isoformat()}


def _next_weekday(now: datetime, weekday: int, hour: int, minute: int,
                  strictly_after_today: bool = False) -> datetime:
    """The next date with this weekday at this time. Bare "Friday at
    3pm" means this Friday when it is still ahead, else next Friday.
    "next Friday" always means at least a day away."""
    days_ahead = (weekday - now.weekday()) % 7
    candidate = now.replace(hour=hour, minute=minute, second=0,
                            microsecond=0) + timedelta(days=days_ahead)
    if strictly_after_today and days_ahead == 0:
        candidate += timedelta(days=7)
    elif candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def parse_reminder(text: str, now: datetime | None = None) -> dict | None:
    """Parse plain words into a task definition, or None.

    Returns {name, instruction, schedule_kind, schedule_value,
    task_type} ready for scheduler.create_task. ``now`` is the PC's
    local time (aware); tests pass it in, the API passes "now".
    """
    if not text or not text.strip():
        return None
    now = now or datetime.now().astimezone()
    low = text.lower()

    # "in 30 minutes" / "in 2 hours" — a delay from now.
    m = re.search(r"\bin\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", low)
    if m:
        amount = int(m.group(1))
        unit = m.group(2)
        delta = (timedelta(hours=amount) if unit.startswith(("hour", "hr"))
                 else timedelta(minutes=amount))
        name, instruction = _name_and_instruction(text, None)
        out = _once(now + delta)
        out.update({"name": name, "instruction": instruction,
                    "task_type": "task"})
        return out

    # "every 30 minutes" / "every 2 hours" — a repeating interval.
    m = re.search(r"\bevery\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", low)
    if m:
        amount = int(m.group(1))
        minutes = amount * 60 if m.group(2).startswith(("hour", "hr")) else amount
        name, instruction = _name_and_instruction(text, None)
        return {"name": name, "instruction": instruction,
                "schedule_kind": "interval",
                "schedule_value": str(minutes), "task_type": "task"}
    if re.search(r"\bevery\s+hour\b", low):
        name, instruction = _name_and_instruction(text, None)
        return {"name": name, "instruction": instruction,
                "schedule_kind": "interval", "schedule_value": "60",
                "task_type": "task"}

    time, time_match = _find_time(text)
    if time is None:
        return None
    hour, minute = time

    # "every weekday at 8" — Monday to Friday.
    if re.search(r"\bevery\s+weekdays?\b", low):
        name, instruction = _name_and_instruction(text, time_match)
        return {"name": name, "instruction": instruction,
                "schedule_kind": "cron",
                "schedule_value": f"{minute} {hour} * * 1-5",
                "task_type": "task"}

    # "every Monday at 9" / "every day at 7:30" / "every morning at 8".
    m = re.search(
        r"\bevery\s+(monday|tuesday|wednesday|thursday|friday|saturday"
        r"|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b", low)
    if m:
        weekday = WEEKDAYS[m.group(1)]
        name, instruction = _name_and_instruction(text, time_match)
        return {"name": name, "instruction": instruction,
                "schedule_kind": "weekly",
                "schedule_value": f"{WEEKDAY_SHORT[weekday]} "
                                  f"{hour:02d}:{minute:02d}",
                "task_type": "task"}
    if re.search(r"\bevery\s+(day|morning|daily)\b", low):
        name, instruction = _name_and_instruction(text, time_match)
        return {"name": name, "instruction": instruction,
                "schedule_kind": "daily",
                "schedule_value": f"{hour:02d}:{minute:02d}",
                "task_type": "task"}

    name, instruction = _name_and_instruction(text, time_match)

    # "tomorrow at 9" / "kal subah 9 baje".
    if re.search(r"\b(tomorrow|kal)\b", low):
        day = now + timedelta(days=1)
        out = _once(day.replace(hour=hour, minute=minute, second=0,
                                microsecond=0))
        out.update({"name": name, "instruction": instruction,
                    "task_type": "task"})
        return out

    # "next Friday at 3pm" / "Friday at 3pm".
    m = re.search(
        r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday"
        r"|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b", low)
    if m:
        weekday = WEEKDAYS[m.group(2)]
        out = _once(_next_weekday(now, weekday, hour, minute,
                                  strictly_after_today=bool(m.group(1))))
        out.update({"name": name, "instruction": instruction,
                    "task_type": "task"})
        return out

    # "today at 9" / "aaj 9 baje" / just "at 9" — today when it is
    # still ahead, otherwise tomorrow at the same time.
    candidate = now.replace(hour=hour, minute=minute, second=0,
                            microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    out = _once(candidate)
    out.update({"name": name, "instruction": instruction,
                "task_type": "task"})
    return out
