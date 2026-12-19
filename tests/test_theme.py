"""Light and dark themes. The `theme` setting
("system" by default, "light", "dark"; anything else -> system) is applied
to the whole app at once (the window at start, Settings on OK with one
save); "system" follows a desktop change. app/ui/theme.py owns every
colour: a static check forbids colour literals elsewhere in app/ui, and the
contrast of the state colours, the indicators, the disabled text and the
tray icon is at least 4.5:1 (3:1 for the icon tile) in both themes."""

import ast
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import shiboken6

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.store import settings as cfg  # noqa: E402
from app.ui import theme  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATES = ("done", "failed", "cancelled", "paused", "downloading")

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(theme.apply, theme.SYSTEM)


# keeps the styles this file installs alive (Qt calls their Python side)
_KEEP_STYLES = []


class BaseStyleTest(QtCase):
    """Windows' own styles draw ticks and
    selected rows in fixed Windows colours and ignore the palette; Haulbay's
    style is built on Fusion on every system, whatever the system's style."""

    def test_the_base_style_is_fusion_whatever_the_system_starts_with(self):
        self.qt.setStyle("Windows")             # Qt's plain Windows style, on any system
        manager = theme.ThemeManager(self.qt)
        # destroyed now, not deleteLater (no event loop runs it): a second
        # manager left alive answered every later focus change in the process
        self.addCleanup(shiboken6.delete, manager)
        style = self.qt.style()
        _KEEP_STYLES.append(style)
        self.assertIsInstance(style, theme.VisibleControlsStyle)
        self.assertEqual(style.baseStyle().name().lower(), "fusion")


class PaletteTest(QtCase):
    def lightness(self, role):
        return QApplication.palette().color(role).lightness()

    def test_dark_and_light_change_the_palette_in_the_expected_order(self):
        theme.apply(theme.LIGHT)
        light_window = self.lightness(QPalette.Window)
        self.assertGreater(light_window, self.lightness(QPalette.WindowText))
        self.assertGreater(self.lightness(QPalette.Base), self.lightness(QPalette.Text))
        theme.apply(theme.DARK)
        self.assertEqual(theme.manager().mode, theme.DARK)
        self.assertLess(self.lightness(QPalette.Window), self.lightness(QPalette.WindowText))
        self.assertLess(self.lightness(QPalette.Base), self.lightness(QPalette.Text))
        self.assertLess(self.lightness(QPalette.Window), light_window)
        self.assertTrue(theme.is_dark(QApplication.palette()))

    def test_a_toned_label_follows_the_theme(self):
        label = QLabel("Problem")
        self.addCleanup(label.deleteLater)
        theme.apply(theme.LIGHT)
        theme.set_tone(label, "warning")
        self.assertEqual(label.palette().color(QPalette.WindowText).name(),
                         theme.TONES["warning"][theme.LIGHT])
        theme.apply(theme.DARK)
        self.assertEqual(label.palette().color(QPalette.WindowText).name(),
                         theme.TONES["warning"][theme.DARK])


class SystemFollowsTest(QtCase):
    def test_system_follows_a_simulated_desktop_change(self):
        m = theme.apply(theme.SYSTEM)
        QGuiApplication.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        self.assertEqual(m.mode, theme.DARK)
        self.assertTrue(theme.is_dark(QApplication.palette()))
        m.system_changed(Qt.ColorScheme.Light)
        self.assertEqual(m.mode, theme.LIGHT)
        self.assertFalse(theme.is_dark(QApplication.palette()))

    def test_a_fixed_choice_ignores_the_desktop(self):
        m = theme.apply(theme.LIGHT)
        m.system_changed(Qt.ColorScheme.Dark)
        self.assertEqual(m.mode, theme.LIGHT)
        self.assertFalse(theme.is_dark(QApplication.palette()),
                         "the palette fallback holds where the platform ignores the hint")

    def test_an_unknown_value_falls_back_to_system(self):
        self.assertEqual(theme.normalise("purple"), theme.SYSTEM)
        self.assertEqual(theme.normalise(None), theme.SYSTEM)
        self.assertEqual(theme.apply("purple").choice, theme.SYSTEM)


class ContrastTest(unittest.TestCase):
    def check(self, fg, bg, what, minimum=4.5):
        self.assertGreaterEqual(theme.contrast_ratio(fg, bg), minimum, what)

    def test_state_colours_on_rows_in_both_themes(self):
        for mode, colors, selected in (
                (theme.LIGHT, theme.STATUS_COLORS, theme.STATUS_COLORS_SELECTED),
                (theme.DARK, theme.STATUS_COLORS_DARK, theme.STATUS_COLORS_SELECTED_DARK)):
            p = theme.PALETTES[mode]
            for state in STATES:
                for bg in ("Base", "AlternateBase", "Window"):
                    self.check(colors[state], p[bg], f"{mode} {state} on {bg}")
                self.check(selected[state], p["Highlight"], f"{mode} selected {state}")
                self.assertEqual(theme.state_color(state, dark=mode == theme.DARK,
                                                   selected=True), selected[state])

    def test_text_indicators_disabled_and_tones_in_both_themes(self):
        for mode, p in theme.PALETTES.items():
            pairs = [("WindowText", "Window"), ("Text", "Base"), ("Text", "AlternateBase"),
                     ("ButtonText", "Button"), ("ToolTipText", "ToolTipBase"),
                     ("HighlightedText", "Highlight"), ("Link", "Base"),
                     ("PlaceholderText", "Base"),
                     # roles Fusion may paint that Qt
                     # would otherwise fill in (white/black Accent, magenta links)
                     ("HighlightedText", "Accent"), ("LinkVisited", "Base"),
                     ("LinkVisited", "Window"),
                     # the connection indicators (pills) are window text
                     ("Disabled", "Window"), ("Disabled", "Base"), ("Disabled", "Button")]
            for fg, bg in pairs:
                self.check(p[fg], p[bg], f"{mode} {fg} on {bg}")
            for tone in theme.TONES.values():
                self.check(tone[mode], p["Window"], f"{mode} tone")

    def test_the_selection_is_readable_with_either_text_colour(self):
        # whichever of
        # Text or HighlightedText a style or platform paints on a selection,
        # it stays readable, in every palette group (disabled text: 3:1)
        for mode in (theme.LIGHT, theme.DARK):
            pal = theme.palette(mode)
            for name, group, minimum in (("Active", QPalette.Active, 4.5),
                                         ("Inactive", QPalette.Inactive, 4.5),
                                         ("Disabled", QPalette.Disabled, 3.0)):
                selection = pal.color(group, QPalette.Highlight).name()
                for role in ("Text", "HighlightedText"):
                    self.check(pal.color(group, getattr(QPalette, role)).name(), selection,
                               f"{mode} {name} {role} on Highlight", minimum)

    def test_the_check_mark_is_the_owners_x_colour_and_stands_out(self):
        # white on dark, black on light; a mark
        # is a graphic, so 3:1 on what the box sits on (disabled: 2:1)
        self.assertEqual(theme.CHECK_MARK[theme.LIGHT]["normal"], "#000000")
        self.assertEqual(theme.CHECK_MARK[theme.DARK]["normal"], "#ffffff")
        for mode, p in theme.PALETTES.items():
            for bg in ("Base", "Window", "Button"):
                self.check(theme.CHECK_MARK[mode]["normal"], p[bg], f"{mode} mark on {bg}", 3.0)
                self.check(theme.CHECK_MARK[mode]["disabled"], p[bg],
                           f"{mode} disabled mark on {bg}", 2.0)

    def test_the_applied_palette_sets_accent_and_visited_links(self):
        # nothing Fusion paints is left to Qt's guess
        for mode in (theme.LIGHT, theme.DARK):
            pal = theme.palette(mode)
            self.assertEqual(pal.color(QPalette.Accent).name(), theme.PALETTES[mode]["Highlight"])
            self.assertEqual(pal.color(QPalette.LinkVisited).name(), theme.PALETTES[mode]["Link"])

    def test_tray_icon_is_readable_on_light_and_dark_panels(self):
        self.check(theme.ICON_MARK, theme.ICON_TILE, "icon mark on tile")
        for mode in theme.PALETTES:
            self.check(theme.ICON_TILE, theme.PALETTES[mode]["Window"],
                       f"icon tile on {mode}", minimum=3.0)


# colour literals: "#rgb"/"#rrggbb"/"#rrggbbaa", rgb()/rgba(), a stylesheet
# colour, QColor("name") and Qt's named colours
_HEX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
_CSS = re.compile(r"\brgba?\(|\b(?:background-)?color\s*:", re.I)
_QT_NAMED = {"white", "black", "red", "green", "blue", "gray", "grey", "darkGray",
             "lightGray", "darkRed", "darkGreen", "darkBlue", "yellow", "cyan",
             "magenta", "darkYellow", "darkCyan", "darkMagenta"}


def colour_literals(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _HEX.search(node.value) or _CSS.search(node.value):
                found.append(f"{node.lineno}: {node.value[:30]!r}")
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "QColor" \
                and node.args and isinstance(node.args[0], ast.Constant):
            found.append(f"{node.lineno}: QColor({node.args[0].value!r})")
        elif isinstance(node, ast.Attribute) and node.attr in _QT_NAMED \
                and getattr(node.value, "id", "") in ("Qt", "GlobalColor"):
            found.append(f"{node.lineno}: Qt.{node.attr}")
    return found


def _docstring_free(source: str) -> str:
    """Docstrings may mention colours in words; they are not code."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant) and \
                    isinstance(body[0].value.value, str):
                body[0] = ast.Pass()
    return ast.unparse(tree)


class ColourOwnershipTest(unittest.TestCase):
    def test_no_colour_outside_theme(self):
        bad = {}
        for path in sorted((ROOT / "app" / "ui").glob("*.py")):
            if path.name == "theme.py":
                continue
            found = colour_literals(_docstring_free(path.read_text(encoding="utf-8")))
            if found:
                bad[path.name] = found
        self.assertEqual(bad, {}, "colours belong in app/ui/theme.py")

    def test_the_check_finds_each_spelling(self):
        sample = ('a = "#1a73e8"\nb = "rgb(1, 2, 3)"\nc = "color: gray;"\n'
                  'd = QColor("white")\ne = Qt.white\nf = "#fff"\n')
        self.assertEqual(len(colour_literals(sample)), 6)
        self.assertEqual(colour_literals('x = "item #12"\ny = Qt.transparent\n'), [])


class SettingTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-theme-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.path = Path(self.work) / "s.json"
        sandbox_paths(self, cache=self.work, settings=self.path)

    def test_the_setting_round_trips_and_defaults_to_system(self):
        self.assertEqual(cfg.Settings().theme, "system")
        s = cfg.Settings.load()
        s.theme = "dark"
        self.assertTrue(s.save())
        self.assertEqual(cfg.Settings.load().theme, "dark")

    def test_unknown_or_wrong_values_load_as_system(self):
        for value in ("purple", 5, None, ""):
            with self.subTest(value=value):
                self.path.write_text(json.dumps({"theme": value}))
                self.assertEqual(cfg.Settings.load().theme, "system")


class SettingsDialogTest(QtCase):
    def setUp(self):
        super().setUp()
        self.work = tempfile.mkdtemp(prefix="sg-theme-dlg-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        from app.context import App
        self.app = App()

    def test_appearance_choice_applies_live_with_one_save(self):
        from app.ui.settings import SettingsDialog

        dlg = SettingsDialog(self.app)
        self.addCleanup(dlg.deleteLater)
        combo = dlg.theme_combo
        self.assertEqual([combo.itemText(i) for i in range(combo.count())],
                         ["System", "Light", "Dark"])
        self.assertEqual(combo.currentData(), "system")
        combo.setCurrentIndex(combo.findData("dark"))
        with mock.patch.object(cfg.Settings, "save", autospec=True,
                               return_value=True) as save:
            dlg.accept_with_current()
        self.assertEqual(save.call_count, 1, "one save per OK")
        self.assertEqual(self.app.settings.theme, "dark")
        self.assertEqual(theme.manager().mode, theme.DARK)
        self.assertTrue(theme.is_dark(QApplication.palette()))


class WindowAppliesTheSettingTest(QtCase):
    def test_the_window_applies_the_saved_theme_at_start(self):
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        work = tempfile.mkdtemp(prefix="sg-theme-win-")
        self.addCleanup(shutil.rmtree, work, True)
        sandbox_paths(self, cache=work, db=Path(work) / "h.db",
                      settings=Path(work) / "s.json")
        app = App()
        app.settings.theme = "dark"
        server = ExtensionServer(app, path=Path(work) / "s.sock")
        window = MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        self.assertEqual(theme.manager().choice, theme.DARK)
        self.assertTrue(theme.is_dark(QApplication.palette()))


if __name__ == "__main__":
    unittest.main()
