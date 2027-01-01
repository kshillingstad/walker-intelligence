"""The orb's geometry and colors: no GTK, so it is tested without a display.

The orb is a bundle of light threads twisted around a figure of eight (the lemniscate of Gerono, x = sin s,
y = sin s cos s). Each thread is a helix around that centre line seen from the front: its offset along the line's
normal is r cos(phase + k s + twist t). The voice opens the bundle (r grows) and swells the figure a little; time
only turns the twist, so a given (t, amount) always draws the same picture.
"""
import math

MIN_WIDTH, MIN_HEIGHT = 120, 70  # below this a figure of eight reads as a smudge, so nothing is drawn
WIDTH, HEIGHT = 420, 220  # its own size, and the most it is given: every frame is drawn in full
MARGIN = 6
SPREAD = (0.035, 0.24)  # thread offset, in units of the figure's half width, when closed and fully open
TWIST = 0.35  # turns of the helix per second; slow enough to read as drifting light, not spinning
WINDS = 5  # helix turns along the whole figure
# Nord, as panel/theme.py falls back to; not imported from there, which reads the config when imported.
DEFAULTS = {"base08": "#bf616a", "base0C": "#88c0d0", "base0D": "#5e81ac", "base0E": "#b48ead"}
TONES = {"listening": ("base0C", "base0E"), "starting": ("base0C", "base0E"),
         "transcribing": ("base0D", "base0E"), "error": ("base08", "base0E")}


def clamp(x, low=0.0, high=1.0):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return low
    return low if not x >= low else min(x, high)  # NaN lands on low


def threads(t, amount, width, height, count=18, points=96):
    """count closed polylines of points (x, y) each, centred in a width x height box and inside it by MARGIN. The
    figure is fitted for a fully open bundle, so the centre line keeps its place while the threads spread."""
    if width < MIN_WIDTH or height < MIN_HEIGHT or count < 1 or points < 3:
        return []
    amount = clamp(amount)
    r = SPREAD[0] + (SPREAD[1] - SPREAD[0]) * amount
    grow = 0.86 + 0.14 * amount
    reach = SPREAD[1]  # grow <= 1 and r <= reach, so |x| <= 1 + reach and |y| <= 0.5 + reach before scaling
    scale = min((width / 2 - MARGIN) / (1 + reach), (height / 2 - MARGIN) / (0.5 + reach))
    cx, cy, turn = width / 2, height / 2, 2 * math.pi * TWIST * t
    line = []
    for k in range(points):
        s = 2 * math.pi * k / points
        dx, dy = math.cos(s), math.cos(2 * s)  # never both zero on this curve
        norm = math.hypot(dx, dy)
        line.append((grow * math.sin(s), grow * math.sin(s) * math.cos(s), -dy / norm, dx / norm, s))
    out = []
    for i in range(count):
        phase = 2 * math.pi * i / count
        ri = r * (0.6 + 0.4 * ((i * 0.618034) % 1))  # uneven radii so the bundle is not a perfect tube
        poly = []
        for x, y, nx, ny, s in line:
            off = ri * math.cos(phase + WINDS * s + turn)
            poly.append((cx + scale * (x + nx * off), cy + scale * (y + ny * off)))
        out.append(poly)
    return out


def ease(current, target, dt, rate):
    """Move current toward target as if pulled at rate per second: frame-rate independent, never past the target."""
    if dt <= 0 or rate <= 0:
        return current
    return target + (current - target) * math.exp(-rate * dt)


def rgb(color, fallback="#88c0d0"):
    """A #rrggbb string as a cairo (r, g, b) of 0..1; anything else as the fallback."""
    try:
        if isinstance(color, str) and len(color) == 7 and color[0] == "#":
            return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except ValueError:
        pass
    return rgb(fallback) if fallback else (0.5, 0.5, 0.5)


def tone_colors(tone, palette=None):
    """The two colors the threads blend between for a recording state; unknown states look like listening."""
    palette = palette or {}
    return tuple(rgb(palette.get(key), DEFAULTS[key]) for key in TONES.get(tone, TONES["listening"]))
