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
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DB", Path(tmp)/"db"), patch.object(app, "download", return_value=b"feed"), patch.object(app, "expand", return_value=events):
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

    def test_week_edges(self):
        monday = app.local(date(2027, 1, 4))
        following = monday + 7 * app.DAY
        for start, end, expected in [
            (monday - app.DAY, monday, False),
            (monday - app.DAY, monday + app.DAY, True),
            (monday, monday, True),
            (following, following, False),
            (following, following + app.DAY, False),
        ]:
            self.assertEqual(app.overlaps(start, end, monday, following), expected)

    def test_download_errors_hide_url(self):
        response = app.requests.Response()
        response.url = app.URL
        response.status_code = 403
        with patch.object(app.requests, "get", return_value=response), self.assertLogs("app") as logs:
            with self.assertRaises(app.HTTPException) as error:
                app.download()
        self.assertEqual(error.exception.status_code, 502)
        self.assertIn("HTTP 403", logs.output[0])
        self.assertNotIn(app.URL, logs.output[0])

    def test_mixed_calendar(self):
        raw = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//PL
X-WR-TIMEZONE:America/New_York
BEGIN:VEVENT
UID:old
DTSTART:20270103T190000Z
DTEND:20270103T230000Z
END:VEVENT
BEGIN:VEVENT
UID:trip
SUMMARY:Trip
DTSTART;VALUE=DATE:20270102
DTEND;VALUE=DATE:20270106
END:VEVENT
BEGIN:VEVENT
UID:floating
SUMMARY:Floating
DTSTART:20270103T193000
DURATION:PT90M
END:VEVENT
BEGIN:VEVENT
UID:day
SUMMARY:Day
DTSTART;VALUE=DATE:20270110
END:VEVENT
BEGIN:VEVENT
UID:future
DTSTART:20270110T230000Z
END:VEVENT
BEGIN:VEVENT
UID:series
SUMMARY:Weekly
DTSTART:20260105T090000Z
DTEND:20260105T100000Z
RRULE:FREQ=WEEKLY
END:VEVENT
END:VCALENDAR
"""
        items = list(app.expand(raw, date(2027, 1, 4)))
        self.assertCountEqual([row[1] for row in items], ["Trip", "Floating", "Day", "Weekly"])
        by_name = {row[1]: row for row in items}
        self.assertEqual(by_name["Floating"][2].isoformat(), "2027-01-04T01:30:00+01:00")
        self.assertEqual(by_name["Floating"][3].hour, 3)
        self.assertEqual(by_name["Day"][3].date(), date(2027, 1, 11))
        self.assertEqual(by_name["Weekly"][2].date(), date(2027, 1, 4))

    def test_selected_week_never_sent_to_google(self):
        monday = date(2027, 1, 4)
        raw = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
        with (patch.object(app, "choices", return_value=[monday]),
              patch.object(app.requests, "get") as get,
              patch.object(app, "expand", return_value=[]) as expand,
              patch.object(app, "build_week", return_value={})):
            get.return_value.content = raw
            app.week(monday)
            get.assert_called_once_with(app.URL, timeout=30)
            get.return_value.raise_for_status.assert_called_once_with()
            expand.assert_called_once_with(raw, monday)

    def test_html_instead_of_calendar(self):
        with self.assertRaises(app.HTTPException) as error:
            app.expand(b"<html>login required</html>", date(2027, 1, 4))
        self.assertIn("iCal", error.exception.detail)
        self.assertNotIn("login", error.exception.detail)
