import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from datetime import date
os.environ.update(PLAN_PASSWORD="test", ICAL_URL="https://calendar.google.com/calendar/ical/example")
import app
from fastapi.testclient import TestClient


class Tests(unittest.TestCase):
    def test_api(self):
        client = TestClient(app.app)
        self.assertEqual(client.get("/").status_code, 401)
        client.auth = ("plan", "test")
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(len(client.get("/weeks").json()), 4)
        monday = app.choices()[1]
        day = monday.isoformat()
        start = app.local(monday)
        events = [("a"*64, "Weekend", start-app.DAY, start+2*app.DAY, False),
                  ("b"*64, "Meeting", start, start, True)]
        url = "/week?monday="+day
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DB", Path(tmp)/"db"), patch.object(app, "download", return_value=events):
            data = client.get(url).json()
            self.assertEqual([len(x["events"]) for x in data.values()], [2,1,0,0,0,0,0])
            self.assertEqual(client.post("/remove/"+"a"*64).status_code, 403)
            client.headers["x-plan"]="1"
            client.post("/remove/"+"a"*64)
            client.post("/add",json={"day":day,"name":"Próba"})
            items=client.get(url).json()[day]["events"]
            self.assertEqual([x["name"] for x in items], ["Próba","Meeting"])
            client.post("/remove/"+items[0]["id"])
            self.assertEqual(len(client.get(url).json()[day]["events"]),1)

    def test_recurrence(self):
        raw = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//PL
BEGIN:VEVENT
UID:test
DTSTAMP:20251201T000000Z
DTSTART:20260104T090000Z
DTEND:20260104T100000Z
RRULE:FREQ=DAILY;COUNT=10
EXDATE:20260106T090000Z
SUMMARY:Test
END:VEVENT
END:VCALENDAR
"""
        items=list(app.expand(raw,date(2026,1,5)))
        self.assertEqual(sorted(x[2].day for x in items), [5,7,8,9,10,11])
        self.assertEqual(len({x[0] for x in items}),6)
