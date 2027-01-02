"""The orb's geometry and colors, without GTK."""
import math
import unittest

from panel import orb_shape as shape


def spread(lines):
    """Mean, over the points, of how far apart the threads are: the width of the bundle."""
    total = 0.0
    for k in range(len(lines[0])):
        xs, ys = [line[k][0] for line in lines], [line[k][1] for line in lines]
        total += math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    return total / len(lines[0])


class OrbShape(unittest.TestCase):
    def test_threads_stay_inside_the_box_at_any_size_time_and_amount(self):
        for width, height in ((420, 220), (120, 70), (1200, 300), (130, 900)):
            for amount in (0, 0.5, 1, 7, -3, float("nan")):
                for t in (0, 0.37, 12.5):
                    for line in shape.threads(t, amount, width, height):
                        for x, y in line:
                            self.assertTrue(shape.MARGIN - 1e-9 <= x <= width - shape.MARGIN + 1e-9, (x, width))
                            self.assertTrue(shape.MARGIN - 1e-9 <= y <= height - shape.MARGIN + 1e-9, (y, height))

    def test_count_and_points_are_honoured_and_the_figure_is_centred(self):
        lines = shape.threads(1.0, 0.4, 420, 220, count=7, points=40)
        self.assertEqual((len(lines), {len(line) for line in lines}), (7, {40}))
        xs = [x for line in lines for x, _ in line]
        ys = [y for line in lines for _, y in line]
        self.assertAlmostEqual((min(xs) + max(xs)) / 2, 210, delta=4)
        self.assertAlmostEqual((min(ys) + max(ys)) / 2, 110, delta=4)
        self.assertGreater(max(xs) - min(xs), 2 * (max(ys) - min(ys)) * 0.8)  # a figure of eight lies on its side

    def test_the_voice_opens_the_bundle_steadily(self):
        widths = [spread(shape.threads(2.0, amount / 10, 420, 220)) for amount in range(11)]
        self.assertEqual(widths, sorted(widths))
        self.assertGreater(widths[-1], 3 * widths[0])
        self.assertNotEqual(shape.threads(2.0, 0, 420, 220), shape.threads(2.0, 1, 420, 220))

    def test_the_same_moment_always_draws_the_same_picture_and_time_twists_it(self):
        self.assertEqual(shape.threads(3.25, 0.6, 420, 220), shape.threads(3.25, 0.6, 420, 220))
        self.assertNotEqual(shape.threads(3.25, 0.6, 420, 220), shape.threads(3.5, 0.6, 420, 220))

    def test_tiny_boxes_and_empty_requests_draw_nothing(self):
        for args in ((119, 220), (420, 69), (0, 0), (-5, 100)):
            self.assertEqual(shape.threads(0, 1, *args), [])
        self.assertEqual(shape.threads(0, 1, 420, 220, count=0), [])
        self.assertEqual(shape.threads(0, 1, 420, 220, points=2), [])

    def test_ease_converges_without_overshooting_at_any_frame_rate(self):
        for start, target in ((0.0, 1.0), (1.0, 0.0), (0.3, 0.3)):
            for dt in (1 / 240, 1 / 30, 0.1, 5.0):
                value, elapsed = start, 0.0
                while elapsed < 3:
                    nxt = shape.ease(value, target, dt, 6)
                    self.assertLessEqual(abs(nxt - target), abs(value - target))
                    self.assertTrue(min(start, target) <= nxt <= max(start, target))
                    value, elapsed = nxt, elapsed + dt
                self.assertAlmostEqual(value, target, places=4)
        self.assertEqual(shape.ease(0.2, 1.0, 0, 6), 0.2)
        self.assertEqual(shape.ease(0.2, 1.0, -1, 6), 0.2)
        # Two half frames land where one whole frame does: the motion does not depend on the frame rate.
        self.assertAlmostEqual(shape.ease(shape.ease(0, 1, 0.05, 8), 1, 0.05, 8), shape.ease(0, 1, 0.1, 8))

    def test_tone_colors_come_from_the_palette(self):
        palette = {"base08": "#ff0000", "base0C": "#00ff00", "base0D": "#0000ff", "base0E": "#ffffff"}
        green, blue, red, white = (0, 1, 0), (0, 0, 1), (1, 0, 0), (1, 1, 1)
        self.assertEqual(shape.tone_colors("listening", palette), (green, white))
        self.assertEqual(shape.tone_colors("starting", palette), (green, white))
        self.assertEqual(shape.tone_colors("transcribing", palette), (blue, white))
        self.assertEqual(shape.tone_colors("error", palette), (red, white))
        self.assertEqual(shape.tone_colors("nonsense", palette), (green, white))

    def test_missing_or_broken_colors_fall_back_to_nord(self):
        nord = shape.tone_colors("error", {})
        self.assertEqual(nord, shape.tone_colors("error", {"base08": "red", "base0E": "#zzzzzz"}))
        self.assertEqual(nord, (shape.rgb("#bf616a"), shape.rgb("#b48ead")))
        self.assertEqual(shape.rgb("#88C0D0"), (0x88 / 255, 0xC0 / 255, 0xD0 / 255))
        self.assertEqual(shape.rgb(None), shape.rgb("#88c0d0"))


if __name__ == "__main__":
    unittest.main()
