import unittest

from digitizing_jobs import (
    APPROVED, AWAITING_OK, DRAFT_READY, FAILED, NEW, QUEUED, WAITING, WORKING,
    DigitizingJobs, parse_sheet, sheet_rows,
)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class DigitizingJobsTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.q = DigitizingJobs(clock=self.clock, state_path=None, settle_seconds=180, lease_seconds=600)

    def add(self, order, product, company="Oakmont", design="Camo Logo"):
        return self.q.enqueue(order, company=company, design=design, product=product)

    def test_set_waits_then_picks_driver_as_lead(self):
        self.add(101, "Mallet")
        self.add(102, "Blade")
        self.add(103, "Driver")
        self.add(104, "Fairway")
        self.assertIsNone(self.q.lease_next())  # still settling
        self.assertEqual(self.q.get(101)["status"], NEW)
        self.clock.advance(181)
        job = self.q.lease_next()
        self.assertEqual(job["order"], "103")
        self.assertEqual(job["role"], "lead")
        self.assertEqual(len(job["setOrders"]), 4)
        for other in ("101", "102", "104"):
            self.assertEqual(self.q.get(other)["status"], WAITING)
            self.assertEqual(self.q.get(other)["leadOrder"], "103")
        self.assertIsNone(self.q.lease_next())  # nothing else until OK

    def test_approve_releases_rest_of_set(self):
        self.add(101, "Driver")
        self.add(102, "Hybrid")
        self.clock.advance(181)
        self.q.lease_next()
        self.assertEqual(self.q.finish(101, ok=True)["status"], AWAITING_OK)
        approved = self.q.approve(101)
        self.assertEqual(approved["status"], APPROVED)
        self.assertEqual(approved["released"], ["102"])
        job = self.q.lease_next()
        self.assertEqual(job["order"], "102")
        self.assertEqual(self.q.finish(102, ok=True)["status"], DRAFT_READY)

    def test_late_piece_after_approval_goes_straight_through(self):
        self.add(101, "Driver")
        self.clock.advance(181)
        self.q.lease_next()
        self.q.finish(101, ok=True)
        self.q.approve(101)
        self.clock.advance(3600)
        late = self.add(150, "Blade")
        self.assertEqual(late["status"], QUEUED)
        self.assertEqual(late["leadOrder"], "101")

    def test_late_piece_before_approval_waits(self):
        self.add(101, "Driver")
        self.clock.advance(181)
        self.q.lease_next()
        late = self.add(150, "Blade")
        self.assertEqual(late["status"], WAITING)

    def test_different_design_is_separate_set(self):
        self.add(101, "Driver", design="Camo Logo")
        self.add(102, "Driver", design="Quilted")
        self.clock.advance(181)
        first = self.q.lease_next()
        second = self.q.lease_next()
        self.assertEqual({first["order"], second["order"]}, {"101", "102"})

    def test_redo_sends_back_with_note(self):
        self.add(101, "Driver")
        self.clock.advance(181)
        self.q.lease_next()
        self.q.finish(101, ok=True)
        job = self.q.redo(101, "Logo too small")
        self.assertEqual(job["status"], QUEUED)
        self.assertEqual(self.q.lease_next()["note"], "Logo too small")

    def test_failure_retries_then_stops(self):
        self.q.enqueue(101, product="Driver")  # no design name -> runs alone
        for _ in range(3):
            self.assertEqual(self.q.lease_next()["order"], "101")
            self.q.finish(101, ok=False, message="Drive error")
        self.assertEqual(self.q.get(101)["status"], FAILED)
        self.assertIsNone(self.q.lease_next())

    def test_stuck_session_gets_retried(self):
        self.q.enqueue(101, product="Driver")
        self.q.lease_next()
        self.assertEqual(self.q.get(101)["status"], WORKING)
        self.clock.advance(601)
        self.assertEqual(self.q.lease_next()["order"], "101")

    def test_heartbeat_keeps_long_job_alive(self):
        self.q.enqueue(101, product="Driver")
        self.q.lease_next()
        for _ in range(5):
            self.clock.advance(300)
            self.q.heartbeat("1", working_order="101")
        self.assertIsNone(self.q.lease_next())
        self.assertEqual(self.q.get(101)["status"], WORKING)

    def test_cancel_lead_promotes_next_piece(self):
        self.add(101, "Driver")
        self.add(102, "Fairway")
        self.add(103, "Blade")
        self.clock.advance(181)
        self.q.lease_next()
        self.q.cancel(101)
        self.assertEqual(self.q.get(102)["role"], "lead")
        self.assertEqual(self.q.get(102)["status"], QUEUED)
        self.assertEqual(self.q.get(103)["leadOrder"], "102")

    def test_print_only_lead_hands_set_to_next_piece(self):
        self.add(101, "Driver")
        self.add(102, "Fairway")
        self.add(103, "Blade")
        self.clock.advance(181)
        self.q.lease_next()
        self.assertEqual(self.q.finish(101, ok=True, not_needed=True)["status"], "not_needed")
        nxt = self.q.lease_next()
        self.assertEqual(nxt["order"], "102")
        self.assertEqual(self.q.get(103)["status"], WAITING)
        self.assertEqual(self.q.get(103)["leadOrder"], "102")

    def test_enqueue_twice_is_harmless(self):
        self.add(101, "Driver")
        self.add(101, "Driver")
        self.assertEqual(len(self.q.list()), 1)

    def test_sheet_round_trip(self):
        self.add(101, "Driver")
        self.clock.advance(181)
        self.q.lease_next()
        rows = sheet_rows(self.q.list())
        restored = DigitizingJobs(clock=self.clock, state_path=None)
        restored.configure_sheet(lambda: parse_sheet(rows), None)
        job = restored.get(101)
        self.assertEqual(job["status"], WORKING)
        self.assertEqual(job["role"], "lead")


class AlertTests(unittest.TestCase):
    def test_offline_and_ready_emails_once(self):
        from digitizing_jobs import AlertWatcher

        clock = Clock()
        q = DigitizingJobs(clock=clock, state_path=None, settle_seconds=0)
        sent = []
        watcher = AlertWatcher(q, send=lambda s, b: sent.append(s) or True, clock=clock)
        q.enqueue(101, company="Oakmont", design="Camo", product="Driver")
        q.enqueue(102, company="Oakmont", design="Camo", product="Blade")
        clock.advance(1)
        q.lease_next()
        q.finish(101, ok=True)
        watcher.check()
        watcher.check()
        self.assertEqual(len([s for s in sent if s.startswith("Ready")]), 1)
        clock.advance(1000)
        watcher.check()
        watcher.check()
        self.assertEqual(sent.count("Digitizing computer has gone quiet"), 1)
        q.heartbeat("1")
        watcher.check()
        self.assertIn("Digitizing computer is back", sent)


if __name__ == "__main__":
    unittest.main()
