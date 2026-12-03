import threading

from PIL import Image

from gamecoach_mcp.buffer import FrameBuffer
from gamecoach_mcp.frames import THUMB_SIZE, Frame

THUMB = Image.new("L", THUMB_SIZE)


def fr(t: float) -> Frame:
    return Frame(t=t, jpeg=b"", width=1, height=1, thumb=THUMB)


def test_empty():
    b = FrameBuffer(10)
    assert len(b) == 0
    assert b.latest() is None
    assert b.window(5) == []


def test_append_drops_old():
    b = FrameBuffer(2.0)
    for i in range(10):
        b.append(fr(i * 0.5))  # 0.0 .. 4.5
    assert b.latest().t == 4.5
    assert [f.t for f in b.window(100)] == [2.5, 3.0, 3.5, 4.0, 4.5]
    assert len(b) == 5


def test_window_relative_to_newest():
    b = FrameBuffer(60)
    for i in range(10):
        b.append(fr(100 + i))
    assert [f.t for f in b.window(2)] == [107, 108, 109]
    assert [f.t for f in b.window(0)] == [109]


def test_thread_safe():
    b = FrameBuffer(1e9)

    def writer(k):
        for i in range(1000):
            b.append(fr(k * 1000 + i))

    def reader():
        for _ in range(1000):
            b.window(5)
            b.latest()
            len(b)

    ts = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    ts += [threading.Thread(target=reader) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(b) == 4000
