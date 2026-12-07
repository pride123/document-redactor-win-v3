"""Exercise the Windows layout at a 1366×768 screen's usable client size."""
import unittest

from redactor.ui import App


class CompactLayout(unittest.TestCase):
    def test_controls_fit_at_100_and_125_percent(self):
        for dpi in (96, 120):
            with self.subTest(dpi=dpi):
                class ScaledApp(App):
                    def _style(self):
                        self.tk.call("tk", "scaling", dpi / 72)
                        super()._style()

                app = ScaledApp()
                # Allow the target client size on CI desktops with a smaller screen.
                app.maxsize(1332, 675)
                app.geometry("1332x675+25+30")
                try:
                    app.update()
                    self.assertEqual((app.winfo_width(), app.winfo_height()), (1332, 675))
                    for control in (app.open_button, app.batch_button, app.export_button,
                                    app.format_box, app.review_button, app.remove_button, app.goto_button):
                        self.assertTrue(control.winfo_ismapped(), str(control))
                        self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth(), str(control))
                        self.assertGreaterEqual(control.winfo_height(), control.winfo_reqheight(), str(control))
                        left = control.winfo_rootx() - app.winfo_rootx()
                        top = control.winfo_rooty() - app.winfo_rooty()
                        self.assertGreaterEqual(left, 0)
                        self.assertGreaterEqual(top, 0)
                        self.assertLessEqual(left + control.winfo_width(), app.winfo_width())
                        self.assertLessEqual(top + control.winfo_height(), app.winfo_height())
                    self.assertGreater(app.canvas.winfo_width(), 600)
                    self.assertGreater(app.canvas.winfo_height(), 380)
                finally:
                    app.attempt_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
