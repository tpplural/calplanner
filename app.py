from typing import Literal
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from secrets import compare_digest
import logging
import os
import sqlite3
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
DB = ROOT / "plan.sqlite"
TZ = ZoneInfo("Europe/Warsaw")
DAY = timedelta(days=1)
DAYS = "poniedziałek wtorek środa czwartek piątek sobota niedziela".split()
PASSWORD = os.environ["PLAN_PASSWORD"].encode()
URL = os.environ["ICAL_URL"]
if not PASSWORD or not URL.startswith("https://calendar.google.com/calendar/ical/"):
    raise RuntimeError("Check PLAN_PASSWORD and ICAL_URL")


def auth(credentials: HTTPBasicCredentials = Depends(HTTPBasic())):
    if credentials.username != "plan" or not compare_digest(credentials.password.encode(), PASSWORD):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


app = FastAPI(dependencies=[Depends(auth)], openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.method == "POST" and request.headers.get("x-plan") != "1":
        return Response(status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def choices():
    today = datetime.now(TZ).date()
    monday = today - today.weekday() * DAY
    return [monday + i * 7 * DAY for i in (-1, 1, 2, 3)]


def local(value, source_tz=TZ):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=source_tz)
        return value.astimezone(TZ)
    # DATE values have no timezone. Preserve their calendar day in the UI.
    return datetime.combine(value, time.min, TZ)


def feed_zone(calendar):
    name = calendar.get("X-WR-TIMEZONE")
    zones = calendar.walk("VTIMEZONE")
    if name:
        try:
            return ZoneInfo(str(name))
        except (ValueError, ZoneInfoNotFoundError):
            pass
    for zone in zones:
        if str(zone.get("TZID")) == str(name) or (not name and len(zones) == 1):
            try:
                return zone.to_tz()
            except (ValueError, KeyError):
                break
    return ZoneInfo("UTC")


def bounds(event, source_tz):
    raw = event["DTSTART"].dt
    timed = isinstance(raw, datetime)
    start = local(raw, source_tz)
    if "DTEND" in event:
        end = local(event["DTEND"].dt, source_tz)
    elif "DURATION" in event:
        base = start
        if timed:
            base = raw if raw.tzinfo else raw.replace(tzinfo=source_tz)
        end = local(base + event["DURATION"].dt)
    else:
        end = start if timed else start + DAY
    return start, end, timed


def overlaps(start, end, lower, upper):
    # DTEND is exclusive. A point event belongs to the day of its start.
    if start == end:
        return lower <= start < upper
    return start < upper and end > lower


def candidates(calendar, lower, upper, source_tz):
    from icalendar import Calendar

    events = calendar.walk("VEVENT")
    series = {str(e["UID"]) for e in events
              if any(field in e for field in ("RRULE", "RDATE", "RECURRENCE-ID"))}
    recurring = Calendar()
    for zone in calendar.walk("VTIMEZONE"):
        recurring.add_component(zone)
    for event in events:
        # Keep moved and cancelled instances with their master.
        if str(event["UID"]) in series:
            recurring.add_component(event)
        else:
            yield event
    if series:
        import recurring_ical_events
        # Include adjacent dates for floating times and DATEs in other zones.
        # The exact Warsaw window is enforced after expansion.
        yield from recurring_ical_events.of(recurring).between(
            lower.astimezone(source_tz) - DAY, upper.astimezone(source_tz) + DAY)


def week_events(calendar, monday):
    source_tz = feed_zone(calendar)
    lower, upper = local(monday), local(monday + 7 * DAY)
    for event in candidates(calendar, lower, upper, source_tz):
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        start, end, timed = bounds(event, source_tz)
        if not overlaps(start, end, lower, upper):
            continue
        instance = event["RECURRENCE-ID"].dt if "RECURRENCE-ID" in event else start
        identity = local(instance, source_tz).isoformat()
        key = sha256(f"{event['UID']}|{identity}".encode()).hexdigest()
        yield key, str(event.get("SUMMARY") or "Bez nazwy"), start, end, timed


def calendar_error(stage, exc):
    # Never include exception messages, response bodies or the private URL.
    reason = type(exc).__name__
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        reason = f"HTTP {exc.response.status_code}"
    if isinstance(exc, ModuleNotFoundError) and exc.name in ("icalendar", "recurring_ical_events"):
        reason = f"brak modułu {exc.name}"
    detail = f"iCal — {stage} ({reason})"
    logging.getLogger(__name__).error("%s", detail)
    return HTTPException(502, detail)


def download():
    """Fetch the entire feed. Week selection is strictly local."""
    try:
        response = requests.get(URL, timeout=30)
        response.raise_for_status()
        return response.content
    except requests.RequestException as exc:
        raise calendar_error("pobieranie", exc) from None


def expand(raw, monday):
    raw = raw.lstrip().removeprefix(b"\xef\xbb\xbf").lstrip()
    if not raw.startswith(b"BEGIN:VCALENDAR"):
        raise HTTPException(502, "iCal — odpowiedź nie zawiera kalendarza. Sprawdź adres iCal.")
    try:
        from icalendar import Calendar
        calendar = Calendar.from_ical(raw)
    except Exception as exc:
        raise calendar_error("odczyt kalendarza", exc) from None
    try:
        return list(week_events(calendar, monday))
    except Exception as exc:
        raise calendar_error("filtrowanie wydarzeń i powtórzeń", exc) from None


def connect():
    db = sqlite3.connect(DB)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("CREATE TABLE IF NOT EXISTS edits (id TEXT PRIMARY KEY, day TEXT, name TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS week_edits (
        monday TEXT, id TEXT, category TEXT, hidden INTEGER DEFAULT 0,
        PRIMARY KEY (monday, id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS local_times (
        id TEXT PRIMARY KEY REFERENCES edits(id) ON DELETE CASCADE,
        starts TEXT NOT NULL, ends TEXT)""")
    return db


def build_week(monday, events):
    week = {}
    with closing(connect()) as db:
        # Legacy removals have no week. A week-specific row takes precedence.
        hidden = {row[0] for row in db.execute("SELECT id FROM edits WHERE day IS NULL")}
        categories = {}
        for key, category, removed in db.execute(
                "SELECT id,category,hidden FROM week_edits WHERE monday=?", (monday.isoformat(),)):
            categories[key] = category
            if removed:
                hidden.add(key)
            else:
                hidden.discard(key)
        for i, label in enumerate(DAYS):
            day = monday + i * DAY
            items = []
            for key, name, start, end, timed in events:
                if key in hidden or not overlaps(start, end, local(day), local(day + DAY)):
                    continue
                clock = start.strftime("%H:%M") if timed and start.date() == day else ""
                items.append(dict(id=key, name=name, time=clock, source="google",
                                  start=start.isoformat(), end=end.isoformat(), all_day=not timed))
            for key, name, starts, ends in db.execute(
                    """SELECT edits.id,name,starts,ends FROM edits
                       LEFT JOIN local_times USING(id) WHERE day=?""", (day.isoformat(),)):
                item = dict(id=key, name=name, time=starts or "", source="local")
                if starts:
                    start = datetime.combine(day, time.fromisoformat(starts), TZ)
                    end = datetime.combine(day, time.fromisoformat(ends), TZ) if ends else start
                    item.update(start=start.isoformat(), end=end.isoformat(), all_day=False)
                items.append(item)
            for item in items:
                item["category"] = categories.get(item["id"])
            week[day.isoformat()] = dict(label=f"{label} {day:%d.%m}",
                                         events=sorted(items, key=lambda x: x["time"]))
    return week


@app.get("/")
def home():
    return FileResponse(ROOT / "index.html")


@app.get("/weeks")
def weeks():
    return [{"date": d, "label": f"{d:%d.%m.%Y} – {d+6*DAY:%d.%m.%Y}"} for d in choices()]


@app.get("/week")
def week(monday: date):
    if monday not in choices():
        raise HTTPException(400)
    return build_week(monday, expand(download(), monday))


CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


class Item(BaseModel):
    day: date
    name: str = Field(max_length=250)
    starts: str | None = Field(default=None, pattern=CLOCK)
    ends: str | None = Field(default=None, pattern=CLOCK)


@app.post("/add")
def add(item: Item):
    if not item.name.strip() or item.day - item.day.weekday()*DAY not in choices():
        raise HTTPException(400)
    if item.ends and (not item.starts or item.ends <= item.starts):
        raise HTTPException(422, "Koniec musi być później niż początek.")
    key = uuid.uuid4().hex
    with closing(connect()) as db, db:
        db.execute("INSERT INTO edits(id,day,name) VALUES (?,?,?)",
                   (key, item.day.isoformat(), item.name.strip()))
        if item.starts:
            db.execute("INSERT INTO local_times(id,starts,ends) VALUES (?,?,?)",
                       (key, item.starts, item.ends))


class WeekSelection(BaseModel):
    monday: date


class Category(WeekSelection):
    category: Literal["free", "paid", "closed"]


def selected_week(selection, key=None):
    if selection.monday not in choices():
        raise HTTPException(400)
    if key is not None and (len(key) not in (32, 64) or
                            any(c not in "0123456789abcdef" for c in key)):
        raise HTTPException(400)
    return selection.monday.isoformat()


@app.post("/category/{key}")
def categorize(key: str, selection: Category):
    monday = selected_week(selection, key)
    with closing(connect()) as db, db:
        db.execute("""INSERT INTO week_edits(monday,id,category) VALUES (?,?,?)
                      ON CONFLICT(monday,id) DO UPDATE SET category=excluded.category""",
                   (monday, key, selection.category))


@app.post("/remove/{key}")
def remove(key: str, selection: WeekSelection):
    monday = selected_week(selection, key)
    with closing(connect()) as db, db:
        if len(key) == 32:
            db.execute("DELETE FROM edits WHERE id=? AND day>=? AND day<?",
                       (key, monday, (selection.monday + 7 * DAY).isoformat()))
            db.execute("DELETE FROM week_edits WHERE monday=? AND id=?", (monday, key))
        else:
            db.execute("INSERT OR REPLACE INTO week_edits(monday,id,hidden) VALUES (?,?,1)",
                       (monday, key))


@app.post("/reset")
def reset(selection: WeekSelection):
    monday = selected_week(selection)
    # Fetch and fully expand first so a feed failure cannot discard the user's edits.
    events = expand(download(), selection.monday)
    with closing(connect()) as db, db:
        db.execute("DELETE FROM edits WHERE day>=? AND day<?",
                   (monday, (selection.monday + 7 * DAY).isoformat()))
        db.execute("DELETE FROM week_edits WHERE monday=?", (monday,))
        # Restore legacy deletions here without changing adjacent weeks.
        db.executemany("""INSERT OR IGNORE INTO week_edits(monday,id)
                          SELECT ?,id FROM edits WHERE day IS NULL AND id=?""",
                       ((monday, event[0]) for event in events))
    return build_week(selection.monday, events)
