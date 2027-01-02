"""The focus-mode orb and the ordinary window's level meter.

Both draw only their own small area with cairo and only animate while something moves: a frame-clock tick runs while
they fade, follow the voice or settle, and is removed once they are still, faded out, unmapped or hidden. They
redraw at most 30 times a second. With the desktop's animations off they never tick: each change is one redraw of
a still picture. The voice level arrives about ten times a second; easing between those readings is what makes it
move smoothly, so the caller only ever sets values.
"""
import cairo
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from panel import orb_shape as shape, theme

FRAME = 1 / 30 - 0.002  # a little slack so a 60 Hz clock draws every other frame, not every third


class Lazy(Gtk.DrawingArea):
    """A drawing area that ticks only while advance() says it is still moving."""

    def __init__(self, width, height, palette=None):
        super().__init__(accessible_role=Gtk.AccessibleRole.PRESENTATION, can_target=False, focusable=False)
        self.palette = palette or theme.COLORS
        self.tick, self.last, self.drawn = 0, None, 0.0
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_draw_func(self.draw)
        self.connect("map", lambda *_: self.wake())
        self.connect("unmap", lambda *_: self.wake())  # hiding it or its window unmaps it

    def animated(self):
        return bool(self.get_settings().get_property("gtk-enable-animations"))

    def wake(self):
        """Something changed: tick if it will move and can be seen, else draw the still picture once. Unseen, it
        jumps to the end, so a stale orb cannot flash up when the window comes back."""
        if not self.animated() or not self.get_mapped():
            self.sleep()
            self.settle()
            self.queue_draw()
        elif not self.tick and self.moving():
            self.last = None
            self.tick = self.add_tick_callback(self.step)

    def sleep(self):
        if self.tick:
            self.remove_tick_callback(self.tick)
            self.tick = 0

    def step(self, _widget, clock):
        now = clock.get_frame_time() / 1e6
        dt = min(now - self.last, 0.1) if self.last is not None else 0.0  # a stall must not jump the animation
        self.last = now
        if not self.animated():
            self.tick = 0
            self.settle()
            self.queue_draw()
            return False
        self.advance(dt)
        if not self.moving():
            self.tick = 0  # returning False removes the callback: it must not be removed again
            self.queue_draw()
            return False
        if now - self.drawn >= FRAME:
            self.drawn = now
            self.queue_draw()
        return True

    def moving(self):
        raise NotImplementedError

    def advance(self, dt):
        raise NotImplementedError

    def settle(self):
        """Jump to where the animation would end, for desktops with animations off."""
        raise NotImplementedError


class Orb(Lazy):
    """Threads of light around a figure of eight that open with the voice. Tones: off, starting, listening,
    transcribing, error. Any tone but off fades it in; off fades it out, and a faded orb draws nothing."""
    OPEN = {"starting": 0.12, "transcribing": 0.22, "error": 0.08}  # how open the bundle rests without a voice

    def __init__(self, palette=None):
        super().__init__(shape.WIDTH, shape.HEIGHT, palette)
        self.tone, self.lit, self.level = "off", "listening", 0.0
        self.amount, self.fade, self.t = 0.0, 0.0, 0.0

    def set_tone(self, tone):
        tone = tone if tone in self.OPEN or tone in ("off", "listening") else "off"
        if tone != self.tone:
            self.tone = tone
            if tone != "off":
                self.lit = tone  # fading out keeps the colors it had
            self.wake()

    def set_level(self, level):
        level = shape.clamp(level)
        if level != self.level:
            self.level = level
            self.wake()

    def target(self):
        if self.tone == "listening":
            return self.level
        return self.OPEN.get(self.tone, self.amount)

    def moving(self):
        return self.tone != "off" or self.fade > 0

    def advance(self, dt):
        self.t += dt
        opening = self.target() > self.amount
        self.amount = shape.ease(self.amount, self.target(), dt, 14 if opening else 5)  # quick to open, slow to close
        self.fade = shape.ease(self.fade, 0.0 if self.tone == "off" else 1.0, dt, 4)
        if self.tone == "off" and self.fade < 0.01:
            self.fade = 0.0

    def settle(self):
        self.amount = self.target() if self.tone != "off" else self.amount
        self.fade = 0.0 if self.tone == "off" else 1.0
        self.t = 0.0  # a still figure, the same each time

    def draw(self, _area, cr, width, height):
        if self.fade <= 0:
            return
        lines = shape.threads(self.t, self.amount, width, height, points=max(120, min(width // 3, 240)))  # smooth
        if not lines:
            return
        a, b = shape.tone_colors(self.lit, self.palette)
        cr.set_operator(cairo.OPERATOR_ADD)  # crossings brighten, as light does
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        last = max(len(lines) - 1, 1)
        for i, line in enumerate(lines):
            mix = i / last
            color = tuple(p + (q - p) * mix for p, q in zip(a, b))
            alpha = self.fade * (0.22 + 0.18 * self.amount) * (0.55 + 0.45 * ((i * 7) % len(lines)) / len(lines))
            cr.move_to(*line[0])
            for point in line[1:]:
                cr.line_to(*point)
            cr.close_path()
            for wide, share in ((3.2, 0.22), (1.1, 1.0)):  # a soft halo under a fine core
                cr.set_line_width(wide)
                cr.set_source_rgba(*color, alpha * share)
                cr.stroke_preserve()
            cr.new_path()


class Meter(Lazy):
    """A thin level bar for beside the mic: shows while active, eases back to empty when it is not."""

    def __init__(self, palette=None):
        super().__init__(64, 6, palette)
        self.active, self.level, self.shown = False, 0.0, 0.0

    def set_active(self, active):
        if bool(active) != self.active:
            self.active = bool(active)
            self.wake()
            self.queue_draw()  # the track appears or goes at once

    def set_level(self, level):
        level = shape.clamp(level)
        if level != self.level:
            self.level = level
            self.wake()

    def target(self):
        return self.level if self.active else 0.0

    def moving(self):
        return abs(self.shown - self.target()) > 0.005

    def advance(self, dt):
        self.shown = shape.ease(self.shown, self.target(), dt, 12)
        if not self.moving():
            self.shown = self.target()

    def settle(self):
        self.shown = self.target()

    def draw(self, _area, cr, width, height):
        if not self.active and self.shown <= 0:
            return
        radius = min(height / 2, 3)

        def bar(w):
            cr.new_sub_path()
            cr.arc(radius, height / 2, radius, 1.5708, 4.7124)
            cr.arc(max(w - radius, radius), height / 2, radius, -1.5708, 1.5708)
            cr.close_path()

        if self.active:
            bar(width)
            cr.set_source_rgba(*shape.rgb(self.palette.get("base02"), "#434c5e"), 1)
            cr.fill()
        if self.shown > 0:
            bar(max(width * self.shown, 2 * radius))
            cr.set_source_rgba(*shape.rgb(self.palette.get("base0C")), 1)
            cr.fill()
