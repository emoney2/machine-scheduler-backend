"""The portal keeps a product's picture when a later save skipped it because it hadn't changed."""
import unittest

import headcover_studio as hs
from studio_link import StudioLink


def pic(letter, product, batch, ver, only, base=False):
    return {"id": f"{letter}-{product}-{batch}", "modifiedTime": "2026-12-18T02:28:15Z", "appProperties": {
        "jrPicFor": "tok123", "jrBatch": batch, "jrLetter": letter, "jrProduct": product, "jrBase": "1" if base else "0",
        "jrDesigns": "2", "jrAll": "O,P", "jrVer": ver, "jrOnly": ",".join(only), "jrCustom": "0"}}


def shown(pics, letter):
    files = {hs.SESSIONS_FOLDER: [{"id": "s1", "modifiedTime": "2026-12-18T19:47:28Z", "appProperties": {
                 "jrDesignNo": "D1011", "club": "Cherokee", "count": "2", "jrSessionKey": "tok123"}}],
             hs.SHARES_FOLDER: [{"id": "p1", "modifiedTime": "2026-12-18T19:47:28Z", "appProperties": {"jrShare": "tok123"}}],
             hs.PICTURES_FOLDER: pics}
    link = StudioLink(lambda: None, lambda *a: [])
    link._folder = lambda drive, name: name
    link._files = lambda drive, folder, **k: files[folder]
    return {p["product"] for p in link.sessions()[0]["pictures"] if p["letter"] == letter}


class KeptPictures(unittest.TestCase):
    def test_unchanged_product_stays_after_a_studio_update(self):   # Cherokee D1011 design O, Dec 18
        want = ["Driver", "Fairway", "Hybrid"]
        pics = [pic("O", "Driver", "100", "v1", want, base=True), pic("O", "Fairway", "200", "v2", want), pic("O", "Hybrid", "200", "v2", want)]
        self.assertEqual(shown(pics, "O"), {"Driver", "Fairway", "Hybrid"})

    def test_product_they_dropped_stays_off(self):
        pics = [pic("O", "Driver", "100", "v1", ["Driver", "Fairway"]), pic("O", "Fairway", "200", "v2", ["Fairway"], base=True)]
        self.assertEqual(shown(pics, "O"), {"Fairway"})

    def test_leftover_from_an_older_studio_still_goes(self):   # no picks: the Dec 3 rule stays
        pics = [pic("O", "Range Finder Case", "100", "v1", []), pic("O", "Driver", "200", "v2", [], base=True)]
        self.assertEqual(shown(pics, "O"), {"Driver"})


if __name__ == "__main__":
    unittest.main()
