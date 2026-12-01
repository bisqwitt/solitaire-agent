from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import cached_property
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageGrab


PACKAGE = "com.superplaystudios.disneysolitairedreams"
COIN_MASTER_PACKAGE = "com.moonactive.coinmaster"
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
RANK_NUMBERS = {rank: index for index, rank in enumerate(RANKS)}
SCALES = (0.85, 1, 1.15)
MATCH_MARGIN = 0.04


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def bounds(self):
        return self.left, self.top, self.right, self.bottom

    @property
    def center(self):
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, other):
        return (self.left <= other.left < other.right <= self.right
                and self.top <= other.top < other.bottom <= self.bottom)


@dataclass(frozen=True)
class Match:
    rank: str
    box: Box
    score: float


@dataclass(frozen=True)
class Board:
    active: Match | None
    cards: list[Match]
    ambiguous: bool
    stock_visible: bool


def run_adb(executable, *args):
    result = subprocess.run([executable, *args], capture_output=True, timeout=15)
    if result.returncode:
        message = (result.stderr or result.stdout).decode(errors="replace").strip()
        raise RuntimeError(message or f"ADB exited with code {result.returncode}.")
    return result.stdout


class Emulator:
    def __init__(self, executable, serial, package=PACKAGE):
        self.package = package
        self.executable = executable or shutil.which("adb")
        if self.executable is None:
            sdk_roots = [Path(os.environ[key]) for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT")
                         if os.environ.get(key)]
            if os.environ.get("LOCALAPPDATA"):
                sdk_roots.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
            if os.environ.get("USERPROFILE"):
                sdk_roots.append(Path(os.environ["USERPROFILE"]) / "AppData" / "Local" / "Android" / "Sdk")
            adb_name = "adb.exe" if sys.platform == "win32" else "adb"
            candidates = (root / "platform-tools" / adb_name for root in sdk_roots)
            self.executable = next((str(path) for path in candidates if path.is_file()), None)
        if self.executable is None:
            raise RuntimeError("ADB was not found. Install Android SDK Platform-Tools or pass --adb PATH.")

        devices = run_adb(self.executable, "devices").decode(errors="replace")
        emulators = re.findall(r"^(emulator-\d+)\s+device(?:\s|$)", devices, re.MULTILINE)
        if serial is not None and serial not in emulators:
            raise RuntimeError(f"{serial} is not a connected Android emulator.")
        if serial is None and len(emulators) != 1:
            raise RuntimeError("Start one Android emulator, or select one with --serial emulator-5554.")
        self.serial = serial or emulators[0]

    def command(self, *args):
        return run_adb(self.executable, "-s", self.serial, *args)

    def screenshot(self):
        return read_image(BytesIO(self.command("exec-out", "screencap", "-p")))

    def require_game(self):
        displays = self.command("shell", "dumpsys", "window", "displays").decode(errors="replace")
        sections = re.split(r"^[ \t]*Display:[ \t]+mDisplayId=(\d+)\b[^\r\n]*",
                            displays, flags=re.MULTILINE)
        # The screenshot and tap both use Android's default display (0).
        default_display = next((body for display_id, body in zip(sections[1::2], sections[2::2])
                                if display_id == "0"), sections[0] if len(sections) == 1 else "")
        focus_line = r"^[ \t]*mCurrentFocus[ \t]*=[ \t]*([^\r\n]*)"
        focus = re.search(focus_line, default_display, re.MULTILINE)
        if focus is None and (len(sections) == 1 or sections[1::2] == ["0"]):
            # Older Android releases may report the focus in the window list.
            windows = self.command("shell", "dumpsys", "window", "windows").decode(errors="replace")
            focus = re.search(focus_line, windows, re.MULTILINE)

        focused_window = focus.group(1).strip() if focus else "not reported by Android"
        component = re.fullmatch(r"Window\{[0-9a-fA-F]+(?: u\d+)? ([\w.]+)(?:/[\w.$]+)?\}", focused_window)
        if component and component.group(1) == self.package:
            return
        game = "Disney Solitaire" if self.package == PACKAGE else "Coin Master"
        raise RuntimeError(f"Open {game} on the emulator and keep it in the foreground. "
                           f"Focused window: {focused_window}.")

    def tap(self, position):
        self.require_game()
        self.command("shell", "input", "tap", *(str(value) for value in position))


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class Input(ctypes.Structure):
    # The Win32 INPUT union is the size and alignment of its largest member, MOUSEINPUT.
    _fields_ = [("type", wintypes.DWORD), ("mouse", MouseInput)]


class WindowsGame:
    def __init__(self, title):
        if sys.platform != "win32":
            raise RuntimeError("The PC backend requires Windows. For Android, pass --backend adb.")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.window_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        api = (
            ("SetThreadDpiAwarenessContext", ctypes.c_void_p, ctypes.c_void_p),
            ("EnumWindows", wintypes.BOOL, self.window_callback, wintypes.LPARAM),
            ("IsWindowVisible", wintypes.BOOL, wintypes.HWND),
            ("IsIconic", wintypes.BOOL, wintypes.HWND),
            ("GetWindowTextLengthW", ctypes.c_int, wintypes.HWND),
            ("GetWindowTextW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int),
            ("GetForegroundWindow", wintypes.HWND),
            ("GetClientRect", wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT)),
            ("ClientToScreen", wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.POINT)),
            ("WindowFromPoint", wintypes.HWND, wintypes.POINT),
            ("GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT),
            ("SetCursorPos", wintypes.BOOL, ctypes.c_int, ctypes.c_int),
            ("SendInput", wintypes.UINT, wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int),
        )
        for name, result, *parameters in api:
            function = getattr(self.user32, name)
            function.restype = result
            function.argtypes = parameters
        # Use physical pixels for both the screenshot and clicks, including on scaled monitors.
        per_monitor_v2 = ctypes.c_void_p(-4)
        if not self.user32.SetThreadDpiAwarenessContext(per_monitor_v2):
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle, self.title = self.find_window(title)
        self.frame_bounds = None

    def find_window(self, title):
        matches = []
        needle = title.strip().casefold()

        @self.window_callback
        def collect(handle, _):
            if self.user32.IsWindowVisible(handle):
                length = self.user32.GetWindowTextLengthW(handle)
                name = ctypes.create_unicode_buffer(length + 1)
                self.user32.GetWindowTextW(handle, name, len(name))
                if needle == name.value.casefold() and name.value != "Disney Solitaire agent":
                    matches.append((handle, name.value))
            return True

        if not self.user32.EnumWindows(collect, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        if not matches:
            raise RuntimeError(f'No window matching "{title}". Launch the game in Google Play Games on PC, or pass --window-title with the actual title.')
        if len(matches) > 1:
            raise RuntimeError(f'Several windows are titled "{title}". Close the duplicates and rerun the command.')
        return matches[0]

    def wait_for_game(self):
        if self.user32.GetForegroundWindow() != self.handle:
            print(f'Switch to "{self.title}" within 10 seconds and keep it visible.', flush=True)
            deadline = time.monotonic() + 10
            while self.user32.GetForegroundWindow() != self.handle and time.monotonic() < deadline:
                time.sleep(0.1)
        self.require_game()

    def require_game(self):
        if self.user32.GetForegroundWindow() != self.handle or self.user32.IsIconic(self.handle):
            raise RuntimeError("The game lost focus. Bring it to the front and rerun the command.")

    def client_bounds(self):
        rect = wintypes.RECT()
        origin = wintypes.POINT()
        if not self.user32.GetClientRect(self.handle, ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.user32.ClientToScreen(self.handle, ctypes.byref(origin)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Box(origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom)

    def screenshot(self):
        self.require_game()
        bounds = self.client_bounds()
        frame = ImageGrab.grab(bbox=bounds.bounds, all_screens=True)
        self.require_game()
        if self.client_bounds() != bounds:
            raise RuntimeError("The game window moved during capture. Keep it still and rerun the command.")
        if all(low == high for low, high in frame.getextrema()):
            raise RuntimeError("The capture is blank. Put the game in windowed mode and wait for the board to render.")
        self.frame_bounds = bounds
        return frame

    def tap(self, position):
        self.require_game()
        bounds = self.client_bounds()
        if bounds != self.frame_bounds:
            raise RuntimeError("The game window moved or resized after capture. Rerun the command.")
        x, y = bounds.left + position[0], bounds.top + position[1]
        if not bounds.contains(Box(x, y, x + 1, y + 1)):
            raise RuntimeError("The selected card is outside the game window.")
        target = self.user32.WindowFromPoint(wintypes.POINT(x, y))
        root_window = 2  # GA_ROOT, the top-level parent of the target.
        if not target or self.user32.GetAncestor(target, root_window) != self.handle:
            raise RuntimeError("Something is covering the selected card. Clear the game window and rerun the command.")
        if not self.user32.SetCursorPos(x, y):
            raise ctypes.WinError(ctypes.get_last_error())
        self.require_game()
        mouse_down, mouse_up = 0x0002, 0x0004
        events = (Input * 2)(Input(0, MouseInput(dwFlags=mouse_down)),
                             Input(0, MouseInput(dwFlags=mouse_up)))
        sent = self.user32.SendInput(len(events), events, ctypes.sizeof(Input))
        if sent == 1:
            self.user32.SendInput(1, ctypes.byref(events[1]), ctypes.sizeof(Input))
        if sent != len(events):
            raise RuntimeError("Windows did not send the click. Run the game and PowerShell at the same privilege level.")


def connect_game(args):
    if args.backend == "adb":
        return Emulator(args.adb, args.serial)
    game = WindowsGame(args.window_title)
    game.wait_for_game()
    return game


def read_image(source):
    with Image.open(source) as image:
        return image.convert("RGB")


def read_frame(args):
    if args.screen:
        return read_image(args.screen)
    return connect_game(args).screenshot()


def load_profile(path, frame):
    filename = path / "layout.json"
    if not filename.is_file():
        raise RuntimeError("Run calibrate on an open level first.")
    profile = json.loads(filename.read_text(encoding="utf-8"))
    if tuple(profile["size"]) != frame.size:
        raise RuntimeError(f"Screen is {frame.size}, but calibration used {tuple(profile['size'])}.")
    return profile


class Picker:
    def __init__(self, image, title="Disney Solitaire agent"):
        import tkinter as tk
        from PIL import ImageTk

        self.root = tk.Tk()
        self.root.title(title)
        self.image = image
        self.scale = min(1, (self.root.winfo_screenwidth() - 110) / image.width,
                         (self.root.winfo_screenheight() - 160) / image.height)
        size = tuple(max(1, round(value * self.scale)) for value in image.size)
        self.preview = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS))
        self.label = tk.Label(self.root, wraplength=max(320, size[0]), pady=8)
        self.label.pack()
        self.canvas = tk.Canvas(self.root, width=size[0], height=size[1], highlightthickness=0)
        self.canvas.pack()
        self.canvas.create_image(0, 0, image=self.preview, anchor="nw")
        self.rectangle = self.canvas.create_rectangle(0, 0, 0, 0, outline="#22ff84", width=2)
        self.done = tk.BooleanVar()
        self.canvas.bind("<Button-1>", self.begin)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.drag)
        self.root.bind("<Return>", lambda event: self.done.set(True))
        self.root.bind("<Escape>", lambda event: self.cancel())
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)

    def begin(self, event):
        self.start = event.x, event.y
        self.drag(event)

    def drag(self, event):
        self.canvas.coords(self.rectangle, *self.start, event.x, event.y)

    def cancel(self):
        self.start = None
        self.done.set(True)

    def pick(self, description):
        self.label.configure(text=f"{description}\nDrag a box. Enter to accept, Esc to skip or finish.")
        self.start = None
        self.canvas.coords(self.rectangle, 0, 0, 0, 0)
        self.root.focus_force()
        while True:
            self.root.wait_variable(self.done)
            if self.start is None:
                return None
            x1, y1, x2, y2 = (round(value / self.scale) for value in self.canvas.coords(self.rectangle))
            box = Box(max(0, min(x1, x2)), max(0, min(y1, y2)),
                      min(self.image.width, max(x1, x2)), min(self.image.height, max(y1, y2)))
            if box.right - box.left >= 5 and box.bottom - box.top >= 5:
                return box


def calibrate(args):
    frame = read_frame(args)
    picker = Picker(frame)
    try:
        board = picker.pick("Box the whole playing field. Keep bottom controls outside the box.")
        active = picker.pick("Box the rank and suit in the top-left of the face-up bottom card.") if board else None
        if active is None:
            return
        stock = picker.pick("Optional: box a distinctive patch inside the face-down draw pile. Avoid the changing number.")
    finally:
        picker.root.destroy()

    if any(intersects(a, b) for a, b in ((board, active), (board, stock), (active, stock)) if b):
        raise RuntimeError("The board, active card, and draw pile boxes must be separate.")
    args.profile.mkdir(parents=True, exist_ok=True)
    if stock:
        sample = frame.crop(stock.bounds)
        if np.asarray(sample.convert("L")).std() < 12:
            raise RuntimeError("Choose a draw-pile patch with more detail, such as part of its pattern.")
        sample.save(args.profile / "stock.png")
    layout = {"size": frame.size, "board": board.bounds, "active": active.bounds,
              "stock": stock.bounds if stock else None}
    (args.profile / "layout.json").write_text(json.dumps(layout, indent=2), encoding="utf-8")
    print("Layout saved. Run learn to teach it the card ranks.")


def calibrate_hidden_draw(args):
    frame = read_frame(args)
    profile = load_profile(args.profile, frame)
    picker = Picker(frame)
    try:
        target = picker.pick("Box a small area centered where you manually tap to draw a card.")
    finally:
        picker.root.destroy()
    if target is None:
        return
    if any(intersects(target, Box(*profile[key])) for key in ("board", "active")):
        raise RuntimeError("Choose a draw spot outside the board and face-up bottom card.")
    profile["hidden_stock"] = target.bounds
    (args.profile / "layout.json").write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(f"Hidden draw spot saved at {target.center}. Run preview to check its position.")


def intersects(a, b):
    return max(a.left, b.left) < min(a.right, b.right) and max(a.top, b.top) < min(a.bottom, b.bottom)


def learn(args):
    from tkinter import messagebox, simpledialog

    frame = read_frame(args)
    profile = load_profile(args.profile, frame)
    regions = [Box(*profile[key]) for key in ("board", "active")]
    samples = rank_sample_directory(args.profile)
    color_ranks = samples.name == "color-ranks"
    samples.mkdir(exist_ok=True)
    picker = Picker(frame)
    try:
        while box := picker.pick("Box one exposed rank (A-K) with a small margin. Leave the suit out."):
            if not any(region.contains(box) for region in regions):
                messagebox.showerror("Outside calibrated areas", "Select a rank within the board or bottom card.", parent=picker.root)
                continue
            crop = frame.crop(box.bounds)
            if color_ranks:
                pink, navy = rank_colors(crop)
                if min(pink.mean(), navy.mean()) >= 0.04:
                    messagebox.showerror("Overlapping ranks", "Choose a rank with a clear outline and no older rank behind it.",
                                         parent=picker.root)
                    continue
                crop = mask_image(pink | navy)
            else:
                crop = crop.convert("L")
            if np.asarray(crop).std() < 15:
                messagebox.showerror("Blank selection", "Select a high-contrast printed rank on the card.", parent=picker.root)
                continue
            label = simpledialog.askstring("Card rank", "Enter A, 2–10, J, Q, or K", parent=picker.root)
            if label is None:
                continue
            rank = label.strip().upper()
            if rank not in RANKS:
                messagebox.showerror("Unknown rank", "Use A, 2–10, J, Q, or K.", parent=picker.root)
                continue
            crop.save(samples / f"{rank}-{time.time_ns()}.png")
    finally:
        picker.root.destroy()
    show_coverage(load_samples(args.profile))


def load_samples(path):
    return load_templates(rank_sample_directory(path), RANKS)


def load_templates(directory, labels):
    samples = {}
    for filename in sorted(directory.glob("*.png")):
        label = filename.stem.split("-", 1)[0]
        if label in labels:
            samples.setdefault(label, []).append(read_image(filename).convert("L"))
    return samples


def rank_sample_directory(profile):
    color_ranks = profile / "color-ranks"
    return color_ranks if color_ranks.is_dir() else profile / "ranks"


def show_coverage(samples):
    missing = [rank for rank in RANKS if rank not in samples]
    print("Missing rank samples: " + ", ".join(missing) if missing else "All card ranks have a sample.")


class RankMatcher:
    def __init__(self, samples, threshold):
        self.threshold = threshold
        self.samples = samples
        self.ranks = set(samples)
        self.templates = list(self.make_templates((0,)))

    @cached_property
    def rotated_templates(self):
        return list(self.make_templates((-35, -28, -21, -14, -7, 7, 14, 21, 28, 35)))

    def make_templates(self, angles):
        for rank, images in self.samples.items():
            for image in images:
                corners = [image.getpixel(point) for point in ((0, 0), (image.width - 1, 0),
                           (0, image.height - 1), (image.width - 1, image.height - 1))]
                background = int(np.median(corners))
                for angle in angles:
                    oriented = image.rotate(angle, Image.Resampling.BICUBIC,
                                            fillcolor=background) if angle else image
                    for scale in SCALES:
                        size = tuple(max(5, round(value * scale)) for value in oriented.size)
                        template = np.asarray(oriented.resize(size, Image.Resampling.LANCZOS), dtype=np.float32)
                        template -= template.mean()
                        norm = np.linalg.norm(template)
                        if norm > 1:
                            yield rank, template / norm

    def match_active(self, frame, area):
        matches = self.match(frame, area, limit=1)
        active = best_rank(matches)
        if active is not None:
            return active
        rotated = self.match(frame, area, limit=1, templates=self.rotated_templates)
        return best_rank(sorted(matches + rotated, key=lambda result: result.score, reverse=True))

    def match_board(self, frame, area):
        return self.match(frame, area, limit=24)

    def match(self, frame, area, limit, templates=None):
        crop = frame.crop(area.bounds).convert("L")
        pixels = np.asarray(crop, dtype=np.float32)
        height, width = pixels.shape
        fft_shape = (math.ceil(height / 32) * 32, math.ceil(width / 32) * 32)
        spectrum = np.fft.rfft2(pixels, s=fft_shape, axes=(0, 1))
        # Integral images give the mean and variance under each template position.
        sums = integral(pixels)
        squares = integral(pixels * pixels)
        results = []

        candidates = self.templates if templates is None else templates
        for rank, template in candidates:
            h, w = template.shape
            if h > height or w > width:
                continue
            shape = (height - h + 1, width - w + 1)
            response = spectrum * np.fft.rfft2(template, s=fft_shape, axes=(0, 1)).conj()
            correlation = np.fft.irfft2(response, s=fft_shape, axes=(0, 1))[:shape[0], :shape[1]]
            total = window_sum(sums, h, w)
            variance = window_sum(squares, h, w) - total * total / (h * w)
            denominator = np.sqrt(np.maximum(variance, 1))
            scores = np.where(variance >= h * w * 12**2, correlation / denominator, 0)
            for _ in range(limit):
                y, x = (int(index) for index in np.unravel_index(scores.argmax(), scores.shape))
                confidence = float(scores[y, x])
                if confidence < self.threshold:
                    break
                box = Box(area.left + x, area.top + y, area.left + x + w, area.top + y + h)
                results.append(Match(rank, box, min(1, confidence)))
                dx, dy = max(1, w // 2), max(1, h // 2)
                scores[max(0, y - dy):y + dy + 1, max(0, x - dx):x + dx + 1] = 0
        return sorted(results, key=lambda result: result.score, reverse=True)


def rank_colors(frame):
    red, green, blue = np.moveaxis(np.asarray(frame.convert("RGB"), dtype=np.int16), -1, 0)
    pink = (red > green + 60) & (blue > green + 25) & (2 * red > 3 * blue)
    navy = (blue > red + 16) & (green > red + 7) & (red < 75) & (blue < 150)
    return pink, navy


def mask_image(mask):
    return Image.fromarray(mask.astype(np.uint8) * 255)


def combined_rank_colors(frame):
    return mask_image(np.logical_or(*rank_colors(frame)))


def connected_rank_strokes(layer, minimum_pixels=None):
    remaining = layer.copy()
    if minimum_pixels is None:
        minimum_pixels = layer.width * layer.height * 0.01
    while True:
        pixels = np.flatnonzero(np.asarray(remaining))
        if not pixels.size:
            return
        y, x = divmod(int(pixels[0]), layer.width)
        ImageDraw.floodfill(remaining, (x, y), 128)
        stroke = np.asarray(remaining) == 128
        isolated = mask_image(stroke)
        remaining.paste(0, mask=isolated)
        if stroke.sum() >= minimum_pixels:
            yield isolated


class ColorRankMatcher(RankMatcher):
    def match_board(self, frame, area):
        return super().match_board(combined_rank_colors(frame), area)

    def has_unread_board_rank(self, frame, area, cards):
        mask = combined_rank_colors(frame.crop(area.bounds))
        draw = ImageDraw.Draw(mask)
        for card in cards:
            rect = card.box
            draw.rectangle((rect.left - area.left, rect.top - area.top,
                            rect.right - area.left - 1, rect.bottom - area.top - 1), fill=0)

        # Main rank glyphs are taller than the small corner ranks and suit symbols.
        heights = [bounds[3] - bounds[1] for images in self.samples.values() for sample in images
                   if (bounds := sample.getbbox())]
        if not heights:
            return True
        reduction = 3
        reduced_size = (max(1, mask.width // reduction), max(1, mask.height // reduction))
        mask = mask.resize(reduced_size, Image.Resampling.BOX).point(lambda pixel: 255 if pixel >= 128 else 0)
        min_height = math.ceil(np.median(heights) * 0.55 * mask.height / (area.bottom - area.top))
        for stroke in connected_rank_strokes(mask, minimum_pixels=min_height):
            _, top, _, bottom = stroke.getbbox()
            if bottom - top >= min_height:
                return True
        return False

    def match_active(self, frame, area):
        # Missing card faces can expose the previous rank underneath the active one.
        local = Box(0, 0, area.right - area.left, area.bottom - area.top)
        layers = [mask_image(mask) for mask in rank_colors(frame.crop(area.bounds)) if mask.any()]
        candidates = [match for layer in layers for match in self.match(layer, local, limit=1)]
        if not candidates:
            # The white outline can separate ranks even if their fills have the same color.
            for layer in layers:
                strokes = list(connected_rank_strokes(layer))
                if len(strokes) > 1:
                    candidates.extend(match for stroke in strokes for match in self.match(stroke, local, limit=1))
        if not candidates:
            candidates = [match for layer in layers
                          for match in self.match(layer, local, limit=1, templates=self.rotated_templates)]
        match = best_rank(sorted(candidates, key=lambda result: result.score, reverse=True))
        if match is None:
            return None
        box = match.box
        return Match(match.rank, Box(area.left + box.left, area.top + box.top,
                                     area.left + box.right, area.top + box.bottom), match.score)


def integral(values):
    totals = np.pad(values, ((1, 0), (1, 0)))
    return totals.cumsum(axis=0, dtype=np.float64).cumsum(axis=1)


def window_sum(totals, height, width):
    return totals[height:, width:] - totals[:-height, width:] - totals[height:, :-width] + totals[:-height, :-width]


def same_position(a, b):
    x, y = a.center
    other_x, other_y = b.center
    return (abs(x - other_x) <= max(a.right - a.left, b.right - b.left) * 0.5
            and abs(y - other_y) <= max(a.bottom - a.top, b.bottom - b.top) * 0.5)


def best_rank(matches):
    if matches:
        best = matches[0]
        if all(other.rank == best.rank or best.score - other.score >= MATCH_MARGIN for other in matches[1:]):
            return best
    return None


def group_board(matches):
    cards = []
    ambiguous = False
    while matches:
        first = matches[0]
        group = [match for match in matches if same_position(first.box, match.box)]
        matches = [match for match in matches if not same_position(first.box, match.box)]
        card = best_rank(group)
        if card:
            cards.append(card)
        else:
            ambiguous = True
    return cards, ambiguous


def difference(first, second):
    return float(np.abs(np.asarray(first, dtype=np.int16) - np.asarray(second, dtype=np.int16)).mean())


def scan(frame, profile, matcher, stock_sample):
    if tuple(profile["size"]) != frame.size:
        raise RuntimeError("The emulator changed resolution or orientation during play.")
    active = matcher.match_active(frame, Box(*profile["active"]))
    cards, ambiguous = group_board(matcher.match_board(frame, Box(*profile["board"])))
    stock_visible = (stock_sample is not None and
                     difference(frame.crop(Box(*profile["stock"]).bounds), stock_sample) <= 10)
    return Board(active, cards, ambiguous, stock_visible)


def adjacent(first, second):
    return (RANK_NUMBERS[first] - RANK_NUMBERS[second]) % len(RANKS) in (1, len(RANKS) - 1)


def best_move(board):
    if board.active is None:
        return None
    playable = [card for card in board.cards if adjacent(card.rank, board.active.rank)]
    return max(playable, default=None, key=lambda card: (
        sum(adjacent(card.rank, other.rank) for other in board.cards), card.score))


def preview(frame, board, path, hidden_stock=None):
    move = best_move(board)
    overlay = frame.copy()
    draw = ImageDraw.Draw(overlay)
    for card in board.cards + ([board.active] if board.active else []):
        color = "#24f477" if card == move else "#3ae1ff"
        draw.rectangle(card.box.bounds, outline=color, width=3)
        draw.text((card.box.right + 3, card.box.top), f"{card.rank} {card.score:.2f}",
                  fill=color, stroke_width=2, stroke_fill="black")
    if hidden_stock:
        box = Box(*hidden_stock)
        draw.rectangle(box.bounds, outline="#f2aaff", width=3)
        draw.text((box.right + 3, box.top), "Draw spot", fill="#f2aaff", stroke_width=2, stroke_fill="black")
    overlay.save(path)
    waste = board.active.rank if board.active else "unknown"
    print(f"Bottom card: {waste}. Recognized {len(board.cards)} board cards. Draw pile visible: {board.stock_visible}.")
    if hidden_stock:
        print(f"Calibrated hidden draw spot: {box.center}.")
    if board.ambiguous:
        print("Some nearby templates match different ranks. Review the preview before playing.")
    print(f"Next play: {move.rank} at {move.box.center}." if move else "No matching card recognized.")
    print(f"Preview saved to {path}.")


def play(args, game, frame, profile, matcher, stock_sample, suit_matcher=None):
    enable_draw = args.draw or args.draw_once
    hidden_stock = profile.get("hidden_stock")
    if enable_draw and not hidden_stock and stock_sample is None:
        raise RuntimeError("Calibrate the draw pile first. For an invisible pile, run calibrate-hidden-draw.")
    board = scan(frame, profile, matcher, stock_sample)
    active_box = Box(*profile["active"])
    suit_box = Box(*profile["active_suit"]) if suit_matcher else None
    action_limit = 1 if args.draw_once else args.max_actions
    for step in range(1, action_limit + 1):
        move = best_move(board)
        bottom = board.active.rank if board.active else None
        missing = [rank for rank in RANKS if bottom and adjacent(rank, bottom) and rank not in matcher.ranks]
        if args.draw_once and move:
            print(f"Found a playable {move.rank} on {bottom}. Use play to make that move.")
            return
        if move:
            target = move.box.center
            description = f"play {move.rank} on {board.active.rank}"
        elif (enable_draw and bottom and board.cards and not board.ambiguous and (args.draw_once or not missing)
              and (hidden_stock or board.stock_visible)):
            if (not args.draw_once and isinstance(matcher, ColorRankMatcher)
                    and matcher.has_unread_board_rank(frame, Box(*profile["board"]), board.cards)):
                frame.save(args.failure_screen)
                print(f"Paused before drawing. A face-up rank could not be read. Saved {args.failure_screen}.")
                return
            target = Box(*(hidden_stock or profile["stock"])).center
            description = f"draw on {bottom}"
        else:
            ranks = ", ".join(card.rank for card in board.cards) or "none"
            print(f"Paused. Bottom card: {bottom or 'unknown'}. Recognized board ranks: {ranks}.")
            if missing:
                print(f"Missing samples for ranks that could play on {bottom}: {', '.join(missing)}.")
                if enable_draw and not args.draw_once and (hidden_stock or board.stock_visible):
                    print("If you have checked the board and there is no move, use play --draw-once.")
            elif not enable_draw and (hidden_stock or board.stock_visible):
                print("Add --draw to use the calibrated draw spot.")
            frame.save(args.failure_screen)
            print(f"Board screenshot saved to {args.failure_screen}.")
            return

        previous_active = frame.crop(active_box.bounds)
        previous_suit = suit_matcher.match_active(frame, suit_box) if suit_box and hidden_stock and not move else None
        seen_suit = None
        print(f"{step}. {description} at {target}", flush=True)
        game.tap(target)
        for _ in range(2):
            time.sleep(args.settle)
            next_frame = game.screenshot()
            next_board = scan(next_frame, profile, matcher, stock_sample)
            suit_change = ""
            if move:
                played = next_board.active and next_board.active.rank == move.rank
                removed = not any(card.rank == move.rank and same_position(card.box, move.box)
                                  for card in next_board.cards)
                confirmed = played and removed
            elif hidden_stock:
                confirmed = False
                if next_board.active and next_board.cards and not next_board.ambiguous:
                    confirmed = next_board.active.rank != bottom
                    if not confirmed and previous_suit:
                        next_suit = suit_matcher.match_active(next_frame, suit_box)
                        detected = next_suit.rank if next_suit and next_suit.rank != previous_suit.rank else None
                        # Require the new suit in two settled frames when the rank stays the same.
                        if detected and detected == seen_suit:
                            confirmed = True
                            suit_change = f" Suit changed from {previous_suit.rank} to {detected}."
                        seen_suit = detected
                else:
                    seen_suit = None
            else:
                confirmed = next_board.active and difference(next_frame.crop(active_box.bounds), previous_active) >= 3
            if confirmed:
                frame, board = next_frame, next_board
                print(f"Verified. Bottom card is now {board.active.rank}.{suit_change}", flush=True)
                break
        else:
            rank = next_board.active.rank if next_board.active else "unknown"
            next_frame.save(args.failure_screen)
            print(f"Paused after tapping {target}. Bottom card read as {rank}. "
                  f"Post-tap screenshot saved to {args.failure_screen}.")
            return
    print("Paused at the action limit.")


@dataclass(frozen=True)
class CoinMasterProfile:
    size: tuple[int, int]
    spin: Box
    guard: Box
    reels: Box
    spin_sample: Image.Image
    guard_sample: Image.Image

    @classmethod
    def load(cls, path):
        if not path.is_file():
            raise RuntimeError("Run coin-master calibrate on the slot screen first.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            width, height = data["size"]
            spin, guard, reels = (Box(*data[name]) for name in ("spin", "guard", "reels"))
            samples = [read_image(BytesIO(base64.b64decode(data[name], validate=True)))
                       for name in ("spin_sample", "guard_sample")]
            bounds = Box(0, 0, width, height)
            if not all(bounds.contains(box) for box in (spin, guard, reels)):
                raise ValueError("invalid selection bounds")
            if any(sample.size != (box.right - box.left, box.bottom - box.top)
                   for box, sample in zip((spin, guard), samples)):
                raise ValueError("invalid reference image size")
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise RuntimeError("Invalid Coin Master calibration. Run coin-master calibrate again.") from error
        return cls((width, height), spin, guard, reels, *samples)

    def save(self, path):
        data = {"size": self.size, "spin": self.spin.bounds, "guard": self.guard.bounds,
                "reels": self.reels.bounds}
        for name, sample in (("spin_sample", self.spin_sample), ("guard_sample", self.guard_sample)):
            buffer = BytesIO()
            sample.save(buffer, format="PNG")
            data[name] = base64.b64encode(buffer.getvalue()).decode("ascii")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
        try:
            temporary.write_text(json.dumps(data), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def recognize(self, frame):
        if frame.size != self.size:
            raise RuntimeError(f"Screen is {frame.size}, but calibration used {self.size}. "
                               "Restore the original orientation or recalibrate.")
        spin_visible = difference(frame.crop(self.spin.bounds), self.spin_sample) <= 8
        guard_visible = difference(frame.crop(self.guard.bounds), self.guard_sample) <= 8
        return spin_visible, guard_visible


def calibrate_coin_master(frame, path):
    picker = Picker(frame, "Coin Master agent")
    try:
        spin = picker.pick("Box the enabled Spin button, including its label. The box center will be tapped.")
        if spin is None:
            return
        guard = picker.pick("Box a distinctive, fixed part of the slot-machine frame. Avoid counters and animations.")
        if guard is None:
            return
        reels = picker.pick("Box the middle of all the reel symbols. Leave the frame and buttons outside.")
        if reels is None:
            return
    finally:
        picker.root.destroy()

    if any(intersects(first, second) for first, second in ((spin, guard), (spin, reels), (guard, reels))):
        raise RuntimeError("The Spin button, reference patch, and reels must be separate.")
    spin_sample, guard_sample = (frame.crop(box.bounds) for box in (spin, guard))
    for sample in (spin_sample, guard_sample):
        if np.asarray(sample).std(axis=(0, 1)).max() < 8:
            raise RuntimeError("Choose patches with recognizable detail, such as text or a logo.")
    CoinMasterProfile(frame.size, spin, guard, reels, spin_sample, guard_sample).save(path)
    print(f"Calibration saved to {path}. Run coin-master preview to check the tap location.")


def preview_coin_master(frame, profile, path):
    spin_visible, guard_visible = profile.recognize(frame)
    overlay = frame.copy()
    draw = ImageDraw.Draw(overlay)
    for box, visible in ((profile.spin, spin_visible), (profile.guard, guard_visible)):
        draw.rectangle(box.bounds, outline="#24f477" if visible else "#ff5151", width=3)
    draw.rectangle(profile.reels.bounds, outline="#3ae1ff", width=3)
    if spin_visible and guard_visible:
        x, y = profile.spin.center
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), outline="#24f477", width=3)
        print(f"Spin recognized. The next tap would be at {profile.spin.center}.")
    else:
        print(f"Paused. Spin button matches: {spin_visible}. Slot-machine reference matches: {guard_visible}.")
    overlay.save(path)
    print(f"Preview saved to {path}.")


def wait_for_coin_master_reels(game, profile, timeout, before=None):
    deadline = time.monotonic() + timeout
    stable_reels = None
    stable_since = None
    changed = before is None
    while time.monotonic() < deadline:
        frame = game.screenshot()
        ready = all(profile.recognize(frame))
        reels = frame.crop(profile.reels.bounds)
        now = time.monotonic()
        if not changed:
            changed = difference(reels, before) >= 8
        if not ready or not changed:
            stable_reels = None
        elif stable_reels is None or difference(reels, stable_reels) > 2:
            stable_reels = reels
            stable_since = now
        elif now - stable_since >= 0.7:
            return reels
        time.sleep(0.2)
    return None


def play_coin_master(args, game, profile):
    reels = wait_for_coin_master_reels(game, profile, args.timeout)
    if reels is None:
        print("Paused. The calibrated slot screen was not ready. Check coin-master preview.")
        return

    for step in range(1, args.max_actions + 1):
        game.tap(profile.spin.center)
        print(f"{step}/{args.max_actions}: tapped Spin.", flush=True)
        reels = wait_for_coin_master_reels(game, profile, args.timeout, before=reels)
        if reels is None:
            print("Paused. The reels did not complete a verified spin and return to the slot screen. Check the game manually.")
            return
    print(f"Finished {args.max_actions} verified spin(s).")


def run_coin_master(args):
    command = args.coin_command
    profile_path = args.profile / "calibration.json"
    if getattr(args, "screen", None):
        frame = read_image(args.screen)
    else:
        game = Emulator(args.adb, args.serial, package=COIN_MASTER_PACKAGE)
        game.require_game()
        if command == "play":
            play_coin_master(args, game, CoinMasterProfile.load(profile_path))
            return
        frame = game.screenshot()

    if command == "capture":
        frame.save(args.output)
        print(f"Screenshot saved to {args.output}.")
    elif command == "calibrate":
        calibrate_coin_master(frame, profile_path)
    else:
        preview_coin_master(frame, CoinMasterProfile.load(profile_path), args.output)


def arguments():
    parser = argparse.ArgumentParser(description="Play Disney Solitaire or spin in Coin Master using local screen recognition.")
    parser.add_argument("--backend", choices=("windows", "adb"), help="game connection (default: windows)")
    parser.add_argument("--window-title", default="Disney Solitaire", help="exact Windows game window title")
    parser.add_argument("--adb", help="path to adb.exe")
    parser.add_argument("--serial", help="ADB emulator serial if more than one is running")
    parser.add_argument("--profile", type=Path, help="folder for local calibration and samples")
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="save a screenshot")
    capture.add_argument("--output", type=Path, default=Path("screen.png"))
    for name, description in (("calibrate", "select the board, bottom card, and optional draw pile"),
                              ("calibrate-hidden-draw", "select the tap location of an invisible draw pile"),
                              ("learn", "label screenshots of card ranks"),
                              ("preview", "show recognized ranks and the next move without tapping")):
        command = commands.add_parser(name, help=description)
        command.add_argument("--screen", type=Path, help="use a saved screenshot")
    commands.choices["preview"].add_argument("--output", type=Path, default=Path("preview.png"))
    live = commands.add_parser("play", help="play a level and stop when no move can be verified")
    draw_mode = live.add_mutually_exclusive_group()
    draw_mode.add_argument("--draw", action="store_true", help="draw automatically when no playable card is found")
    draw_mode.add_argument("--draw-once", action="store_true",
                           help="draw one card when you have checked the board and found no playable card")
    live.add_argument("--max-actions", type=int, default=60)
    live.add_argument("--settle", type=float, default=0.9, help="seconds to wait for game animation after each tap")
    live.add_argument("--failure-screen", type=Path, default=Path("play-unverified.png"),
                      help="save the screenshot here when a move or tap cannot be verified")
    for name in ("preview", "play"):
        commands.choices[name].add_argument("--threshold", type=float, default=0.89, help="minimum rank-match score")
    coin_master = commands.add_parser("coin-master", help="use Coin Master on an Android emulator")
    coin_commands = coin_master.add_subparsers(dest="coin_command", required=True)
    coin_capture = coin_commands.add_parser("capture", help="save the current game screen")
    coin_capture.add_argument("--output", type=Path, default=Path("coin-master-screen.png"))
    coin_calibrate = coin_commands.add_parser("calibrate", help="select the Spin button and slot-machine regions")
    coin_preview = coin_commands.add_parser("preview", help="show where the script would tap")
    for command in (coin_calibrate, coin_preview):
        command.add_argument("--screen", type=Path, help="use a saved screenshot")
    coin_preview.add_argument("--output", type=Path, default=Path("coin-master-preview.png"))
    coin_play = coin_commands.add_parser("play", help="tap Spin and verify each result before continuing")
    coin_play.add_argument("--max-actions", type=int, default=1, help="maximum spins to attempt (default: 1)")
    coin_play.add_argument("--timeout", type=float, default=12, help="seconds to wait for the reels (default: 12)")
    args = parser.parse_args()
    if args.command == "coin-master":
        if args.backend == "windows":
            parser.error("Coin Master requires the Android emulator backend.")
        if args.profile is None:
            args.profile = Path("coin-master-profile")
        if args.coin_command == "play" and (args.max_actions < 1 or not math.isfinite(args.timeout) or args.timeout <= 0):
            parser.error("--max-actions and --timeout must be positive.")
        return args
    if args.backend is None:
        args.backend = "adb" if args.adb or args.serial or sys.platform != "win32" else "windows"
    if not args.window_title.strip():
        parser.error("--window-title cannot be empty.")
    if args.profile is None:
        args.profile = Path("solitaire-profile-windows" if args.backend == "windows" else "solitaire-profile")
    if args.command in ("preview", "play") and not 0.5 <= args.threshold <= 1:
        parser.error("--threshold must be between 0.5 and 1.")
    if args.command == "play" and (args.max_actions < 1 or not math.isfinite(args.settle) or args.settle <= 0):
        parser.error("--max-actions and --settle must be positive.")
    return args


def main():
    args = arguments()
    if args.command == "coin-master":
        run_coin_master(args)
        return
    if args.command == "capture":
        connect_game(args).screenshot().save(args.output)
        print(f"Screenshot saved to {args.output}.")
        return
    if args.command == "calibrate":
        calibrate(args)
        return
    if args.command == "calibrate-hidden-draw":
        calibrate_hidden_draw(args)
        return
    if args.command == "learn":
        learn(args)
        return

    if args.command == "play":
        game = connect_game(args)
        game.require_game()
        frame = game.screenshot()
    else:
        frame = read_frame(args)
    profile = load_profile(args.profile, frame)
    samples = load_samples(args.profile)
    if not samples:
        raise RuntimeError("Run learn to add at least a few card ranks first.")
    matcher_type = ColorRankMatcher if rank_sample_directory(args.profile).name == "color-ranks" else RankMatcher
    matcher = matcher_type(samples, args.threshold)
    stock_sample = read_image(args.profile / "stock.png") if profile["stock"] else None
    if args.command == "preview":
        show_coverage(samples)
        preview(frame, scan(frame, profile, matcher, stock_sample), args.output, profile.get("hidden_stock"))
    else:
        suit_matcher = None
        if (args.draw or args.draw_once) and profile.get("active_suit"):
            suits = load_templates(args.profile / "suit-symbols", ("clubs", "diamonds", "hearts", "spades"))
            if suits:
                suit_matcher = ColorRankMatcher(suits, args.threshold)
        play(args, game, frame, profile, matcher, stock_sample, suit_matcher)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Error: {error}")
