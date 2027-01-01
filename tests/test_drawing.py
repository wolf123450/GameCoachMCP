"""Drawing on the game (all fakes: nothing is opened or captured)."""

from __future__ import annotations

import asyncio
import io
import itertools
import math
import random
from types import SimpleNamespace

import pytest
from faketk import FakeTk, install, wait_for
from PIL import Image, ImageDraw, ImageEnhance

from gamecoach_mcp import capture, server
from gamecoach_mcp.frames import THUMB_SIZE, Frame
from gamecoach_mcp.sidekick import annotate, indicator, shapes, tkhost
from gamecoach_mcp.sidekick.annotate import Annotator, Shot
from gamecoach_mcp.sidekick.config import IndicatorConfig, load_config

# ---- synthetic scenes --------------------------------------------------------------------------


def tree(shift=(0, 0), glow=0, size=(1280, 720), seed=1):
    """A sparse skill tree: small nodes and links on a dark background."""
    rng = random.Random(seed)
    image = Image.new("RGB", size, (14, 16, 24))
    draw = ImageDraw.Draw(image)
    nodes = [(rng.randrange(-200, 1480), rng.randrange(-200, 920)) for _ in range(260)]
    nodes = [(x + shift[0], y + shift[1]) for x, y in nodes]
    for a, b in itertools.pairwise(nodes):
        if math.dist(a, b) < 260:
            draw.line((*a, *b), fill=(90, 90, 110), width=3)
    for i, (x, y) in enumerate(nodes):
        r = 7 + i % 3 * 4
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(150, 130, 80))
    if glow:  # one node pulses
        x, y = 640, 360
        draw.ellipse((x - glow, y - glow, x + glow, y + glow), fill=(255, 230, 150))
    return image


def tooltip():
    image = tree()
    draw = ImageDraw.Draw(image)
    draw.rectangle((665, 370, 845, 460), fill=(20, 20, 20), outline=(160, 140, 90), width=3)
    for y in range(385, 450, 22):
        draw.line((680, y, 820, y), fill=(220, 220, 220), width=7)
    return image


def scenery(seed=7):
    rng = random.Random(seed)
    image = Image.new("RGB", (1280, 720), (90, 120, 70))
    draw = ImageDraw.Draw(image)
    for _ in range(40):
        x, y = rng.randrange(1280), rng.randrange(720)
        color = tuple(rng.randrange(256) for _ in range(3))
        draw.rectangle((x, y, x + rng.randrange(60, 300), y + rng.randrange(40, 200)), fill=color)
    return image


def jpeg(image):
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=80)
    return out.getvalue()


def fp(image):
    return shapes.fingerprint(image)


NODE = [shapes.Shape("ellipse", ((600, 320), (680, 400)))]
AROUND = shapes.regions(NODE, 1280, 720)

# ---- parsing and mapping -----------------------------------------------------------------------


def parse(spec, width=2560, height=1440):
    [shape] = shapes.parse_shapes([spec], width, height)
    return shape


def test_every_kind_of_shape_is_read():
    box = parse({"type": "box", "x1": 300, "y1": 200, "x2": 100, "y2": 100, "color": "Cyan"})
    assert box == shapes.Shape("box", ((100, 100), (300, 200)), "cyan")
    circle = parse({"type": "circle", "x": 50, "y": 60, "radius": 10, "label": "  take \n this "})
    assert circle.points == ((40, 50), (60, 70))
    assert (circle.color, circle.label) == ("yellow", "take this")
    ellipse = parse({"type": "ellipse", "x": 50, "y": 60, "radius_x": 20, "radius_y": 5})
    assert ellipse.points == ((30, 55), (70, 65))
    arrow = parse({"type": "arrow", "from": [0, 0], "to": [9, 9]})
    assert (arrow.kind, arrow.arrow) == ("path", True)
    path = parse({"type": "path", "points": [[0, 0], [5, 5], [9, 0]]})
    assert (len(path.points), path.arrow) == (3, False)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("circle", "not an object"),
        ({"type": "star"}, "must be one of"),
        ({"type": "circle", "x": 1, "y": 1, "r": 4}, "has no 'r'"),
        ({"type": "circle", "x": 3000, "y": 1, "radius": 4}, "outside the image, which is 2560x1440"),
        ({"type": "circle", "x": 1, "y": -99, "radius": 4}, "outside the image"),
        ({"type": "circle", "x": 1, "y": 1, "radius": 0}, "radius must be from"),
        ({"type": "circle", "x": float("nan"), "y": 1, "radius": 4}, "must be a number"),
        ({"type": "circle", "x": True, "y": 1, "radius": 4}, "must be a number"),
        ({"type": "box", "x1": 5, "y1": 5, "x2": 5, "y2": 50}, "empty"),
        ({"type": "path", "points": [[1, 1]]}, "2 to 100"),
        ({"type": "path", "points": [[1, 1], [1]]}, r"point 2 must be \[x, y\]"),
        ({"type": "path", "points": [[1, 1], [9, 9]], "arrow": 1}, "true or false"),
        ({"type": "arrow", "from": [4, 4], "to": [4, 4]}, "same place"),
        ({"type": "circle", "x": 1, "y": 1, "radius": 4, "color": "puce"}, "unknown color"),
        ({"type": "circle", "x": 1, "y": 1, "radius": 4, "label": "x" * 61}, "longer than"),
        ({"type": "circle", "x": 1, "y": 1, "radius": 4, "label": 5}, "label must be text"),
    ],
)
def test_bad_shapes_are_explained(spec, message):
    with pytest.raises(ValueError, match=message):
        shapes.parse_shapes([spec], 2560, 1440)


def test_slightly_outside_is_moved_to_the_edge_and_the_list_is_limited():
    box = parse({"type": "box", "x1": -20, "y1": 0, "x2": 2590, "y2": 1460})
    assert box.points == ((0, 0), (2560, 1440))
    one = {"type": "circle", "x": 1, "y": 1, "radius": 4}
    with pytest.raises(ValueError, match="too many"):
        shapes.parse_shapes([one] * 41, 100, 100)
    with pytest.raises(ValueError, match="list"):
        shapes.parse_shapes(one, 100, 100)


# ---- layout ------------------------------------------------------------------------------------


def measure(text, pixels):
    return len(text) * pixels // 2, pixels


def test_labels_stay_inside_the_area():
    assert shapes.place_label((100, 100, 200, 200), 80, 20, 1000, 800, 5) == (100, 75)
    assert shapes.place_label((100, 5, 200, 50), 80, 20, 1000, 800, 5) == (100, 55)
    assert shapes.place_label((990, 0, 995, 800), 80, 20, 1000, 800, 5) == (920, 5)


def test_plan_scales_with_the_screen_and_bounds_only_what_is_drawn():
    drawn = shapes.parse_shapes(
        [
            {"type": "box", "x1": 100, "y1": 200, "x2": 300, "y2": 260, "label": "here"},
            {"type": "arrow", "from": [400, 400], "to": [500, 400]},
        ],
        3840,
        2160,
    )
    layout = shapes.plan(drawn, 3840, 2160, measure)
    assert (layout.line, layout.edge, layout.font) == (6, 3, 36)
    assert [s.kind for s in layout.strokes] == ["rect", "line", "head"]
    assert layout.strokes[1].coords[-2:] == (500 - 18, 400)  # stops inside the head
    assert layout.strokes[2].coords[:2] == (500, 400)  # the tip
    x1, y1, x2, y2 = shapes.bounds(layout, 3840, 2160)
    assert x1 < 100 and y1 < 200 and 500 < x2 < 520 and 400 < y2 < 440
    assert shapes.line_width(1080) == 3
    assert shapes.bounds(shapes.plan([], 100, 100, measure), 100, 100) == (0, 0, 1, 1)


def test_preview_draws_bright_lines_with_a_dark_edge():
    drawn = shapes.parse_shapes(
        [
            {"type": "box", "x1": 100, "y1": 100, "x2": 300, "y2": 300, "color": "green",
             "label": "this"},
            {"type": "circle", "x": 500, "y": 200, "radius": 60},
            {"type": "path", "points": [[100, 500], [300, 600]], "arrow": True},
        ],
        1280,
        720,
    )
    white = jpeg(Image.new("RGB", (1280, 720), "white"))
    image = Image.open(io.BytesIO(shapes.render_preview(white, drawn))).convert("RGB")
    assert image.size == (1280, 720)
    r, g, b = image.getpixel((100, 200))
    assert g > 200 and r < 120 and b < 120
    assert sum(image.getpixel((97, 200))) < 200  # the dark edge
    assert sum(image.getpixel((200, 200))) > 700  # inside is untouched


# ---- has the view changed ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "now",
    [
        tree(),
        tree(glow=14),
        ImageEnhance.Brightness(tree()).enhance(1.5),
        ImageEnhance.Brightness(tree()).enhance(0.7),
        tree(shift=(2, 1)),
        tooltip(),
    ],
    ids=["same", "glow", "brighter", "dimmed", "tiny-move", "tooltip"],
)
def test_animation_keeps_the_drawing(now):
    assert not shapes.view_changed(fp(tree()), fp(now), AROUND)


@pytest.mark.parametrize(
    "now",
    [
        tree(shift=(16, 0)),
        tree(shift=(60, 0)),
        tree(shift=(0, -45)),
        tree(shift=(300, 200)),
        scenery(),
        Image.new("RGB", (1280, 720), "black"),
    ],
    ids=["small-pan", "pan-x", "pan-y", "scrolled", "closed", "black"],
)
def test_a_changed_view_is_noticed(now):
    assert shapes.view_changed(fp(tree()), fp(now), AROUND)


def test_a_closed_panel_is_noticed_by_what_was_under_the_shapes():
    open_panel = scenery()
    open_panel.paste(tree().crop((0, 0, 400, 400)), (440, 160))
    assert shapes.view_changed(fp(open_panel), fp(scenery()), AROUND)


def test_plain_views_compare_by_brightness():
    black, white = Image.new("L", (320, 180), 0), Image.new("L", (320, 180), 250)
    assert not shapes.view_changed(black, black, AROUND)
    assert shapes.view_changed(black, white, AROUND)
    assert shapes.view_changed(black, white)


# ---- the annotator -----------------------------------------------------------------------------


class Screen:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def show_drawing(self, drawn, area, seconds):
        self.calls.append(("show", drawn, area, seconds))
        return self.ok

    def move_drawing(self, area):
        self.calls.append(("move", area))

    def hide_drawing(self):
        self.calls.append(("hide",))


class World:
    def __init__(self):
        self.screen = Screen()
        self.view = tree()
        self.window = (-1920, 100, 1920, 1080)
        self.now = 0.0
        self.annotator = Annotator(
            lambda: self.screen,
            lambda area: fp(self.view),
            lambda hwnd: self.window,
            lambda: self.now,
            watch=False,
        )

    def see(self, hwnd=7):
        self.annotator.seen(Shot(jpeg(tree()), 1280, 720, (-1920, 100, 1920, 1080), hwnd))

    def names(self):
        return [c[0] for c in self.screen.calls]


@pytest.fixture
def world():
    w = World()
    w.see()
    return w


SPEC = [{"type": "circle", "x": 640, "y": 360, "radius": 40}]


def test_there_must_be_an_image_first():
    world = World()
    text, drawn = world.annotator.draw(SPEC)
    assert "Call screenshot" in text and not drawn and not world.screen.calls


def test_image_pixels_become_screen_pixels_on_a_monitor_left_of_the_primary(world):
    text, drawn = world.annotator.draw(SPEC, seconds=10)
    [(_, placed, area, seconds)] = world.screen.calls
    assert area == (-1920, 100, 1920, 1080) and seconds == 10
    assert placed[0].points == ((900, 480), (1020, 600))  # 1.5 screen pixels per image pixel
    assert drawn[0].points == ((600, 320), (680, 400))  # back in image pixels for the preview
    assert text.startswith("Drawn: 1 shape on screen for 10 s")


def test_the_window_may_move_but_not_resize_or_vanish(world):
    world.window = (100, -50, 1920, 1080)
    assert world.annotator.draw(SPEC)[1]
    assert world.screen.calls[0][2] == (100, -50, 1920, 1080)
    world.window = (100, -50, 1280, 720)
    assert "resized" in world.annotator.draw(SPEC)[0]
    world.window = None
    assert "minimized" in world.annotator.draw(SPEC)[0]


def test_a_view_that_already_changed_is_not_drawn_on(world):
    world.view = tree(shift=(90, 0))
    assert "no longer matches" in world.annotator.draw(SPEC)[0]
    assert not world.screen.calls
    assert world.annotator.draw(SPEC, keep=True)[1]


def test_add_replace_and_clear(world):
    world.annotator.draw(SPEC)
    text, drawn = world.annotator.draw(SPEC, add=True)
    assert len(drawn) == 2 and "2 shapes" in text
    assert len(world.annotator.draw(SPEC)[1]) == 1
    assert "Nothing added" in world.annotator.draw([], add=True)[0]
    assert world.annotator.draw([])[0] == "Drawing cleared."
    assert world.names()[-1] == "hide" and not world.annotator.drawn
    assert not world.annotator.clear()
    assert "already gone" in world.annotator.draw(SPEC, add=True)[0]
    world.see(hwnd=8)
    assert "another view" in world.annotator.draw(SPEC, add=True)[0]
    with pytest.raises(ValueError, match="at most 40"):
        world.annotator.draw(SPEC * 40, add=True)


def test_seconds_have_limits_and_unsupported_screens_are_reported(world):
    world.annotator.draw(SPEC, seconds=1)
    world.annotator.draw(SPEC, seconds=10_000)
    assert [c[3] for c in world.screen.calls] == [3, 180]
    for bad in (float("nan"), "5", True):
        with pytest.raises(ValueError, match="seconds"):
            world.annotator.draw(SPEC, seconds=bad)
    world.screen.ok = False
    assert "needs Windows" in world.annotator.draw(SPEC)[0]


def test_it_is_removed_when_the_view_stays_changed(world):
    world.annotator.draw(SPEC)
    check = world.annotator.check
    assert check()  # the first look is the reference
    world.view = scenery()
    assert check()  # one odd look (a flash) is not enough
    world.view = tree()
    assert check()
    world.view = scenery()
    assert check()
    assert not check()
    assert world.names() == ["show", "hide"] and not world.annotator.drawn


def test_it_follows_the_window_and_goes_with_it(world):
    world.annotator.draw(SPEC, keep=True)
    world.window = (0, 0, 1920, 1080)
    world.view = scenery()  # ignored: keep
    assert world.annotator.check() and world.annotator.check()
    assert world.screen.calls[-1] == ("move", (0, 0, 1920, 1080))
    world.window = None
    assert not world.annotator.check()
    assert world.names()[-1] == "hide"


def test_watching_ends_with_the_time(world):
    world.annotator.draw(SPEC, seconds=5)
    world.now = 6
    assert not world.annotator.drawn
    assert not world.annotator.check()
    assert not world.annotator.check()


def test_the_watcher_thread_removes_a_stale_drawing(world, monkeypatch):
    monkeypatch.setattr(annotate, "CHECK_SECONDS", 0.01)
    looks = []

    def grab(area):
        looks.append(area)
        return fp(tree() if len(looks) <= 2 else scenery())  # the draw check, then the reference

    annotator = Annotator(lambda: world.screen, grab, lambda hwnd: world.window)
    annotator.seen(Shot(jpeg(tree()), 1280, 720, world.window, 7))
    annotator.draw(SPEC)
    assert wait_for(lambda: world.names() == ["show", "hide"])


# ---- the window --------------------------------------------------------------------------------


@pytest.fixture
def fake_tk(monkeypatch):
    yield install(monkeypatch)
    tkhost.shutdown_shared_host()
    assert FakeTk.leaked_timers == 0


@pytest.fixture
def ind(tmp_path, fake_tk):
    made = indicator.Indicator(IndicatorConfig(sound=False), tmp_path / "state.json", True)
    yield made
    made.close()


def settle(ind):
    ind._host.submit(lambda root: None).result(timeout=2)


def win(kind="drawing"):
    [found] = [w for r in FakeTk.instances for w in r.windows if w.name == f"GameCoach {kind}"]
    return found


def canvas_items():
    [canvas] = win().children
    return list(canvas.items.values())


AREA = (-1920, 0, 1920, 1080)


def boxed(label="go"):
    return [shapes.Shape("box", ((100, 100), (200, 200)), "cyan", label)]


def test_window_is_see_through_click_through_uncaptured_and_small(ind, fake_tk):
    assert ind.show_drawing(boxed(), AREA, 30)
    settle(ind)
    w = win()
    assert w.attrs["-transparentcolor"] == w.opts["bg"]
    assert w.alpha > 0.5 and fake_tk["draggable"][w.hwnd] is False
    assert w.hwnd in fake_tk["exclude"]
    size, x, y = w.geom.replace("+", " ", 2).split()
    assert -1920 < int(x) < -1800 and 0 < int(y) < 100
    assert int(size.split("x")[0]) < 200
    assert [i["shape"] for i in canvas_items()] == ["rectangle"] * 3 + ["text"]
    ind.move_drawing((0, 0, 1920, 1080))
    settle(ind)
    assert int(w.geom.split("+")[1]) == int(x) + 1920
    ind.hide_drawing()
    settle(ind)
    assert w.alpha == 0 and not canvas_items()


def test_arrows_and_ovals_are_drawn(ind):
    ind.show_drawing(
        [
            shapes.Shape("ellipse", ((10, 10), (60, 60))),
            shapes.Shape("path", ((100, 100), (300, 100)), arrow=True),
        ],
        AREA,
        30,
    )
    settle(ind)
    assert {i["shape"] for i in canvas_items()} == {"oval", "line", "polygon"}


def test_the_text_popup_and_its_buttons_stay_above(ind, fake_tk):
    ind.show_text("look at the box")
    ind.show_drawing(boxed(), AREA, 30)
    settle(ind)
    under = dict(fake_tk["under"])  # the latest stacking of each window
    order, above = [], 0
    for _ in under:
        [hwnd] = [h for h, u in under.items() if u == above]
        order.append(hwnd)
        above = hwnd
    assert order[-1] == win().hwnd
    assert set(order[:2]) == {win("close").hwnd, win("history").hwnd}
    assert win("text").hwnd in order


def test_it_goes_after_its_time(ind):
    ind.show_drawing(boxed(), AREA, 0.05)
    assert wait_for(lambda: any(r.windows for r in FakeTk.instances))
    settle(ind)
    assert wait_for(lambda: win().alpha == 0)
    ind.move_drawing(AREA)  # nothing is up any more: ignored
    settle(ind)


def test_drawing_can_be_turned_off(tmp_path, fake_tk):
    off = indicator.Indicator(IndicatorConfig(drawing=False), tmp_path / "s.json", True)
    assert not off.show_drawing(boxed(), AREA, 5)
    off.hide_drawing()
    path = tmp_path / "s.toml"
    path.write_text("[indicator]\ndrawing = 1\n")
    with pytest.raises(ValueError, match="drawing must be true or false"):
        load_config(path)
    assert "GameCoach drawing" in capture.IGNORED_TITLES


# ---- the tools ---------------------------------------------------------------------------------


@pytest.fixture
def tools(monkeypatch):
    world = World()
    monkeypatch.setattr(server, "_annotator", world.annotator)
    monkeypatch.setattr(server, "_cue", lambda *a: None)
    return world


def test_screenshot_is_remembered_and_drawn_on(tools, monkeypatch):
    info = SimpleNamespace(
        title="Game", hwnd=7, left=-1920, top=100, width=1920, height=1080,
        region={"left": -1920, "top": 100, "width": 1920, "height": 1080},
    )
    data = jpeg(tree())
    monkeypatch.setattr(capture, "grab_window_with_info", lambda *a, **k: (data, info))
    server.screenshot(window_title="game")
    text, image = asyncio.run(server.draw_on_screen(SPEC))
    assert "check the aim" in text
    assert Image.open(io.BytesIO(image.data)).size == (1280, 720)
    assert server.clear_drawing() == "Drawing cleared."
    assert server.clear_drawing() == "Nothing was drawn."
    [only] = asyncio.run(server.draw_on_screen(SPEC, preview=False))
    assert only.startswith("Drawn")
    [bad] = asyncio.run(server.draw_on_screen([{"type": "circle", "x": 9999, "y": 0}]))
    assert bad.startswith("Nothing drawn: shape 1: x=9999 is outside")


def test_monitor_screenshots_use_the_monitor_rectangle(tools, monkeypatch):
    union = {"left": -1920, "top": 0, "width": 3840, "height": 1080}
    monkeypatch.setattr(capture, "grab_with_area", lambda **kw: (jpeg(tree()), None))
    monkeypatch.setattr(capture, "list_monitors", lambda: [union])
    server.screenshot(monitor=0)
    assert tools.annotator.shot.area == (-1920, 0, 3840, 1080)
    assert tools.annotator.shot.hwnd == 0


def test_live_frames_are_remembered(tools, monkeypatch):
    frame = Frame(
        0.0, jpeg(tree()), 1280, 720, Image.new("L", THUMB_SIZE), area=(0, 0, 2560, 1440), hwnd=7
    )
    session = SimpleNamespace(running=True, recent=lambda s, c: [frame])
    monkeypatch.setattr(server, "_live", lambda: session)
    server.recent_frames()
    assert tools.annotator.shot == Shot(frame.jpeg, 1280, 720, (0, 0, 2560, 1440), 7)


def test_the_view_comes_from_a_fresh_live_frame_else_a_capture(monkeypatch):
    area = (0, 0, 1280, 720)
    frames = {"live": Frame(0, jpeg(tree()), 1280, 720, None, area=area)}
    grabbed = []

    def make_frame(region, max_width, quality):
        grabbed.append(region)
        return frames["live"]

    session = SimpleNamespace(
        running=True, buffer=SimpleNamespace(latest=lambda: frames["live"])
    )
    monkeypatch.setattr(server, "_session", session)
    monkeypatch.setattr(capture, "make_frame", make_frame)
    monkeypatch.setattr(server.time, "monotonic", lambda: 0.1)
    assert server._fingerprint(area).size == shapes.FINGERPRINT and not grabbed
    server._fingerprint((5, 0, 1280, 720))
    assert grabbed == [{"left": 5, "top": 0, "width": 1280, "height": 720}]


def test_stopping_the_watch_clears_the_drawing(tools):
    tools.see()
    tools.annotator.draw(SPEC, keep=True)

    async def stop():
        return {}

    asyncio.run(server._end_watching(SimpleNamespace(running=False, stop=stop)))
    assert tools.names()[-1] == "hide"


def test_the_tools_are_listed():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"draw_on_screen", "clear_drawing"} <= names
