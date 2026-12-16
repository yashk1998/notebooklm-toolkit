import unittest
from datetime import datetime, timedelta, timezone

from notebooklm.papers.schedule import IST, next_free_slot, plan_week_slots


def ist(y, mo, d, h=10, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


class NextFreeSlotTests(unittest.TestCase):
    def test_wednesday_morning_gives_friday_of_same_week(self):
        # Wed 08:00 + 24h = Thu 08:00 -> Fri 10:00
        self.assertEqual(next_free_slot(ist(2026, 12, 16, 8), set()), ist(2026, 12, 18))

    def test_saturday_gives_next_tuesday(self):
        self.assertEqual(next_free_slot(ist(2026, 12, 19, 8), set()), ist(2026, 12, 22))

    def test_less_than_24h_before_slot_skips_it(self):
        # Mon 07:30 -> Tue 10:00 is 26.5h away (ok); Mon 11:00 -> Tue 10:00 is 23h (skip)
        self.assertEqual(next_free_slot(ist(2026, 12, 21, 7, 30), set()), ist(2026, 12, 22))
        self.assertEqual(next_free_slot(ist(2026, 12, 21, 11), set()), ist(2026, 12, 25))

    def test_exactly_24h_is_allowed(self):
        self.assertEqual(next_free_slot(ist(2026, 12, 21, 10), set()), ist(2026, 12, 22))

    def test_taken_slot_is_skipped(self):
        self.assertEqual(
            next_free_slot(ist(2026, 12, 19, 8), {ist(2026, 12, 22)}), ist(2026, 12, 25)
        )

    def test_taken_compared_by_instant_across_timezones(self):
        taken = {ist(2026, 12, 22).astimezone(timezone.utc)}
        self.assertEqual(next_free_slot(ist(2026, 12, 19, 8), taken), ist(2026, 12, 25))

    def test_result_is_ist_aware_even_for_utc_input(self):
        # 2026-12-19 02:30 UTC == Sat 08:00 IST
        out = next_free_slot(datetime(2026, 12, 19, 2, 30, tzinfo=timezone.utc), set())
        self.assertEqual(out.tzinfo, IST)
        self.assertEqual(out, ist(2026, 12, 22))

    def test_utc_input_near_ist_day_boundary(self):
        # 2026-12-21 19:00 UTC == Tue 2026-12-22 00:30 IST -> Tue 10:00 is <24h
        out = next_free_slot(datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc), set())
        self.assertEqual(out, ist(2026, 12, 25))

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            next_free_slot(datetime(2026, 12, 16, 8), set())

    def test_naive_taken_rejected(self):
        with self.assertRaises(ValueError):
            next_free_slot(ist(2026, 12, 16, 8), {datetime(2026, 12, 22, 10)})

    def test_many_taken_still_finds_free(self):
        taken = {ist(2026, 12, 18), ist(2026, 12, 22), ist(2026, 12, 25), ist(2026, 12, 29)}
        self.assertEqual(next_free_slot(ist(2026, 12, 16, 8), taken), ist(2027, 1, 1))


class PlanWeekSlotsTests(unittest.TestCase):
    def test_wednesday_staging(self):
        self.assertEqual(
            plan_week_slots(ist(2026, 12, 16, 8), set()),
            [ist(2026, 12, 18), ist(2026, 12, 22)],
        )

    def test_saturday_staging_gives_tuesday_then_friday(self):
        self.assertEqual(
            plan_week_slots(ist(2026, 12, 19, 8), set()),
            [ist(2026, 12, 22), ist(2026, 12, 25)],
        )

    def test_monday_morning_staging(self):
        # Mon 07:30 -> Tue 10:00 is 26.5h away, which is >= 24h
        self.assertEqual(
            plan_week_slots(ist(2026, 12, 21, 7, 30), set()),
            [ist(2026, 12, 22), ist(2026, 12, 25)],
        )

    def test_monday_afternoon_staging_skips_tuesday(self):
        # Mon 11:00 -> Tue 10:00 is 23h away, so Tuesday is skipped
        self.assertEqual(
            plan_week_slots(ist(2026, 12, 21, 11), set()),
            [ist(2026, 12, 25), ist(2026, 12, 29)],
        )

    def test_taken_tuesday_skips_to_friday(self):
        self.assertEqual(
            plan_week_slots(ist(2026, 12, 19, 8), {ist(2026, 12, 22)}),
            [ist(2026, 12, 25), ist(2026, 12, 29)],
        )

    def test_two_distinct_increasing_free_ist_slots(self):
        taken = {ist(2026, 12, 25)}
        slots = plan_week_slots(ist(2026, 12, 16, 8), taken)
        self.assertEqual(len(slots), 2)
        self.assertLess(slots[0], slots[1])
        for s in slots:
            self.assertEqual(s.tzinfo, IST)
            self.assertNotIn(s, taken)
            self.assertIn(s.weekday(), (1, 4))
            self.assertEqual((s.hour, s.minute, s.second, s.microsecond), (10, 0, 0, 0))

    def test_utc_input_normalised(self):
        slots = plan_week_slots(datetime(2026, 12, 19, 2, 30, tzinfo=timezone.utc), set())
        self.assertEqual(slots, [ist(2026, 12, 22), ist(2026, 12, 25)])

    def test_naive_rejected(self):
        with self.assertRaises(ValueError):
            plan_week_slots(datetime(2026, 12, 16, 8), set())

    def test_slots_at_least_24h_after_staging(self):
        staging = ist(2026, 12, 21, 7, 30)
        for s in plan_week_slots(staging, set()):
            self.assertGreaterEqual(s - staging, timedelta(hours=24))


if __name__ == "__main__":
    unittest.main()
