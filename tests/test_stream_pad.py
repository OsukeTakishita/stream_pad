import ast
import pathlib
import uuid


SOURCE = pathlib.Path(__file__).resolve().parents[1] / "stream_pad.py"


def load_config_helpers():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    wanted = {"clamp", "ensure_button_defaults", "find_button_by_id"}
    nodes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.Assign))
        and (
            isinstance(node, ast.FunctionDef) and node.name in wanted
            or isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "ALLOWED_TYPES"
                for target in node.targets
            )
        )
    ]
    namespace = {"uuid": uuid}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace


def test_button_defaults_and_invalid_type_fallback():
    helpers = load_config_helpers()
    button = helpers["ensure_button_defaults"](
        {"label": 12, "type": "unknown", "val": None}
    )

    assert button["label"] == "12"
    assert button["type"] == "key"
    assert button["val"] == "None"
    assert button["w"] == 2
    assert button["h"] == 2
    assert button["id"].startswith("btn_")


def test_button_dimensions_are_clamped():
    normalize = load_config_helpers()["ensure_button_defaults"]

    button = normalize({"w": 99, "h": -4, "x": 3, "y": 5})

    assert button["w"] == 12
    assert button["h"] == 1
    assert button["x"] == 3
    assert button["y"] == 5


def test_find_button_by_id_returns_match_or_none():
    find = load_config_helpers()["find_button_by_id"]
    buttons = [{"id": "one"}, {"id": "two"}]

    assert find(buttons, "two") == buttons[1]
    assert find(buttons, "missing") is None
