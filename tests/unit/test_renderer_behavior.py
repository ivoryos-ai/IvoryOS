import os
import time
from enum import Enum
from types import SimpleNamespace

from ivoryos.script import Script, ScriptRenderer


class RenderChoice(Enum):
    A = "a"


def action(instrument, name, args=None, return_value="", **extra):
    data = {
        "id": extra.pop("id", 1),
        "uuid": extra.pop("uuid", 1),
        "instrument": instrument,
        "action": name,
        "args": args or {},
        "return": return_value,
        "arg_types": extra.pop("arg_types", {}),
    }
    data.update(extra)
    return data


def test_render_script_lines_formats_common_action_types():
    script = Script(author="tester")
    renderer = ScriptRenderer(script)
    script_dict = {
        "prep": [],
        "script": [
            action("variable", "count", {"statement": 1}, id=1, arg_types={"statement": "int"}),
            action("if", "if", {"statement": "count > 0"}, id=2),
            action("wait", "wait", {"statement": "#delay"}, id=3),
            action("if", "else", {}, id=4),
            action("input", "sample", {"statement": "Sample?", "variable": "sample"}, id=5),
            action("if", "endif", {}, id=6),
            action("math_variable", "total", {"statement": "#count + 1"}, id=7),
            action("deck.pump", "dose", {"amount": 1}, "result", id=8),
        ],
        "cleanup": [],
    }

    lines = renderer.render_script_lines(script_dict)["script"]

    assert lines == [
        "count = int(1)",
        "if count > 0:",
        "    time.sleep(delay)",
        "else:",
        "    sample = input('Sample?')",
        "# endif",
        "total = #count + 1",
        "result = deck.pump.dose(amount=1)",
    ]


def test_render_nested_script_lines_handles_workflows_properties_and_comments():
    script = Script(author="tester")
    renderer = ScriptRenderer(script)
    script_dict = {
        "prep": [],
        "script": [
            action(
                "workflows",
                "child_workflow",
                {"sample": "#sample", "label": "A"},
                # the one value it saves, under the name typed for it
                "child_result",
                workflow=[action("comment", "comment", {"statement": "nested"}, id=1),
                          action("deck.heater", "read", {}, "reading", id=2)],
                id=1,
            ),
            action("deck.heater", "temperature_(setter)", {"value": "#target"}, id=2),
            action("deck.heater", "temperature", {}, "actual", id=3),
            action("comment", "comment", {"statement": "#actual"}, id=4),
        ],
        "cleanup": [],
    }
    interface_schema = {
        "deck.heater": {
            "temperature": {"is_property": True}
        }
    }

    nodes = renderer.render_nested_script_lines(script_dict, interface_schema=interface_schema)["script"]

    assert nodes[0]["type"] == "workflow"
    assert nodes[0]["code"] == "child_result = child_workflow(sample=#sample, label=A)"
    assert nodes[0]["children"][0]["code"] == "    print('nested')"
    assert nodes[1]["code"] == "deck.heater.temperature = target"
    assert nodes[2]["code"] == "actual = deck.heater.temperature"
    assert nodes[3]["code"] == "print(actual)"


def test_compile_generates_headers_builtins_returns_and_required_imports(tmp_path):
    script = Script(name="My Workflow", author="tester", deck="my_deck")
    script.script_dict["script"] = [
        action("variable", "count", {"statement": 1}, id=1, arg_types={"statement": "int"}),
        action("input", "sample", {"statement": "Sample?", "variable": "sample", "variable_type": "str"}, "sample", id=2),
        action("wait", "wait", {"statement": 0.1}, id=3),
        action("pause", "pause", {"statement": "Check"}, id=4),
        action("math_variable", "total", {"statement": "#count + 2"}, id=5, arg_types={"statement": "float"}),
        action(
            "deck.pump",
            "dose",
            {"amount": "#total", "choice": "a"},
            ["first", "second"],
            id=6,
            arg_types={"amount": "float", "choice": "Enum:tests.unit.test_renderer_behavior.RenderChoice"},
        ),
    ]

    renderer = ScriptRenderer(script)
    compiled = renderer.compile(script_path=str(tmp_path) + os.sep)

    assert "def My_Workflow():" in compiled["script"]
    assert "sample = input('Sample?')" in compiled["script"]
    assert "time.sleep(0.1)" in compiled["script"]
    assert "pause('''Check''')" in compiled["script"]
    assert "total = float(count + 2)" in compiled["script"]
    # the member by its key, also for a step saved when steps stored the value ('a')
    assert "__ivoryos_result = deck.pump.dose(**{'amount': total, 'choice': RenderChoice.A})" in compiled["script"]
    assert "return {" in compiled["script"]
    assert "'sample':sample" in compiled["script"]
    assert "'first':first" in compiled["script"]
    assert "'second':second" in compiled["script"]

    imports = renderer.get_required_imports()
    assert "import my_deck as deck" in imports
    assert "from tests.unit.test_renderer_behavior import RenderChoice" in imports

    written = tmp_path / "My_Workflow.py"
    assert written.exists()
    file_text = written.read_text()
    assert "deck = None" not in file_text
    assert "def pause(reason=\"Manual intervention required\")" in file_text


def test_compile_handles_blank_repeat_and_pause_saved_by_older_drafts():
    script = Script(name="Old Draft", author="tester")
    script.script_dict["script"] = [
        action("repeat", "repeat", {"statement": None}, id=1, uuid=7, arg_types={"statement": "int"}),
        action("pause", "pause", {"statement": 1}, id=2, arg_types={"statement": "str"}),
        action("repeat", "endrepeat", {}, id=3, uuid=7),
    ]

    compiled = ScriptRenderer(script).compile()["script"]

    assert "for _ in range(1):" in compiled
    assert "pause('''1''')" in compiled


def test_compile_batch_mode_uses_param_list_and_result_storage():
    script = Script(name="Batch Run", author="tester")
    script.script_dict["script"] = [
        action("variable", "seed", {"statement": 1}, id=1, arg_types={"statement": "int"}),
        action("deck.pump", "dose", {"amount": "#configured_amount"}, "reading", id=2, arg_types={"amount": "float"}),
    ]

    compiled = ScriptRenderer(script).compile(batch=True)["script"]

    assert "def Batch_Run(param_list):" in compiled
    assert '"""Batch mode is experimental and may have bugs."""' in compiled
    assert "for param in param_list:" in compiled
    assert "configured_amount = param['configured_amount']" in compiled
    assert "param['reading'] = reading" in compiled
    assert "return param_list" in compiled


def test_an_optional_enum_argument_is_written_as_its_member():
    """``Optional[Enum]`` is recorded as a list of types; batch mode writes the same call."""
    renderer = ScriptRenderer(Script(author="tester"))
    arg_types = {"choice": ["Enum:tests.unit.test_renderer_behavior.RenderChoice", "NoneType"], "amount": "float"}

    assert renderer._process_dict_args({"choice": "A", "amount": 5.0}, arg_types) == "{'choice': RenderChoice.A, 'amount': 5.0}"
    assert renderer._process_dict_args({"choice": None}, arg_types) == "{'choice': None}"


def test_an_optional_literal_input_is_typed_in_the_workflow_header():
    script = Script(name="Mix", author="tester")
    script.script_dict["script"] = [
        action("deck.mixer", "mix", {"level": "#level"}, id=1, arg_types={"level": ["Literal:low,high", "NoneType"]}),
    ]
    renderer = ScriptRenderer(script)

    assert "def Mix(level: Optional[Literal['low', 'high']]):" in renderer.compile()["script"]
    assert {"from typing import Literal", "from typing import Optional"} <= set(renderer.get_required_imports().splitlines())


class Part:
    """A deck instrument that notes each call; ``read`` gives 7.0."""

    def __init__(self, name, calls):
        self.name, self.calls = name, calls

    def __getattr__(self, method):
        def call(**kwargs):
            self.calls.append((f"{self.name}.{method}", kwargs))
            return 7.0 if method == "read" else None
        return call


def exported(script):
    """The script's export as the downloaded file defines it, and the deck calls it makes."""
    calls = []
    namespace = {"deck": SimpleNamespace(pump=Part("pump", calls), log=Part("log", calls)), "time": time}
    for code in ScriptRenderer(script).compile().values():
        exec(code, namespace)
    return namespace, calls


def test_a_reused_workflow_is_a_function_of_its_own_that_its_step_calls():
    """Its arguments as a deck step's are: an Enum as its member, text quoted, a tuple as a tuple."""
    choice_type = ["Enum:tests.unit.test_renderer_behavior.RenderChoice", "NoneType"]
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action(
            "workflows",
            "inner",
            {"choice": "A", "label": "it's", "position": [1.5, 2.5], "amount": "#amount", "count": 2},
            id=1,
            arg_types={"choice": choice_type, "label": "str", "position": "tuple", "amount": "float", "count": "int"},
            workflow=[action("deck.pump", "dose",
                             {"choice": "#choice", "label": "#label", "position": "#position", "amount": "#amount",
                              "count": "#count"}, "dosed", id=1,
                             arg_types={"choice": choice_type, "label": "str", "position": "tuple",
                                        "amount": "float", "count": "int"})],
        ),
    ]

    compiled = ScriptRenderer(script).compile()

    assert list(compiled) == ["workflows", "script"]
    assert "def inner(choice: Optional[RenderChoice], label: str, position: tuple, amount: float, count: int):" in compiled["workflows"]
    assert compiled["workflows"].splitlines()[-1].strip() == "return dosed"
    assert ("dosed = inner(choice=RenderChoice.A, label=\"it's\", position=(1.5, 2.5), amount=amount, count=2)\n"
            in compiled["script"])
    # nothing of it is written into the calling function
    assert "choice = " not in compiled["script"]


def test_the_imports_include_what_a_reused_workflows_own_steps_need():
    """An Enum chosen inside the embedded workflow, and nowhere else, is still imported."""
    script = Script(name="Outer", author="tester", deck="my_deck")
    script.script_dict["script"] = [
        action("workflows", "inner", {}, id=1,
               workflow=[action("deck.pump", "dose", {"choice": "A"}, id=1,
                                arg_types={"choice": "Enum:tests.unit.test_renderer_behavior.RenderChoice"})]),
    ]
    renderer = ScriptRenderer(script)

    assert "deck.pump.dose(**{'choice': RenderChoice.A})" in renderer.compile()["workflows"]
    assert "from tests.unit.test_renderer_behavior import RenderChoice" in renderer.get_required_imports()


def test_the_export_hands_back_a_reused_workflows_variables_but_not_its_arguments():
    """As the run does: the variable it sets replaces the calling workflow's, the argument it is given does not."""
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("variable", "note", {"statement": '"outer"'}, id=1, arg_types={"statement": "str"}),
        action("variable", "amount", {"statement": 1}, id=2, arg_types={"statement": "int"}),
        action("workflows", "warm", {"amount": 5}, id=3, arg_types={"amount": "int"}, workflow=[
            action("variable", "note", {"statement": '"inner"'}, id=1, arg_types={"statement": "str"}),
            action("deck.pump", "dose", {"amount": "#amount"}, id=2, arg_types={"amount": "int"}),
        ]),
        action("deck.pump", "dose", {"amount": "#amount"}, id=4, arg_types={"amount": "int"}),
        action("deck.log", "write", {"text": "#note"}, id=5, arg_types={"text": "str"}),
    ]

    namespace, calls = exported(script)
    namespace["Outer"]()

    compiled = ScriptRenderer(script).compile()
    assert compiled["workflows"].splitlines()[-1].strip() == "return note"
    assert "note = warm(amount=5)\n" in compiled["script"]
    assert calls == [("pump.dose", {"amount": 5}), ("pump.dose", {"amount": 1}), ("log.write", {"text": "inner"})]


def test_a_workflow_reused_inside_another_is_defined_first_and_hands_back_what_it_saves():
    inner = [
        action("deck.pump", "dose", {"amount": "#level"}, id=1, arg_types={"amount": "float"}),
        action("deck.pump", "read", {}, "reading", id=2),
    ]
    middle = [
        action("workflows", "inner", {"level": "#amount"}, id=1, arg_types={"level": "float"}, workflow=inner),
        action("deck.pump", "dose", {"amount": "#reading"}, id=2, arg_types={"amount": "float"}),
    ]
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "middle", {"amount": 4}, id=1, arg_types={"amount": "float"}, workflow=middle),
        action("deck.log", "write", {"text": "#reading"}, id=2, arg_types={"text": "str"}),
    ]

    namespace, calls = exported(script)
    namespace["Outer"]()

    workflows = ScriptRenderer(script).compile()["workflows"]
    assert workflows.index("def inner(") < workflows.index("def middle(")
    assert calls == [("pump.dose", {"amount": 4}), ("pump.read", {}), ("pump.dose", {"amount": 7.0}),
                     ("log.write", {"text": 7.0})]


def test_a_workflow_reused_twice_is_written_once_and_another_save_of_it_apart():
    dose = [action("deck.pump", "dose", {"amount": "#amount"}, id=1, arg_types={"amount": "float"})]
    dose_and_read = dose + [action("deck.pump", "read", {}, id=2)]
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "dosing", {"amount": 1}, id=1, arg_types={"amount": "float"}, workflow=dose),
        action("workflows", "dosing", {"amount": 2}, id=2, arg_types={"amount": "float"}, workflow=dose),
        action("workflows", "dosing", {"amount": 3}, id=3, arg_types={"amount": "float"}, workflow=dose_and_read),
    ]

    compiled = ScriptRenderer(script).compile()

    assert compiled["workflows"].count("def dosing(") == 1
    assert compiled["workflows"].count("def dosing_2(") == 1
    assert [line.strip() for line in compiled["script"].splitlines()[1:]] == [
        "dosing(amount=1)", "dosing(amount=2)", "dosing_2(amount=3)"]


def test_an_argument_without_a_value_is_none_and_one_the_workflow_does_not_use_is_left_out():
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {"amount": 5, "unused": 1}, id=1, workflow=[
            action("deck.pump", "dose", {"amount": "#amount", "rate": "#rate"}, id=1),
        ]),
    ]

    assert "inner(amount=5, rate=None)" in ScriptRenderer(script).compile()["script"]


def test_an_async_step_inside_makes_its_function_async_and_awaited():
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {}, id=1, workflow=[action("deck.pump", "dose", {}, id=1, coroutine=True)]),
    ]

    compiled = ScriptRenderer(script).compile()

    assert compiled["workflows"].startswith("async def inner():")
    assert compiled["script"].startswith("async def Outer():")
    assert "await inner()" in compiled["script"]


def test_batch_mode_calls_it_once_per_sample_and_keeps_what_it_saves_in_the_sample():
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {"amount": "#amount"}, id=1, arg_types={"amount": "float"}, workflow=[
            action("deck.pump", "read", {"amount": "#amount"}, "reading", id=1, arg_types={"amount": "float"}),
        ]),
    ]

    compiled = ScriptRenderer(script).compile(batch=True)["script"]

    assert ("for param in param_list:\n\t\tamount = param['amount']\n\t\treading = inner(amount=amount)"
            "\n\t\tparam['reading'] = reading") in compiled


def test_the_call_takes_each_value_out_under_the_name_its_step_gives_it():
    """Renamed, so the calling workflow's x stays; a value whose box is empty keeps its own name."""
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("variable", "x", {"statement": 5}, id=1, arg_types={"statement": "int"}),
        action("workflows", "inner", {}, ["x_2", "", "z"], id=2, workflow=[
            action("deck.pump", "read", {}, "x", id=1),
            action("deck.pump", "read", {}, "y", id=2),
            action("deck.pump", "read", {}, "z", id=3),
        ]),
        action("deck.log", "write", {"text": "#x"}, id=3, arg_types={"text": "str"}),
    ]

    compiled = ScriptRenderer(script).compile()
    namespace, calls = exported(script)
    result = namespace["Outer"]()

    # the values come back as plain values, unpacked in the order the function returns them
    assert compiled["workflows"].splitlines()[-1].strip() == "return x, y, z"
    assert "\tx_2, y, z = inner()\n" in compiled["script"]
    assert calls[-1] == ("log.write", {"text": 5})
    # it returns what it saves, as any workflow does
    assert result == {"x_2": 7.0, "y": 7.0, "z": 7.0}


def test_one_value_renamed_is_taken_out_of_the_call_under_its_new_name():
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {}, ["reused_reading"], id=1, workflow=[
            action("deck.pump", "read", {}, "reading", id=1),
        ]),
    ]

    assert "reused_reading = inner()\n" in ScriptRenderer(script).compile()["script"]


def test_in_batch_mode_a_renamed_value_goes_to_the_sample_under_its_new_name():
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {}, ["first", "second"], id=1, workflow=[
            action("deck.pump", "read", {}, "x", id=1),
            action("deck.pump", "read", {}, "y", id=2),
        ]),
    ]

    compiled = ScriptRenderer(script).compile(batch=True)["script"]

    assert ("for param in param_list:\n\t\tfirst, second = inner()"
            "\n\t\tparam['first'] = first\n\t\tparam['second'] = second") in compiled


def test_a_workflow_reused_inside_another_hands_back_what_it_renames():
    inner = [action("deck.pump", "read", {}, "reading", id=1)]
    middle = [
        action("workflows", "inner", {}, ["inner_reading"], id=1, workflow=inner),
        action("deck.pump", "dose", {"amount": "#inner_reading"}, id=2, arg_types={"amount": "float"}),
    ]
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "middle", {}, ["outer_reading"], id=1, workflow=middle),
    ]

    compiled = ScriptRenderer(script).compile()
    namespace, calls = exported(script)

    assert "\tinner_reading = inner()\n" in compiled["workflows"]
    assert compiled["workflows"].splitlines()[-1].strip() == "return inner_reading"
    assert namespace["Outer"]() == {"outer_reading": 7.0}
    assert calls == [("pump.read", {}), ("pump.dose", {"amount": 7.0})]


def test_a_reused_workflow_returns_plain_values_that_its_call_unpacks_in_order():
    """What it saves comes first, then the variables it sets; each lands under the name its step gives it."""
    script = Script(name="Outer", author="tester")
    script.script_dict["script"] = [
        action("workflows", "inner", {}, ["reading"], id=1, workflow=[
            action("variable", "a", {"statement": 1}, id=1, arg_types={"statement": "int"}),
            action("deck.pump", "read", {}, "r", id=2),
            action("variable", "b", {"statement": 2}, id=3, arg_types={"statement": "int"}),
        ]),
        action("deck.log", "write", {"text": "#reading"}, id=2, arg_types={"text": "str"}),
        action("deck.log", "write", {"text": "#a"}, id=3, arg_types={"text": "str"}),
        action("deck.log", "write", {"text": "#b"}, id=4, arg_types={"text": "str"}),
    ]

    compiled = ScriptRenderer(script).compile()
    namespace, calls = exported(script)
    namespace["Outer"]()

    assert compiled["workflows"].splitlines()[-1].strip() == "return r, a, b"
    assert "\treading, a, b = inner()\n" in compiled["script"]
    assert "__ivoryos_result" not in compiled["workflows"] + compiled["script"]
    assert calls[-3:] == [("log.write", {"text": 7.0}), ("log.write", {"text": 1}), ("log.write", {"text": 2})]
    # the run's own function still returns a dict
    assert compiled["script"].splitlines()[-1].strip().startswith("return {")
