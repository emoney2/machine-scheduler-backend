"""Original Illustrator files on an order: what is accepted, and that sending one again replaces it."""
import unittest

import order_art as oa
from test_patch_files import Drive

PDF = b"%PDF-1.6\n"


class OrderArt(unittest.TestCase):
    def test_check(self):
        self.assertEqual(oa.check_files("1840", [("Crest's Driver.ai", PDF)]), ([("1840_original_Crest s Driver.ai", PDF)], None))
        self.assertIsNone(oa.check_files("1840", [("a.eps", b"%!PS-Adobe"), ("b.AI", b"junk" + PDF)])[1])
        for order, files in [("18/4", [("a.ai", PDF)]), ("1840", []), ("1840", [("a.exe", PDF)]), ("1840", [("a.ai", b"hello")])]:
            self.assertTrue(oa.check_files(order, files)[1], (order, files))

    def test_same_name_twice(self):
        got, err = oa.check_files("1840", [("a.ai", PDF), ("a.ai", PDF)])
        self.assertIsNone(err)
        self.assertEqual(len({n for n, _ in got}), 2)

    def test_replaces(self):
        d = Drive({"1840_original_a.ai": "old"})
        oa.save_files(d, "F", [("1840_original_a.ai", PDF), ("1840_original_b.ai", PDF)])
        self.assertEqual((d.updated, d.made), (["old"], [("1840_original_b.ai", ["F"])]))


if __name__ == "__main__":
    unittest.main()
