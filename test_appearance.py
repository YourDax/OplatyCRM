import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from appearance import Appearance, load_appearance, save_appearance


class AppearanceTests(unittest.TestCase):
    def test_bad_preferences_use_the_supplied_default(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "appearance.json"
        default = Appearance("modern", "fir_dark")
        for content in (b"\xff", b"{bad", b"[]", b'{"design": {}, "scheme": []}'):
            with self.subTest(content=content):
                path.write_bytes(content)
                self.assertEqual(default, load_appearance(path, default=default))

    def test_saved_design_and_theme_are_loaded(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "appearance.json"
        appearance = Appearance("classic", "new_year_night")
        save_appearance(path, appearance)
        self.assertEqual(appearance, load_appearance(path))
