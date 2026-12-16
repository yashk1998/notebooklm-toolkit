import unittest
from datetime import date, datetime, timedelta, timezone

from notebooklm.papers.schedule import IST, plan_week_slots, week_slot_pair

WEEK_END = date(2026, 12, 13)  # dair-ai week Mon 7 - Sun 13 Dec 2026 owns Tue 15 and Fri 18
TUE, FRI = datetime(2026, 12, 15, 10, tzinfo=IST), datetime(2026, 12, 18, 10, tzinfo=IST)


def ist(y, mo, d, h=10, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


class WeekSlotPairTests(unittest.TestCase):
    def test_tuesday_and_friday_of_the_calendar_week_after_the_end_date(self):
        self.assertEqual(week_slot_pair(WEEK_END), (TUE, FRI))

    def test_an_end_date_mid_week_still_uses_the_next_monday_to_sunday_week(self):
        self.assertEqual(week_slot_pair(date(2026, 12, 9)), (TUE, FRI))  # a Wednesday
        self.assertEqual(week_slot_pair(date(2026, 12, 7)), (TUE, FRI))  # a Monday

    def test_slots_are_ist_10am(self):
        for s in week_slot_pair(WEEK_END):
            self.assertEqual(s.tzinfo, IST)
            self.assertEqual((s.hour, s.minute), (10, 0))


class PlanWeekSlotsTests(unittest.TestCase):
    def test_on_time_paper_1_tuesday_paper_2_friday(self):
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 14, 7, 30), set()), [TUE, FRI])

    def test_exactly_24h_is_allowed(self):
        self.assertEqual(plan_week_slots(WEEK_END, TUE - timedelta(hours=24), set()), [TUE, FRI])

    def test_tuesday_too_close_paper_1_is_late_and_paper_2_keeps_friday(self):
        # Mon 11:00: Tue 10:00 is 23 h away. Paper 2 holds Friday, so paper 1 has no free
        # slot in its own week and keeps Tuesday (late) rather than take next week's Tuesday.
        slots = plan_week_slots(WEEK_END, ist(2026, 12, 14, 11), set())
        self.assertEqual(slots, [TUE, FRI])
        self.assertNotIn(ist(2026, 12, 22), slots)

    def test_planned_after_both_slots_passed_both_are_late(self):
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 19, 8), set()), [TUE, FRI])

    def test_never_takes_the_next_weeks_pair(self):
        for planned in (ist(2026, 12, 14, 11), ist(2026, 12, 16, 18, 16), ist(2026, 12, 20, 9)):
            with self.subTest(planned=planned):
                for s in plan_week_slots(WEEK_END, planned, set()):
                    self.assertIn(s, (TUE, FRI))

    def test_one_paper_takes_the_weeks_other_free_slot(self):
        # Wed: Tuesday passed, Friday is free and 24 h away: the single paper takes it.
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 16, 8), set(), count=1), [FRI])

    def test_own_slot_taken_moves_to_the_weeks_other_free_slot(self):
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), {FRI}, count=2)[0], TUE)
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), {TUE}, count=1), [FRI])

    def test_both_taken_keeps_its_own_slot(self):
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), {TUE, FRI}), [TUE, FRI])

    def test_taken_compared_by_instant_across_timezones(self):
        taken = {TUE.astimezone(timezone.utc)}
        self.assertEqual(plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), taken, count=1), [FRI])

    def test_naive_inputs_rejected(self):
        with self.assertRaises(ValueError):
            plan_week_slots(WEEK_END, datetime(2026, 12, 14, 7), set())
        with self.assertRaises(ValueError):
            plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), {datetime(2026, 12, 15, 10)})

    def test_count_must_be_one_or_two(self):
        for bad in (0, 3):
            with self.assertRaises(ValueError):
                plan_week_slots(WEEK_END, ist(2026, 12, 14, 7), set(), count=bad)


if __name__ == "__main__":
    unittest.main()
