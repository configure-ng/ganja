"""Draw Ganja's artwork: the logo, the icons, the README banner and the TV's waiting screen.

Run from the project root after changing a drawing. Needs rsvg-convert, ImageMagick,
ffmpeg and the Noto Sans font:

    uv run --no-sync python scripts/draw_artwork.py [--still SECONDS FILE]
"""

import argparse
import math
import random
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "ganja" / "static"
BANNER = STATIC.parent.parent / "docs" / "images" / "banner.jpg"

WIDTH, HEIGHT = 1920, 1080
FPS = 30
# Everything that moves repeats a whole number of times in this many seconds, so
# the video loops without a jump.
LOOP_S = 16

INK = "#15111f"
YELLOW = "#ffd23f"
GREEN = "#5fdca6"
LEAF = "#4fb847"
LEAF_DARK = "#2f8a3a"
LEAF_LIGHT = "#8fe06a"
PINK = "#ff6fa8"


def wave(t: float, cycles: int, phase: float = 0.0) -> float:
    """A sine that fits `cycles` times into the loop."""
    return math.sin(2 * math.pi * (cycles * t / LOOP_S + phase))


# --- The singer ---


def leaflet(length: float, angle: float) -> str:
    """One saw-toothed finger of the leaf, pointing `angle` degrees from straight up."""
    teeth = max(5, round(length / 26))
    half = length * 0.15
    right = []
    for i in range(teeth):
        start, tip = 0.1 + 0.86 * i / teeth, 0.1 + 0.86 * (i + 0.95) / teeth
        at = lambda s: half * math.sin(math.pi * min(1, s) ** 0.8)  # noqa: E731
        right.append((at(start) * 0.8, -length * start))
        right.append((at((start + tip) / 2) * 1.2, -length * tip))
    points = [(0, 0), *right, (0, -length)]
    points += [(-x, y) for x, y in reversed(right)]
    outline = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    return (
        f'<g transform="rotate({angle:.2f})">'
        f'<polygon points="{outline}" fill="url(#leaf)" stroke="{INK}" stroke-width="7"'
        ' stroke-linejoin="round"/>'
        f'<line y1="-40" y2="{-length * 0.86:.1f}" stroke="{LEAF_LIGHT}" stroke-width="4"'
        ' stroke-linecap="round" opacity="0.7"/></g>'
    )


def limb(path: str, colour: str = LEAF_DARK) -> str:
    return (
        f'<path d="{path}" fill="none" stroke="{INK}" stroke-width="27" stroke-linecap="round"/>'
        f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="15" stroke-linecap="round"/>'
    )


def microphone(x: float, y: float, angle: float) -> str:
    return f"""<g transform="translate({x:.1f} {y:.1f}) rotate({angle:.1f})" stroke="{INK}" stroke-width="6">
      <path d="M-13 18 L13 18 L8 92 L-8 92 Z" fill="#4a4060"/>
      <circle r="27" fill="#d9d3e6"/>
      <path d="M-24 -9 H24 M-26 4 H26 M-9 -24 V24 M7 -25 V25" stroke="#8d83a6" stroke-width="3"/>
      <rect x="-19" y="17" width="38" height="11" rx="4" fill="{YELLOW}"/></g>"""


def face(mouth: float, look: float, lid: float) -> str:
    """Sleepy red eyes over a mouth open by `mouth` (0-1)."""
    eyes = ""
    for side in (-1, 1):
        x = side * 38
        eyes += f"""<g transform="translate({x} -22)">
          <clipPath id="eye{side + 1}"><ellipse rx="30" ry="32"/></clipPath>
          <ellipse rx="30" ry="32" fill="#ffe3e3"/>
          <g clip-path="url(#eye{side + 1})">
            <path d="M-30 6 q10 -3 14 4 M-28 16 q9 -2 12 3 M30 4 q-9 -1 -13 6 M28 17 q-7 -3 -12 2"
              fill="none" stroke="#e8505b" stroke-width="3"/>
            <circle cx="{look * 9:.1f}" cy="9" r="13" fill="{INK}"/>
            <circle cx="{look * 9 + 5:.1f}" cy="6" r="4" fill="#fff"/>
            <rect x="-32" y="-34" width="64" height="{34 + lid:.1f}" fill="{LEAF_DARK}"/>
            <line x1="-32" x2="32" y1="{lid:.1f}" y2="{lid:.1f}" stroke="{INK}" stroke-width="6"/>
          </g>
          <ellipse rx="30" ry="32" fill="none" stroke="{INK}" stroke-width="6"/></g>"""
    ry = 7 + 27 * mouth
    return f"""{eyes}
      <ellipse cx="-66" cy="24" rx="15" ry="9" fill="{PINK}" opacity="0.65"/>
      <ellipse cx="66" cy="24" rx="15" ry="9" fill="{PINK}" opacity="0.65"/>
      <clipPath id="mouth"><ellipse cy="46" rx="33" ry="{ry:.1f}"/></clipPath>
      <ellipse cy="46" rx="33" ry="{ry:.1f}" fill="#7a1533"/>
      <ellipse cy="{50 + ry * 0.75:.1f}" rx="22" ry="15" fill="{PINK}" clip-path="url(#mouth)"/>
      <ellipse cy="46" rx="33" ry="{ry:.1f}" fill="none" stroke="{INK}" stroke-width="6"/>"""


def leaf_head(sway: float, mouth: float, look: float = 0.0, lid: float = 1.0) -> str:
    leaflets = "".join(
        leaflet(length, angle + sway * (4 + abs(angle) / 22))
        # Back to front, so the tall middle one ends up on top.
        for angle, length in (
            (-122, 150), (122, 150), (-82, 225), (82, 225), (-42, 285), (42, 285), (0, 325),
        )
    )  # fmt: skip
    return f"""{leaflets}
      <circle r="98" fill="url(#cheek)" stroke="{INK}" stroke-width="7"/>
      {face(mouth, look, lid)}"""


def singer(t: float) -> str:
    """The leaf, giving it everything."""
    beat = abs(wave(t, 8))
    sway = wave(t, 4)
    singing = 0.25 + 0.75 * abs(wave(t, 20)) * (0.55 + 0.45 * wave(t, 4, 0.2))
    arm = wave(t, 8, 0.1) * 26
    lid = -2 + 7 * wave(t, 2)
    legs = ""
    for side in (-1, 1):
        x, lift = side * 50, 12 * max(0, side * sway)
        legs += limb(f"M{side * 18} 150 Q{side * 34} 205 {x} {262 - lift:.1f}")
        legs += (
            f'<path d="M{x - 20} {252 - lift:.1f} h38 q34 6 34 32 h-72 Z" fill="{PINK}"'
            f' stroke="{INK}" stroke-width="6" stroke-linejoin="round"'
            f' transform="{"" if side > 0 else f"translate({2 * x} 0) scale(-1 1)"}"/>'
        )
    return f"""<g transform="translate(0 {-10 * beat:.1f})">
      {legs}
      <g transform="rotate({5 * sway:.2f} 0 150)">
        {limb("M0 70 L0 160")}
        {leaf_head(sway, singing, look=sway, lid=lid)}
        {limb(f"M84 62 Q170 {90 + arm * 0.3:.1f} {205 + arm * 0.5:.1f} {10 - arm:.1f}")}
        <circle cx="{205 + arm * 0.5:.1f}" cy="{10 - arm:.1f}" r="19" fill="{LEAF}" stroke="{INK}" stroke-width="6"/>
        {microphone(-42, 92, 32)}
        {limb("M-84 62 Q-150 150 -78 146")}
        <circle cx="-74" cy="145" r="19" fill="{LEAF}" stroke="{INK}" stroke-width="6"/>
      </g></g>"""


# --- The backing singers: what the leaf is thinking about ---


def snack_face(mouth: float) -> str:
    return f"""<g stroke="{INK}" stroke-width="5" stroke-linecap="round">
      <path d="M-30 -8 q8 -10 16 0 M14 -8 q8 -10 16 0" fill="none"/>
      <ellipse cy="16" rx="11" ry="{4 + 10 * mouth:.1f}" fill="#7a1533"/></g>"""


def snack_legs(y: float) -> str:
    return (
        f'<path d="M-20 {y} v34 h-14 M20 {y} v34 h14" fill="none" stroke="{INK}"'
        ' stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/>'
    )


def cookie() -> str:
    chips = "".join(
        f'<circle cx="{x}" cy="{y}" r="{r}" fill="#5b3420"/>'
        for x, y, r in ((-44, -36, 10), (8, -50, 11), (48, -26, 9), (-52, 24, 9), (46, 34, 11),
                        (-18, 52, 9))
    )  # fmt: skip
    return f"""{snack_legs(68)}<circle r="74" fill="#d99a55" stroke="{INK}" stroke-width="7"/>{chips}"""


def pizza() -> str:
    return f"""{snack_legs(66)}
      <path d="M-84 -62 L84 -62 L4 88 Q0 94 -4 88 Z" fill="{YELLOW}" stroke="{INK}" stroke-width="7" stroke-linejoin="round"/>
      <path d="M-92 -66 Q0 -108 92 -66 Q88 -40 70 -50 Q0 -78 -70 -50 Q-88 -40 -92 -66 Z" fill="#c67b3a" stroke="{INK}" stroke-width="7" stroke-linejoin="round"/>
      <g fill="#e8505b"><circle cx="-46" cy="-34" r="12"/><circle cx="48" cy="-32" r="12"/><circle cx="2" cy="52" r="11"/></g>"""


def doughnut() -> str:
    sprinkles = "".join(
        f'<rect x="-9" y="-3" width="18" height="6" rx="3" fill="{colour}"'
        f' transform="rotate({angle}) translate(56 0) rotate({angle * 2})"/>'
        for angle, colour in zip(range(10, 370, 40), (YELLOW, GREEN, "#fff", "#86bdff") * 3)
    )
    return f"""{snack_legs(68)}
      <circle r="76" fill="#d99a55" stroke="{INK}" stroke-width="7"/>
      <circle r="64" fill="{PINK}"/>{sprinkles}"""


def snacks(t: float) -> str:
    drawn = ""
    for i, (body, x) in enumerate(((cookie(), 235), (pizza(), 440), (doughnut(), 645))):
        hop = 26 * abs(wave(t, 8, i / 6))
        tilt = 7 * wave(t, 4, i / 6)
        mouth = max(0.0, wave(t, 8, i / 6))
        drawn += f"""<ellipse cx="{x}" cy="878" rx="{74 - hop * 0.6:.1f}" ry="12" fill="#000" opacity="0.35"/>
          <g transform="translate({x} {772 - hop:.1f}) rotate({tilt:.2f})">{body}{snack_face(mouth)}</g>"""
    return drawn


# --- The room ---


def disco_ball(t: float) -> str:
    tiles = ""
    for row in range(-4, 5):
        y = row * 15
        reach = math.sqrt(max(0, 70**2 - y**2))
        for column in range(12):
            angle = math.pi * ((column + (t / LOOP_S) * 12) % 12) / 12 - math.pi / 2
            shine = 0.25 + 0.75 * abs(math.sin(angle * 3 + row))
            tiles += (
                f'<rect x="{reach * math.sin(angle) - 7 * math.cos(angle):.1f}" y="{y - 6}"'
                f' width="{14 * math.cos(angle):.1f}" height="12" fill="#fff" opacity="{shine:.2f}"/>'
            )
    return f"""<line x1="960" y1="0" x2="960" y2="80" stroke="{INK}" stroke-width="8"/>
      <g transform="translate(960 145)"><circle r="74" fill="#8d83a6" stroke="{INK}" stroke-width="7"/>{tiles}</g>"""


def light_spots(t: float) -> str:
    """What the ball throws on the wall, drifting round."""
    rng = random.Random(4)
    spots = ""
    for _ in range(46):
        x, y, colour = (
            rng.random(),
            rng.uniform(40, 800),
            rng.choice((YELLOW, PINK, GREEN, "#86bdff")),
        )
        across = ((x + t / LOOP_S) % 1) * (WIDTH + 200) - 100
        spots += f'<ellipse cx="{across:.1f}" cy="{y:.1f}" rx="19" ry="12" fill="{colour}" opacity="0.3"/>'
    return spots


def haze(t: float) -> str:
    rng = random.Random(11)
    clouds = ""
    for _ in range(12):
        age = (rng.random() + t / LOOP_S) % 1
        x = rng.uniform(100, WIDTH - 100) + 90 * wave(t, 1, rng.random())
        size = 180 + 300 * age
        clouds += (
            f'<ellipse cx="{x:.1f}" cy="{960 - 900 * age:.1f}" rx="{size:.1f}" ry="{size * 0.55:.1f}"'
            f' fill="url(#haze)" opacity="{0.5 * math.sin(math.pi * age):.3f}"/>'
        )
    return clouds


def notes(t: float) -> str:
    drawn = ""
    for i in range(6):
        age = (i / 6 + 2 * t / LOOP_S) % 1
        x = 1400 - 210 * age + 26 * math.sin(age * 9 + i)
        y = 590 - 330 * age
        colour = (YELLOW, PINK, GREEN)[i % 3]
        drawn += f"""<g transform="translate({x:.1f} {y:.1f}) rotate({14 * math.sin(age * 7 + i):.1f})" opacity="{math.sin(math.pi * age):.2f}">
          <path d="M10 0 V-58 Q30 -52 34 -28" fill="none" stroke="{colour}" stroke-width="8" stroke-linecap="round"/>
          <ellipse rx="15" ry="11" fill="{colour}" transform="rotate(-18)"/></g>"""
    return drawn


DEFS = f"""<defs>
  <linearGradient id="leaf" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="{LEAF_DARK}"/><stop offset="1" stop-color="{LEAF_LIGHT}"/></linearGradient>
  <radialGradient id="cheek"><stop offset="0" stop-color="{LEAF_LIGHT}"/><stop offset="1" stop-color="{LEAF}"/></radialGradient>
  <radialGradient id="haze"><stop offset="0" stop-color="#c9f7cf" stop-opacity="0.5"/><stop offset="1" stop-color="#c9f7cf" stop-opacity="0"/></radialGradient>
  <radialGradient id="wall" cx="0.5" cy="0.4" r="0.75"><stop offset="0" stop-color="#4b3480"/><stop offset="1" stop-color="#1b1430"/></radialGradient>
  <linearGradient id="beam" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff3c4" stop-opacity="0.5"/><stop offset="1" stop-color="#fff3c4" stop-opacity="0.06"/></linearGradient>
  <linearGradient id="floor" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6b3f7d"/><stop offset="1" stop-color="#241733"/></linearGradient>
  <linearGradient id="curtain"><stop offset="0" stop-color="#7a1f4f"/><stop offset="0.5" stop-color="#a92f66"/><stop offset="1" stop-color="#5d173d"/></linearGradient>
</defs>"""


def curtains() -> str:
    folds = ""
    for i in range(3):
        for x in (i * 46, WIDTH - (i + 1) * 46):
            folds += f'<rect x="{x}" width="47" height="{880 - i * 6}" fill="url(#curtain)"/>'
    return folds


def scene(t: float) -> str:
    beam = 40 * wave(t, 2)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}">{DEFS}
      <rect width="{WIDTH}" height="{HEIGHT}" fill="url(#wall)"/>
      {light_spots(t)}{disco_ball(t)}{curtains()}
      <rect y="830" width="{WIDTH}" height="250" fill="url(#floor)"/>
      <rect y="826" width="{WIDTH}" height="8" fill="{YELLOW}" opacity="0.5"/>
      <polygon points="{1600 + beam:.0f},-20 {1680 + beam:.0f},-20 1870,900 1290,900" fill="url(#beam)"/>
      <ellipse cx="1580" cy="900" rx="290" ry="46" fill="#fff3c4" opacity="0.35"/>
      {snacks(t)}
      <ellipse cx="1580" cy="904" rx="120" ry="18" fill="#000" opacity="0.4"/>
      <g transform="translate(1580 610)">{singer(t)}</g>
      {notes(t)}{haze(t)}</svg>"""


# --- The sign ---

_LETTERS = (  # Tube by tube, 100 wide and 140 high.
    "M92 30 Q76 4 48 6 Q8 10 8 70 Q8 134 52 134 Q92 134 92 82 H56",
    "M6 134 L50 6 L94 134 M24 92 H76",
    "M10 134 V6 L90 134 V6",
    "M34 6 H88 M66 6 V96 Q66 134 36 134 Q8 134 8 100",
    "M6 134 L50 6 L94 134 M24 92 H76",
)


def neon(path: str, colour: str, width: float) -> str:
    stroke = 'fill="none" stroke-linecap="round" stroke-linejoin="round"'
    return "".join(
        f'<path d="{path}" {stroke} stroke="{c}" stroke-width="{width * w}" opacity="{o}"/>'
        for c, w, o in ((INK, 2.5, 1), (colour, 1.7, 0.35), (colour, 1, 1), ("#fff", 0.3, 0.9))
    )


def logo() -> str:
    letters = "".join(
        f'<g transform="translate({700 + i * 262} 270) scale(2.05)">'
        f"{neon(path, (GREEN, YELLOW, GREEN, YELLOW, GREEN)[i], 13)}</g>"
        for i, path in enumerate(_LETTERS)
    )
    tag = "".join(
        f'<text x="1322" y="{y}" text-anchor="middle" font-family="Noto Sans" font-weight="900"'
        f' font-size="74" fill="#fff" stroke="{INK}" stroke-width="22" stroke-linejoin="round"'
        f' paint-order="stroke">{line}</text>'
        for y, line in ((690, "Genuinely Awesome Neural"), (785, "Joysound Alternative"))
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 1024">{DEFS}
      <g transform="translate(350 560) scale(1.12) rotate(-6)">{leaf_head(0, 0.85)}{microphone(62, 104, -38)}</g>
      {letters}{tag}</svg>"""


def icon() -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">{DEFS}
      <rect x="10" y="10" width="492" height="492" rx="96" fill="#2e2642" stroke="{INK}" stroke-width="16"/>
      <g transform="translate(256 322) scale(0.86)">{leaf_head(0, 0.9)}{microphone(62, 104, -38)}</g></svg>"""


# --- Output ---


def rasterize(svg: str, path: Path, width: int, height: int) -> None:
    command = ["rsvg-convert", "-w", str(width), "-h", str(height), "-o", str(path)]
    subprocess.run(command, input=svg.encode(), check=True)


def write_icons(tmp: Path) -> None:
    icons = STATIC / "icons"
    rasterize(icon(), icons / "logo.png", 256, 256)
    images = STATIC / "images"
    # The browser tab's copy, as not every browser takes an SVG there.
    rasterize((images / "app-icon.svg").read_text(), images / "app-icon.png", 256, 256)
    big = tmp / "icon.png"
    rasterize(icon(), big, 1024, 1024)
    sizes = "icon:auto-resize=256,128,96,64,48,32,24,16"
    subprocess.run(
        ["magick", big, "-resize", "256x256", "-define", sizes, icons / "logo.ico"], check=True
    )
    # An .icns file is a list of PNGs, each behind a type code and its length.
    chunks = b""
    for code, size in (
        (b"icp4", 16),
        (b"icp5", 32),
        (b"ic07", 128),
        (b"ic08", 256),
        (b"ic09", 512),
    ):
        png = tmp / f"{size}.png"
        rasterize(icon(), png, size, size)
        chunks += code + struct.pack(">I", png.stat().st_size + 8) + png.read_bytes()
    (icons / "logo.icns").write_bytes(b"icns" + struct.pack(">I", len(chunks) + 8) + chunks)


def write_video(tmp: Path) -> None:
    frames = range(LOOP_S * FPS)
    with ThreadPoolExecutor() as pool:
        list(
            pool.map(
                lambda n: rasterize(scene(n / FPS), tmp / f"{n:04}.png", WIDTH, HEIGHT), frames
            )
        )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%04d.png"),
         "-c:v", "libx264", "-preset", "veryslow", "-crf", "27", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(STATIC / "video" / "leaf_karaoke.mp4")],
        check=True,
    )  # fmt: skip


def write_banner(tmp: Path) -> None:
    back, sign = tmp / "back.png", tmp / "sign.png"
    rasterize(scene(5.4), back, 1280, 720)
    rasterize(logo(), sign, 520, 260)
    subprocess.run(
        [
            "magick",
            back,
            sign,
            "-gravity",
            "center",
            "-geometry",
            "-20-20",
            "-composite",
            "-quality",
            "90",
            BANNER,
        ],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--still", nargs=2, help="Only draw the waiting screen at a moment")
    args = parser.parse_args()
    if args.still:
        rasterize(scene(float(args.still[0])), Path(args.still[1]), WIDTH, HEIGHT)
        return
    with tempfile.TemporaryDirectory() as tmp:
        rasterize(logo(), STATIC / "images" / "logo.png", 2048, 1024)
        write_icons(Path(tmp))
        write_banner(Path(tmp))
        write_video(Path(tmp))


if __name__ == "__main__":
    main()
