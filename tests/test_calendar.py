"""The calendar reads several secret iCal links, keeps going when one fails, and places each event on the right days (made-up events only)."""
import contextlib, datetime as dt, io, os, tempfile, unittest
from urllib.error import HTTPError, URLError

import harness
from harness import load_bot

D = dt.date


def vcal(*events, extra=""):
    return "BEGIN:VCALENDAR\nVERSION:2.0\n" + "".join(f"BEGIN:VEVENT\n{e}\nEND:VEVENT\n" for e in events) + extra + "END:VCALENDAR\n"


WORK = vcal("UID:w1\nDTSTART:20261103T090000\nDTEND:20261103T100000\nSUMMARY:Standup with Alex")
HOME = vcal("UID:h1\nDTSTART:20261103T180000\nDTEND:20261103T190000\nSUMMARY:Testville yoga")
CLUB = vcal("UID:c1\nDTSTART:20261104T120000\nDTEND:20261104T130000\nSUMMARY:Chess club")


class Calendar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = load_bot()
        import modules.calendar as m
        cls.m = m

    def setUp(self):
        self.m.ics_text.clear(); self.m.events_for.clear()
        self.addCleanup(self.m.ics_text.clear); self.addCleanup(self.m.events_for.clear)

    def patch(self, mod, **attrs):
        for k, v in attrs.items():
            self.addCleanup(setattr, mod, k, getattr(mod, k))
            setattr(mod, k, v)

    def links(self, text, feeds=None):
        """Write a secret file with these lines; feeds maps each link to its text, or to an exception it raises."""
        fd, path = tempfile.mkstemp(prefix="hl-ical-")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        def fake_http(url, *a, **k):
            got = (feeds or {})[url]
            if isinstance(got, Exception):
                raise got
            return got
        self.patch(self.m, ICS_FILE=path, http=fake_http)

    def feed(self, text):
        self.patch(self.m, ics_text=lambda: [(1, text)])

    def titles(self, day):
        return [e["title"] for e in self.m.events_for((day,))[day]]

    # ---------------------------------------------------------------- the secret file
    def test_one_link_per_line_skipping_blanks_and_comments(self):
        self.links("# work\nhttps://cal.example.com/a\n\n   \n# home, below\nwebcal://cal.example.com/b\nWEBCALS://cal.example.com/c\n")
        self.assertEqual(self.m.ics_links(), [(2, "https://cal.example.com/a"), (6, "https://cal.example.com/b"), (7, "https://cal.example.com/c")])

    def test_a_single_link_still_works(self):
        self.links("https://cal.example.com/only\n", {"https://cal.example.com/only": WORK})
        self.assertTrue(self.m.has_calendar())
        self.assertEqual(self.titles(D(2026, 11, 3)), ["Standup with Alex"])

    def test_an_empty_or_missing_file_means_no_calendar(self):
        self.links("\n# nothing yet\n")
        self.assertFalse(self.m.has_calendar())
        self.patch(self.m, ICS_FILE="/nonexistent/ical.secret.txt")
        self.assertFalse(self.m.has_calendar())

    # ---------------------------------------------------------------- several feeds
    def test_every_feed_is_read_and_joined(self):
        self.links("https://cal.example.com/w\nhttps://cal.example.com/h\nhttps://cal.example.com/c\n",
                   {"https://cal.example.com/w": WORK, "https://cal.example.com/h": HOME, "https://cal.example.com/c": CLUB})
        self.assertEqual(self.titles(D(2026, 11, 3)), ["Standup with Alex", "Testville yoga"])
        self.assertEqual(self.titles(D(2026, 11, 4)), ["Chess club"])

    def test_one_failing_feed_keeps_the_others_and_logs_its_line_not_its_link(self):
        self.links("https://cal.example.com/w\n\nhttps://secret.example.com/token-123\nhttps://cal.example.com/c\n",
                   {"https://cal.example.com/w": WORK, "https://secret.example.com/token-123": HTTPError("https://secret.example.com/token-123", 404, "Not Found", {}, None),
                    "https://cal.example.com/c": CLUB})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.titles(D(2026, 11, 3)), ["Standup with Alex"])
        self.assertIn("line 3", out.getvalue())
        self.assertIn("HTTP 404", out.getvalue())
        self.assertNotIn("secret.example.com", out.getvalue())
        self.assertNotIn("token-123", out.getvalue())
        self.assertFalse(self.m.calendar_down())

    def test_the_same_uid_in_two_feeds_does_not_cross_over(self):
        weekly = vcal("UID:same\nDTSTART:20261102T080000\nDTEND:20261102T090000\nRRULE:FREQ=DAILY\nSUMMARY:Walk",
                      "UID:same\nRECURRENCE-ID:20261103T080000\nDTSTART:20261103T110000\nDTEND:20261103T120000\nSUMMARY:Walk (moved)")
        other = vcal("UID:same\nDTSTART:20261102T200000\nDTEND:20261102T210000\nRRULE:FREQ=DAILY\nSUMMARY:Read")
        self.patch(self.m, ics_text=lambda: [(1, weekly), (2, other)])
        self.assertEqual(self.titles(D(2026, 11, 3)), ["Walk (moved)", "Read"])

    def test_every_feed_failing_says_so_on_cal_and_tomorrow(self):
        self.links("https://cal.example.com/w\nhttps://cal.example.com/h\n",
                   {"https://cal.example.com/w": URLError("refused"), "https://cal.example.com/h": TimeoutError("timed out")})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(self.m.calendar_down())
        import modules.day as day
        sent = []
        self.patch(day, send=lambda text, *a, **k: sent.append(text), typing=lambda: None, flights=lambda n: [],
                   location=lambda *a: {"city": "Testville"}, weather_lines=lambda loc: ["Sunny"], tomorrow_weather=lambda: ({"city": "Testville"}, ""))
        with contextlib.redirect_stdout(io.StringIO()):
            day.my_day(); day.evening()
        self.assertEqual(len(sent), 2)
        for text in sent:
            self.assertIn("can't be reached", text)
            self.assertNotIn("Nothing scheduled", text)
            self.assertNotIn("Sleep in", text)

    def test_caches_still_clear(self):
        self.m.ics_text.clear(); self.m.events_for.clear()  # core/landing_api.py and the bot's fresh_data call these

    # ---------------------------------------------------------------- one event is one block
    def test_an_event_stops_at_its_end(self):
        trailing = ("BEGIN:VTODO\nUID:t1\nDTSTART:20261101T090000\nRRULE:FREQ=DAILY\nSTATUS:CANCELLED\nSUMMARY:Todo\nEND:VTODO\n"
                    "BEGIN:VTIMEZONE\nTZID:Testville\nBEGIN:STANDARD\nDTSTART:19701025T030000\nRRULE:FREQ=YEARLY\nEND:STANDARD\nEND:VTIMEZONE\n")
        self.feed(vcal("UID:e1\nDTSTART:20261103T150000\nDTEND:20261103T160000\nSUMMARY:Dentist", extra=trailing))
        self.assertEqual(self.titles(D(2026, 11, 3)), ["Dentist"])  # not cancelled by the to-do's STATUS
        self.assertEqual(self.titles(D(2026, 11, 4)), [])           # not repeated by the to-do's or the zone's RRULE

    # ---------------------------------------------------------------- which days an event is on
    def test_a_late_event_past_midnight_shows_only_on_its_start_day(self):
        self.feed(vcal("UID:n1\nDTSTART:20261103T223000\nDTEND:20261104T013000\nSUMMARY:Night out"))
        self.assertEqual(self.titles(D(2026, 11, 3)), ["Night out"])
        self.assertEqual(self.titles(D(2026, 11, 4)), [])

    def test_a_long_timed_event_shows_on_every_day(self):
        self.feed(vcal("UID:l1\nDTSTART:20261103T100000\nDTEND:20261105T120000\nSUMMARY:Conference"))
        for d, want in ((2, []), (3, ["Conference"]), (4, ["Conference"]), (5, ["Conference"]), (6, [])):
            self.assertEqual(self.titles(D(2026, 11, d)), want, d)

    def test_a_multi_day_all_day_event_still_shows_on_each_day(self):
        self.feed(vcal("UID:a1\nDTSTART;VALUE=DATE:20261103\nDTEND;VALUE=DATE:20261105\nSUMMARY:Alex visiting"))
        self.assertEqual([bool(self.titles(D(2026, 11, d))) for d in (2, 3, 4, 5)], [False, True, True, False])

    # ---------------------------------------------------------------- repeat rules
    def test_count_stops_a_repeat(self):
        self.feed(vcal("UID:r1\nDTSTART:20261102T070000\nDTEND:20261102T080000\nRRULE:FREQ=DAILY;COUNT=3\nSUMMARY:Run"))
        self.assertEqual([bool(self.titles(D(2026, 11, d))) for d in (1, 2, 3, 4, 5)], [False, True, True, True, False])

    def test_count_includes_skipped_days(self):
        self.feed(vcal("UID:r2\nDTSTART:20261102T070000\nDTEND:20261102T080000\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=3\n"
                       "EXDATE:20261104T070000\nSUMMARY:Swim"))
        days = [d for d in range(1, 20) if self.titles(D(2026, 11, d))]
        self.assertEqual(days, [2, 9])  # Mon 2, (Wed 4 skipped but counted), Mon 9, then done

    def test_monthly_on_the_first_monday(self):
        self.feed(vcal("UID:m1\nDTSTART:20261102T190000\nDTEND:20261102T200000\nRRULE:FREQ=MONTHLY;BYDAY=1MO\nSUMMARY:Book club"))
        hits = [d for d in (D(2026, 11, 2), D(2026, 11, 9), D(2026, 12, 7), D(2027, 1, 4), D(2027, 1, 11)) if self.titles(d)]
        self.assertEqual(hits, [D(2026, 11, 2), D(2026, 12, 7), D(2027, 1, 4)])

    def test_monthly_on_the_last_friday(self):
        self.feed(vcal("UID:m2\nDTSTART:20261127T170000\nDTEND:20261127T180000\nRRULE:FREQ=MONTHLY;BYDAY=-1FR;COUNT=2\nSUMMARY:Pay review"))
        hits = [d for d in (D(2026, 11, 20), D(2026, 11, 27), D(2026, 12, 18), D(2026, 12, 25), D(2027, 1, 29)) if self.titles(d)]
        self.assertEqual(hits, [D(2026, 11, 27), D(2026, 12, 25)])  # January would be the third, past COUNT

    def test_monthly_by_date_still_works(self):
        self.feed(vcal("UID:m3\nDTSTART:20261015T090000\nDTEND:20261015T093000\nRRULE:FREQ=MONTHLY;INTERVAL=1\nSUMMARY:Rent"))
        self.assertEqual([bool(self.titles(D(2026, 11, d))) for d in (14, 15, 16)], [False, True, False])


if __name__ == "__main__":
    unittest.main()
