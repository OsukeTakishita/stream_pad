import ast
import pathlib
import queue


SOURCE = pathlib.Path(__file__).resolve().parents[1] / "stream_pad.py"


class StopWorker(Exception):
    pass


class FakeMouseQueue:
    def __init__(self, events):
        self.events = list(events)

    def get(self, timeout=None):
        if self.events:
            return self.events.pop(0)
        raise StopWorker

    def get_nowait(self):
        if self.events:
            return self.events.pop(0)
        raise queue.Empty


class FakePyAutoGUI:
    PAUSE = None


class FakeUser32:
    def __init__(self):
        self.moves = []

    def mouse_event(self, event, dx, dy, data, extra):
        self.moves.append((event, dx, dy, data, extra))


class FakeWindll:
    def __init__(self):
        self.user32 = FakeUser32()


class FakeCtypes:
    def __init__(self):
        self.windll = FakeWindll()


def load_mouse_worker(events):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    worker = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "mouse_worker"
    )
    ctypes = FakeCtypes()
    native_moves = []
    namespace = {
        "queue": queue,
        "mouse_queue": FakeMouseQueue(events),
        "pyautogui": FakePyAutoGUI(),
        "ctypes": ctypes,
        "MOUSEEVENTF_MOVE": 1,
        "MOUSEEVENTF_WHEEL": 2,
        "MOUSEEVENTF_HWHEEL": 4,
        "move_mouse_native": lambda dx, dy: native_moves.append((dx, dy)),
    }
    exec(compile(ast.Module(body=[worker], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace["mouse_worker"], namespace, ctypes, native_moves


def test_mouse_worker_batches_move_and_uses_short_wait_while_moving():
    worker, namespace, _, native_moves = load_mouse_worker(
        [{"action": "move", "dx": 10, "dy": -4}]
    )

    try:
        worker()
    except StopWorker:
        pass
    else:
        raise AssertionError("worker should stop when the fake queue is exhausted")

    assert native_moves == [(3, -1)]
    assert namespace["pyautogui"].PAUSE == 0


def test_mouse_worker_processes_queued_click_before_waiting_again():
    worker, namespace, _, _ = load_mouse_worker(
        [{"action": "click", "button": "right"}]
    )
    calls = []
    namespace["pyautogui"].click = lambda **kwargs: calls.append(kwargs)

    try:
        worker()
    except StopWorker:
        pass
    else:
        raise AssertionError("worker should stop when the fake queue is exhausted")

    assert calls == [{"button": "right"}]
