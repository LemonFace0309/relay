#!/usr/bin/env python3
"""Makes a video of a tour of Relay for Mac, from the captures the app wrote of its own windows.

A shell on a Mac with no one at its screen can't record the screen, so Relay for Mac draws its windows itself
(DevelopmentSnapshots, RELAY_FOR_MAC_SNAPSHOT_VIDEO=1) while a tour drives it (SetupTour, RELAY_FOR_MAC_SETUP_TOUR=video
or video-pair) and logs where its pointer moves and clicks. This puts each capture on a desktop with a menu bar, at the
moment it was taken, draws the pointer and its clicks over it, and encodes the whole with ffmpeg.

    python3 scripts/tour-video.py <captures folder> <out.mp4> [--appearance light|dark]

It needs Pillow (Homebrew's python3 has it with `pip install pillow`), ffmpeg, and swift, which draws the pointer and
the menu bar's symbols as macOS does. DEVELOPING.md has the whole recipe.
"""
import argparse
import bisect
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

MENU = 24  # the menu bar's height, in points
SYMBOLS = """
import AppKit
_ = NSApplication.shared
let out = URL(fileURLWithPath: CommandLine.arguments[1])
func save(_ image: NSImage, _ name: String) {
    let size = NSSize(width: max(1, image.size.width.rounded(.up)), height: max(1, image.size.height.rounded(.up)))
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = size
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    image.draw(in: NSRect(origin: .zero, size: size))
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: out.appending(path: name + ".png"))
}
save(NSCursor.arrow.image, "cursor")
print(NSCursor.arrow.hotSpot.x, NSCursor.arrow.hotSpot.y)
for (symbol, points) in [("macmini", 15.0), ("wifi", 13.5), ("switch.2", 13.5)] {
    for (tone, color) in [("dark", NSColor.black), ("light", NSColor.white)] {
        let configuration = NSImage.SymbolConfiguration(pointSize: points, weight: .medium)
            .applying(NSImage.SymbolConfiguration(paletteColors: [color]))
        save(NSImage(systemSymbolName: symbol, accessibilityDescription: nil)!.withSymbolConfiguration(configuration)!,
             symbol + "-" + tone)
    }
}
"""


def ease(u):
    u = min(max(u, 0.0), 1.0)
    return 4 * u * u * u if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def font(size, bold=False):
    """SF Pro, the system's, at a weight."""
    for path in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        if os.path.exists(path):
            face = ImageFont.truetype(path, size)
            try:
                names = [n.decode() if isinstance(n, bytes) else n for n in face.get_variation_names()]
                wanted = "Semibold" if bold else "Regular"
                if wanted in names:
                    face.set_variation_by_name(wanted)
            except Exception:
                pass
            return face
    return ImageFont.load_default()


class Video:
    def __init__(self, folder, appearance, fps, width, height, scale):
        self.folder = Path(folder)
        self.dark = appearance == "dark"
        self.fps, self.w, self.h, self.s = fps, width, height, scale
        self.frames = [json.loads(line) for line in (self.folder / "frames.jsonl").read_text().splitlines() if line]
        self.frames.sort(key=lambda f: f["t"])
        self.times = [f["t"] for f in self.frames]
        tour = self.folder / "tour.jsonl"
        self.events = [json.loads(line) for line in tour.read_text().splitlines() if line] if tour.exists() else []
        start = next((e["t"] for e in self.events if e["kind"] == "start"), self.times[0])
        end = next((e["t"] for e in self.events if e["kind"] == "end"), self.times[-1])
        self.t0, self.t1 = start - 0.4, min(end + 1.4, self.times[-1])
        self.cache = {}
        self.assets = self.draw_assets()
        self.wallpaper = self.draw_wallpaper()
        self.settings_height = max((w["h"] for f in self.frames for w in f["windows"] if self.kind(w) == "settings"),
                                   default=0)
        self.places = {}
        self.pointer = self.plan_pointer()

    # Pictures

    def px(self, points):
        return int(round(points * self.s))

    def draw_assets(self):
        folder = Path(tempfile.mkdtemp(prefix="tour-video-"))
        script = folder / "symbols.swift"
        script.write_text(SYMBOLS)
        said = subprocess.run(["swift", str(script), str(folder)], capture_output=True, text=True, check=True).stdout
        hot = [float(v) for v in said.split()[:2]]
        tone = "light" if self.dark else "dark"
        load = lambda name: Image.open(folder / (name + ".png")).convert("RGBA")
        return {"cursor": load("cursor"), "hotspot": hot, "relay": load("macmini-" + tone),
                "wifi": load("wifi-" + tone), "control": load("switch.2-" + tone)}

    def draw_wallpaper(self):
        w, h = self.px(self.w), self.px(self.h)
        small = Image.new("RGB", (64, 40))
        a, b, c = ((26, 30, 41), (44, 40, 60), (30, 46, 64)) if self.dark else ((206, 219, 238), (232, 226, 242),
                                                                                  (214, 232, 236))
        for y in range(40):
            for x in range(64):
                u, v = x / 63, y / 39
                glow = math.exp(-((u - 0.7) ** 2 + (v - 0.25) ** 2) * 4)
                color = [int((a[i] * (1 - u) + b[i] * u) * (1 - v * 0.35) + c[i] * v * 0.35) for i in range(3)]
                color = [min(255, int(color[i] + glow * (14 if self.dark else 10))) for i in range(3)]
                small.putpixel((x, y), tuple(color))
        return small.resize((w, h), Image.BICUBIC).filter(ImageFilter.GaussianBlur(self.px(6)))

    def menubar(self, open_panel, clock="Mon Dec 1  9:41 AM"):
        """The menu bar: translucent over the desktop, Relay's icon among the others and the time."""
        key = ("menubar", open_panel)
        if key in self.cache:
            return self.cache[key]
        bar = Image.new("RGBA", (self.px(self.w), self.px(MENU)), (0, 0, 0, 70) if self.dark else (255, 255, 255, 120))
        draw = ImageDraw.Draw(bar)
        ink = (255, 255, 255, 235) if self.dark else (0, 0, 0, 225)
        face = font(self.px(13), bold=False)
        right = self.px(self.w - 14)
        text_w = draw.textlength(clock, font=face)
        draw.text((right - text_w, self.px(MENU / 2)), clock, font=face, fill=ink, anchor="lm")
        x = right - text_w - self.px(18)
        for name in ("control", "wifi"):
            icon = self.assets[name]
            x -= icon.width
            bar.alpha_composite(icon, (int(x), (bar.height - icon.height) // 2))
            x -= self.px(16)
        relay = self.assets["relay"]
        x -= relay.width
        if open_panel:
            pad = self.px(6)
            draw.rounded_rectangle((x - pad, self.px(2), x + relay.width + pad, bar.height - self.px(2)),
                                   radius=self.px(5), fill=(255, 255, 255, 60) if self.dark else (0, 0, 0, 30))
        bar.alpha_composite(relay, (int(x), (bar.height - relay.height) // 2))
        self.relay_x = (x + relay.width / 2) / self.s
        self.cache[key] = bar
        return bar

    def rounded(self, size, radius):
        key = ("mask", size, radius)
        if key not in self.cache:
            mask = Image.new("L", size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
            self.cache[key] = mask
        return self.cache[key]

    def shadow(self, size, radius):
        """A window's shadow on the desktop: soft and wide, and tight under its edge."""
        key = ("shadow", size, radius)
        if key not in self.cache:
            margin = self.px(60)
            alpha = Image.new("L", (size[0] + 2 * margin, size[1] + 2 * margin), 0)
            draw = ImageDraw.Draw(alpha)
            draw.rounded_rectangle((margin, margin + self.px(14), margin + size[0], margin + size[1] + self.px(14)),
                                   radius=radius, fill=110 if self.dark else 70)
            wide = alpha.filter(ImageFilter.GaussianBlur(self.px(24)))
            tight = Image.new("L", alpha.size, 0)
            ImageDraw.Draw(tight).rounded_rectangle((margin, margin + self.px(1), margin + size[0],
                                                     margin + size[1] + self.px(1)), radius=radius,
                                                    fill=120 if self.dark else 60)
            tight = tight.filter(ImageFilter.GaussianBlur(self.px(1.5)))
            self.cache[key] = (ImageChops.lighter(wide, tight), margin)
        return self.cache[key]

    def edge(self, size, radius):
        """A window's hairline, as macOS draws one around every window."""
        key = ("edge", size, radius)
        if key not in self.cache:
            edge = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(edge).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius,
                                                   outline=(255, 255, 255, 40) if self.dark else (0, 0, 0, 38),
                                                   width=max(1, self.px(0.5)))
            self.cache[key] = edge
        return self.cache[key]

    def image(self, name):
        if name not in self.cache:
            if len([k for k in self.cache if isinstance(k, str)]) > 12:
                for k in [k for k in self.cache if isinstance(k, str)][:6]:
                    del self.cache[k]
            self.cache[name] = Image.open(self.folder / name).convert("RGB")
        return self.cache[name]

    # Where things are

    @staticmethod
    def kind(window):
        if window.get("sheet"):
            return "sheet"
        return {"Set Up Relay": "setup", "Panel": "panel", "Settings": "settings", "Macs": "settings",
                "General": "settings"}.get(window["title"], "other")

    def place(self, window, frame):
        """A window's top left on the desktop, in points."""
        kind = self.kind(window)
        if kind == "panel":
            self.menubar(True)
            x = min(self.relay_x - 18, self.w - window["w"] - 8)
            return x, MENU + 5
        if kind == "settings":
            room = self.h - MENU
            return (self.w - window["w"]) / 2, MENU + max(16, (room - self.settings_height) / 2)
        if kind == "sheet":
            parent = next((w for w in frame["windows"] if self.kind(w) == "settings"), None)
            if parent:
                px, py = self.place(parent, frame)
                return px + window["x"] - parent["x"], py + (parent["y"] + parent["h"]) - (window["y"] + window["h"])
        return (self.w - window["w"]) / 2, MENU + (self.h - MENU - window["h"]) / 2

    def frame_at(self, t):
        index = bisect.bisect_right(self.times, t) - 1
        return self.frames[max(0, index)]

    def where(self, event):
        """An event's point on the desktop: its window's place, from the captures around it, plus the point."""
        index = bisect.bisect_left(self.times, event["t"])
        order = list(range(index, len(self.frames))) + list(range(index - 1, -1, -1))
        for i in order[:400]:
            frame = self.frames[i]
            for window in frame["windows"]:
                if self.kind(window) == event["window"]:
                    x, y = self.place(window, frame)
                    return x + event["x"], y + event["y"]
        return self.w / 2, self.h / 2

    def plan_pointer(self):
        """The pointer's path: each move from where it was, eased, and each click, in desktop points."""
        moves, clicks, at = [], [], (self.w / 2 + 140, self.h / 2 + 170)
        moves.append((self.t0, 0.0, at, at))
        for event in self.events:
            if event["kind"] == "move":
                to = self.where(event)
                moves.append((event["t"], event.get("d", 0.6), self.position(moves, event["t"]), to))
            elif event["kind"] == "click":
                clicks.append((event["t"], self.where(event)))
            elif event["kind"] == "pointer":
                to = self.where(event)
                moves.append((event["t"], 0.0, to, to))
        return moves, clicks

    @staticmethod
    def position(moves, t):
        current = moves[0][3]
        for start, duration, origin, to in moves:
            if t < start:
                break
            if duration <= 0 or t >= start + duration:
                current = to
            else:
                u = ease((t - start) / duration)
                current = (origin[0] + (to[0] - origin[0]) * u, origin[1] + (to[1] - origin[1]) * u)
        return current

    # Drawing

    def caption_at(self, t):
        text, since = "", None
        for event in self.events:
            if event["kind"] == "caption" and event["t"] <= t:
                text, since = event.get("text") or "", event["t"]
        return text, since

    def caption(self, text):
        key = ("caption", text)
        if key not in self.cache:
            face = font(self.px(15), bold=True)
            pad_x, pad_y = self.px(18), self.px(10)
            width = int(ImageDraw.Draw(Image.new("L", (1, 1))).textlength(text, font=face))
            pill = Image.new("RGBA", (width + 2 * pad_x, self.px(15) + 2 * pad_y + self.px(4)), (0, 0, 0, 0))
            draw = ImageDraw.Draw(pill)
            draw.rounded_rectangle((0, 0, pill.width - 1, pill.height - 1), radius=pill.height // 2,
                                   fill=(20, 20, 22, 205))
            draw.text((pill.width / 2, pill.height / 2), text, font=face, fill=(255, 255, 255, 255), anchor="mm")
            self.cache[key] = pill
        return self.cache[key]

    def render(self, t):
        canvas = self.wallpaper.copy()
        frame = self.frame_at(t)
        panel_open = any(self.kind(w) == "panel" for w in frame["windows"])
        bar = self.menubar(panel_open)
        canvas.paste(bar, (0, 0), bar)
        # A window with no title that isn't a sheet is a tooltip or the like, which the app didn't mean to show.
        shown = [w for w in frame["windows"] if w["title"] or w.get("sheet")]
        order = sorted(shown, key=lambda w: (self.kind(w) == "sheet", self.kind(w) == "panel"))
        for window in order:
            kind = self.kind(window)
            x, y = self.place(window, frame)
            image = self.image(window["file"])
            size = image.size
            radius = self.px({"panel": 12, "sheet": 14}.get(kind, 16))
            shadow, margin = self.shadow(size, radius)
            canvas.paste((0, 0, 0), (self.px(x) - margin, self.px(y) - margin), shadow)
            canvas.paste(image, (self.px(x), self.px(y)), self.rounded(size, radius))
            edge = self.edge(size, radius)
            canvas.paste(edge, (self.px(x), self.px(y)), edge)
        self.draw_pointer(canvas, t)
        text, since = self.caption_at(t)
        if text:
            pill = self.caption(text)
            fade = min(1.0, (t - since) / 0.2)
            if fade < 1:
                pill = pill.copy()
                pill.putalpha(pill.getchannel("A").point(lambda a: int(a * fade)))
            canvas.paste(pill, ((canvas.width - pill.width) // 2, canvas.height - pill.height - self.px(34)), pill)
        return canvas

    def draw_pointer(self, canvas, t):
        moves, clicks = self.pointer
        x, y = self.position(moves, t)
        press = 1.0
        for when, at in clicks:
            age = t - when
            if 0 <= age < 0.45:
                u = age / 0.45
                radius = self.px(5 + 16 * ease(u))
                alpha = int(110 * (1 - u))
                ring = Image.new("RGBA", (radius * 2 + 4, radius * 2 + 4), (0, 0, 0, 0))
                color = (255, 255, 255, alpha) if self.dark else (40, 40, 48, alpha)
                ImageDraw.Draw(ring).ellipse((2, 2, radius * 2 + 2, radius * 2 + 2), outline=color,
                                             width=max(2, self.px(1.5)))
                canvas.paste(ring, (self.px(at[0]) - radius - 2, self.px(at[1]) - radius - 2), ring)
            if 0 <= age < 0.16:
                press = 0.9 + 0.1 * abs(math.cos(age / 0.16 * math.pi))
        cursor = self.assets["cursor"]
        hx, hy = self.assets["hotspot"]
        if press < 1:
            cursor = cursor.resize((int(cursor.width * press), int(cursor.height * press)), Image.LANCZOS)
        canvas.paste(cursor, (self.px(x - hx * press), self.px(y - hy * press)), cursor)

    def write(self, out):
        size = (self.px(self.w), self.px(self.h))
        command = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                   "%dx%d" % size, "-r", str(self.fps), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf",
                   "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
        encoder = subprocess.Popen(command, stdin=subprocess.PIPE)
        count = int((self.t1 - self.t0) * self.fps)
        fade = int(0.35 * self.fps)
        for index in range(count):
            t = self.t0 + index / self.fps
            picture = self.render(t)
            # In from the desktop, and out to it.
            edge = min(index, count - 1 - index)
            if edge < fade:
                picture = Image.blend(self.wallpaper, picture, edge / fade)
            encoder.stdin.write(picture.tobytes())
            if index % (self.fps * 10) == 0:
                print("%s: %d of %d frames" % (Path(out).name, index, count), file=sys.stderr, flush=True)
        encoder.stdin.close()
        encoder.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("captures")
    parser.add_argument("out")
    parser.add_argument("--appearance", choices=["light", "dark"], default="light")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--width", type=int, default=1280, help="the desktop's width, in points")
    parser.add_argument("--height", type=int, default=800, help="the desktop's height, in points")
    parser.add_argument("--scale", type=float, default=2, help="pixels a point: the captures' own")
    args = parser.parse_args()
    Video(args.captures, args.appearance, args.fps, args.width, args.height, args.scale).write(args.out)


if __name__ == "__main__":
    main()
