"""Unit tests for the Embroidery Drafts tab logic."""
from __future__ import annotations

import unittest

import embroidery_drafts as ed


class FinalAndDraftTests(unittest.TestCase):
    def test_draft_name(self):
        self.assertTrue(ed.is_draft_emb("1807_draft.EMB", "1807"))
        self.assertTrue(ed.is_draft_emb("1807_draft.emb", "1807"))
        self.assertFalse(ed.is_draft_emb("1807_draft.EMB", "1808"))
        self.assertFalse(ed.is_draft_emb("1807_draft.DST", "1807"))
        self.assertFalse(ed.is_draft_emb("1638_2x_draft.EMB", "1638"))

    def test_final(self):
        self.assertTrue(ed.is_final_file("1807_final.DST"))
        self.assertTrue(ed.is_final_file("1807_final_2.DST"))
        self.assertTrue(ed.is_final_file("1807.EMB"))
        self.assertTrue(ed.is_final_file("AAC mallet v2.emb"))
        self.assertFalse(ed.is_final_file("1807_draft.EMB"))
        self.assertFalse(ed.is_final_file("960_patch_draft.EMB"))
        self.assertFalse(ed.is_final_file("1807_draft.DST"))
        self.assertTrue(ed.is_final_file("1807_Stamped.pdf"))

    def test_mockup_skips_dgt_and_drafts(self):
        files = [
            {"id": "a", "name": "1821_draft.DGT", "size": "9000"},
            {"id": "b", "name": "logo.png", "size": "900000"},
            {"id": "c", "name": "D1025-A-center_shaft_mallet-flat.png", "size": "700000"},
            {"id": "d", "name": "1821_draft.png", "size": "999999"},
        ]
        self.assertEqual(ed.pick_mockup(files)["id"], "c")
        self.assertIsNone(ed.pick_mockup([{"id": "a", "name": "x.DGT"}]))


class SetTests(unittest.TestCase):
    def test_design_key_strips_products(self):
        a = ed.design_key("Augusta CC", "AAC Grey Scatter Logo Blade", "Blade")
        b = ed.design_key("Augusta CC", "AAC Grey Scatter Logo Mallet", "Mallet")
        c = ed.design_key("Augusta CC", "AAC Navy Scatter Logo Mallet", "Mallet")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_build_cards(self):
        folders = {"1807": {"id": "F7"}, "1811": {"id": "F11"}}
        files = {
            "F7": [{"id": "e7", "name": "1807_draft.EMB"}, {"id": "m7", "name": "mockup.jpg", "size": "5"}],
            "F11": [{"id": "e11", "name": "1811_draft.EMB"}, {"id": "f11", "name": "1811_final.DST"}],
        }
        orders = {
            "1807": {"Company Name": "Sedgefield", "Design": "Gator Driver", "Product": "Driver", "Stage": "Ordered"},
            "1808": {"Company Name": "Sedgefield", "Design": "Gator Fairway", "Product": "Fairway", "Stage": "Ordered"},
            "1809": {"Company Name": "Sedgefield", "Design": "Gator Hybrid", "Product": "Hybrid", "Stage": "Ordered"},
            "1810": {"Company Name": "Sedgefield", "Design": "Gator Blade", "Product": "Blade", "Stage": "Complete"},
            "1811": {"Company Name": "Other", "Design": "Logo Driver", "Product": "Driver", "Stage": "Ordered"},
        }
        cards = ed.build_cards(folders, files, orders)
        self.assertEqual([c["order"] for c in cards], ["1807"])
        c = cards[0]
        self.assertEqual(c["company"], "Sedgefield")
        self.assertEqual(c["mockupFileId"], "m7")
        self.assertEqual([w["order"] for w in c["waiting"]], ["1808", "1809"])


class CompleteStageTests(unittest.TestCase):
    def test_complete_sewing_and_unknown_orders_hidden(self):
        folders = {o: {"id": "F" + o} for o in ("1801", "1802", "1803", "1804", "953")}
        files = {"F" + o: [{"id": "e" + o, "name": o + "_draft.EMB"}] for o in folders}
        orders = {
            "1801": {"Company Name": "A", "Design": "x", "Stage": "Complete"},
            "1802": {"Company Name": "A", "Design": "y", "Stage": "Sewing"},
            "1803": {"Company Name": "A", "Design": "z", "Stage": "Embroidery"},
            "1804": {"Company Name": "A", "Design": "w", "Stage": "Ordered"},
        }
        cards = ed.build_cards(folders, files, orders)
        self.assertEqual([c["order"] for c in cards], ["1803", "1804"])


class SortTests(unittest.TestCase):
    def test_waiting_cards_first(self):
        folders = {"1700": {"id": "A"}, "1807": {"id": "B"}}
        files = {"A": [{"id": "a", "name": "1700_draft.EMB"}], "B": [{"id": "b", "name": "1807_draft.EMB"}]}
        orders = {
            "1700": {"Company Name": "Solo", "Design": "Logo Driver", "Product": "Driver", "Stage": "Ordered"},
            "1807": {"Company Name": "Set", "Design": "Gator Driver", "Product": "Driver", "Stage": "Ordered"},
            "1808": {"Company Name": "Set", "Design": "Gator Fairway", "Product": "Fairway", "Stage": "Ordered"},
        }
        self.assertEqual([c["order"] for c in ed.build_cards(folders, files, orders)], ["1807", "1700"])


class NotesTests(unittest.TestCase):
    def test_add_and_merge(self):
        doc = ed.add_note(None, "1807", "  make the numbers satin  ", "2026-12-11T20:15:00Z")
        doc = ed.add_note(doc, "1807", "logo smaller", "2026-12-11T20:16:00Z")
        self.assertEqual(len(doc["notes"]), 2)
        first = doc["notes"][0]["id"]
        merged = ed.merge_notes(doc, [{"done": [{"noteId": first, "doneAt": "x", "summary": "Outlines now satin"}]}])
        self.assertEqual([m["status"] for m in merged], ["done", "pending"])
        self.assertEqual(merged[0]["summary"], "Outlines now satin")
        self.assertEqual(merged[0]["text"], "make the numbers satin")

    def test_empty_note_rejected(self):
        with self.assertRaises(ValueError):
            ed.add_note(None, "1807", "   ", "2026-12-11T20:15:00Z")

    def test_reply_and_notes_files_are_not_finals(self):
        self.assertFalse(ed.is_final_file("1807_review_notes.json"))
        self.assertTrue(ed.is_reply_file("1807_review_reply.json", "1807"))
        self.assertTrue(ed.is_reply_file("1807_review_reply_2.json", "1807"))
        self.assertFalse(ed.is_reply_file("1808_review_reply.json", "1807"))


class DueSortTests(unittest.TestCase):
    def test_set_lead_uses_soonest_due_in_set(self):
        folders = {"1807": {"id": "A"}, "1900": {"id": "B"}, "1901": {"id": "C"}}
        files = {k: [{"id": k, "name": o + "_draft.EMB"}] for o, k in (("1807", "A"), ("1900", "B"), ("1901", "C"))}
        orders = {
            "1807": {"Company Name": "S", "Design": "Gator Driver", "Product": "Driver", "Due Date": "3/1/2027"},
            "1808": {"Company Name": "S", "Design": "Gator Fairway", "Product": "Fairway", "Due Date": "12/15/2026"},
            "1900": {"Company Name": "T", "Design": "Fox Driver", "Product": "Driver", "Due Date": "1/1/2027"},
            "1902": {"Company Name": "T", "Design": "Fox Blade", "Product": "Blade", "Due Date": "1/1/2027"},
            "1901": {"Company Name": "U", "Design": "Solo", "Product": "Driver", "Due Date": "12/1/2026"},
        }
        got = [c["order"] for c in ed.build_cards(folders, files, orders)]
        self.assertEqual(got, ["1807", "1900", "1901"])

    def test_needlepoint_never_waits(self):
        folders = {"1607": {"id": "A"}}
        files = {"A": [{"id": "a", "name": "1607_draft.EMB"}]}
        orders = {
            "1607": {"Company Name": "GT", "Design": "Grey Pinstripe Back", "Product": "Driver Back"},
            "1599": {"Company Name": "GT", "Design": "Grey Pinstripe", "Product": "Needle Point Belt"},
            "1608": {"Company Name": "GT", "Design": "Grey Pinstripe Front", "Product": "Driver Front"},
        }
        c = ed.build_cards(folders, files, orders)[0]
        self.assertEqual([w["order"] for w in c["waiting"]], ["1608"])

    def test_parse_due(self):
        self.assertEqual(ed.parse_due("12/20/2026"), "2026-12-20")
        self.assertEqual(ed.parse_due("1/5/27"), "2027-01-05")
        self.assertEqual(ed.parse_due("2026-12-20"), "2026-12-20")
        self.assertEqual(ed.parse_due(46376), "2026-12-20")
        self.assertIsNone(ed.parse_due(""))
        self.assertIsNone(ed.parse_due("ASAP"))

    def test_blockers_first_then_due(self):
        folders = {o: {"id": "F" + o} for o in ("1700", "1701", "1702", "1807")}
        files = {"F" + o: [{"id": "e" + o, "name": o + "_draft.EMB"}] for o in folders}
        orders = {
            "1700": {"Company Name": "A", "Design": "One Driver", "Product": "Driver", "Due Date": "1/30/2027"},
            "1701": {"Company Name": "B", "Design": "Two Driver", "Product": "Driver", "Due Date": "12/18/2026"},
            "1702": {"Company Name": "C", "Design": "Three Driver", "Product": "Driver", "Due Date": ""},
            "1807": {"Company Name": "Set", "Design": "Gator Driver", "Product": "Driver", "Due Date": "2/1/2027"},
            "1808": {"Company Name": "Set", "Design": "Gator Fairway", "Product": "Fairway"},
        }
        got = [c["order"] for c in ed.build_cards(folders, files, orders)]
        self.assertEqual(got, ["1807", "1701", "1700", "1702"])


class FakeFiles:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def list(self, **kw):
        self.calls.append(kw["q"])
        q = kw["q"]
        for key, rows in self.pages.items():
            if key in q:
                return _Exec({"files": rows})
        return _Exec({"files": []})


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class FakeSvc:
    def __init__(self, pages):
        self._f = FakeFiles(pages)

    def files(self):
        return self._f


class CollectTests(unittest.TestCase):
    def test_collect_skips_non_numbered_and_few_calls(self):
        svc = FakeSvc(
            {
                "mimeType = 'application/vnd.google-apps.folder'": [
                    {"id": "F7", "name": "1807"},
                    {"id": "FA", "name": "_Adhoc"},
                ],
                "name contains '_draft'": [
                    {"id": "e7", "name": "1807_draft.EMB", "parents": ["F7"]},
                    {"id": "eA", "name": "1900_draft.EMB", "parents": ["FA"]},
                    {"id": "d7", "name": "1807_draft.DST", "parents": ["F7"]},
                ],
                "'F7' in parents": [
                    {"id": "e7", "name": "1807_draft.EMB", "parents": ["F7"]},
                ],
            }
        )
        out = ed.collect(svc, {"1807": {"Company Name": "X", "Design": "Y", "Product": "Driver"}})
        self.assertEqual([c["order"] for c in out["cards"]], ["1807"])
        self.assertEqual(out["attempted"], ["1807"])
        self.assertEqual(len(svc.files().calls), 3)

    def test_needle_drops_when_finished(self):
        svc = FakeSvc(
            {
                "mimeType = 'application/vnd.google-apps.folder'": [
                    {"id": "F7", "name": "1807"}, {"id": "F8", "name": "1808"},
                ],
                "name contains '_draft'": [
                    {"id": "e7", "name": "1807_draft.EMB", "parents": ["F7"]},
                    {"id": "e8", "name": "1808_draft.EMB", "parents": ["F8"]},
                ],
                "name contains '_Stamped'": [{"id": "s8", "name": "1808_Stamped.pdf", "parents": ["F8"]}],
            }
        )
        ed._ATTEMPTED["ts"] = 0
        self.assertEqual(ed.get_attempted(lambda: svc, force=True), ["1807"])


if __name__ == "__main__":
    unittest.main()
