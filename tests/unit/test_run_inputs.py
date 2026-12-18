"""A workflow's run inputs: the ``#name``s it reads before any of its steps sets them.

A name has no value until a step sets it, so a step reading it earlier needs the run to give it: a config
table column, an optimizer parameter, or a parameter of the exported function. A step further down setting
the name does not give the earlier one a value, nor does a step in the other branch of an ``if``.
"""
from types import SimpleNamespace

import pytest

from ivoryos.runtime.task_conditions import unset_input_problems
from ivoryos.script import Script, ScriptEditor, ScriptRenderer
from tests.unit.test_reused_workflow_scope import recorder, reuse, run, step  # noqa: F401 (recorder is a fixture)


def make_script(steps, stype="script", name="wf"):
    script = Script(name=name, author="tester")
    script.script_dict = {"prep": [], "script": [], "cleanup": [], stype: steps}
    return script


def inputs(steps, stype="script"):
    return ScriptEditor(make_script(steps, stype)).config(stype)


def exported(app, script):
    """The exported Python of ``script``'s main phase, the reused workflows' functions ahead of it."""
    with app.app_context():
        code = ScriptRenderer(script).compile()
    return "\n\n".join(part for part in (code.get("workflows"), code["script"]) if part)


class Lab:
    """The instruments the exported code calls, noting each call."""

    def __init__(self):
        self.calls = []

    def dose_solvent(self, amount_in_ml, rate_ml_per_minute):
        self.calls.append(("dose_solvent", amount_in_ml, rate_ml_per_minute))

    def heat(self, temp):
        self.calls.append(("heat", temp))

    def measure(self):
        self.calls.append(("measure",))
        return 0.5

    def dose(self, amount=None):
        self.calls.append(("dose", amount))

    def read(self):
        self.calls.append(("read",))
        return 0


def call_exported(app, script, **values):
    """Run the exported function of ``script`` with ``values`` as its arguments; the calls it made."""
    lab = Lab()
    namespace = {"deck": SimpleNamespace(sdl=lab), "rec": lab}
    exec(compile(exported(app, script), "<workflow>", "exec"), namespace)
    namespace[script.name](**values)
    return lab.calls


# workflow_1 heats the solution, measures it and saves `score`
workflow_1 = [
    step(1, "deck.sdl", "heat", {"temp": "#temp"}, arg_types={"temp": "float"}),
    step(2, "deck.sdl", "measure", **{"return": "score"}),
]

# workflow_2 doses `score` mL, then reuses workflow_1, which saves a new `score`
workflow_2 = [
    step(1, "deck.sdl", "dose_solvent", {"amount_in_ml": "#score", "rate_ml_per_minute": "#rate_ml_per_minute"},
         arg_types={"amount_in_ml": "float", "rate_ml_per_minute": "float"}),
    reuse(2, "workflow_1", {"temp": "#temp"}, workflow_1),
    step(3, "deck.sdl", "dose_solvent", {"amount_in_ml": "#score", "rate_ml_per_minute": 1.0},
         arg_types={"amount_in_ml": "float", "rate_ml_per_minute": "float"}),
]


def test_a_name_read_before_a_reused_workflow_saves_it_is_an_input():
    assert inputs(workflow_2) == (["score", "rate_ml_per_minute", "temp"],
                                  {"score": "float", "rate_ml_per_minute": "float", "temp": "any"})


def test_the_exported_function_takes_it_and_runs(app):
    script = make_script(workflow_2, name="workflow_2")

    assert "def workflow_2(score: float, rate_ml_per_minute: float, temp):" in exported(app, script)
    # the first dose reads the argument, the second what workflow_1 measured
    assert call_exported(app, script, score=1.5, rate_ml_per_minute=2.0, temp=30.0) == [
        ("dose_solvent", 1.5, 2.0), ("heat", 30.0), ("measure",), ("dose_solvent", 0.5, 1.0)]


def test_a_run_without_it_is_not_started():
    assert unset_input_problems(*inputs(workflow_2)) == [
        f"'{name}' has no value: the workflow reads it before any step sets it, so the run has to give it."
        for name in ("score", "rate_ml_per_minute", "temp")]


def test_the_run_reads_the_value_it_is_given_until_a_step_sets_it(app, recorder):
    steps = [step(1, "rec", "dose", {"amount": "#score"}),
             reuse(2, "workflow_1", {}, [step(1, "rec", "read", **{"return": "score"})]),
             step(3, "rec", "dose", {"amount": "#score"})]

    assert inputs(steps)[0] == ["score"]
    [context] = run(app, steps, [{"score": 1.5}])
    assert recorder.calls == [("dose", 1.5), ("read",), ("dose", 7.0)]
    assert context == {"score": 7.0}


def dose(id, name, **extra):
    return step(id, "rec", "dose", {"amount": f"#{name}"}, arg_types={"amount": "float"}, **extra)


def read(id, name, **extra):
    return step(id, "rec", "read", **{"return": name}, **extra)


def variable(id, name, statement, arg_type="int", **extra):
    return step(id, "variable", name, {"statement": statement}, arg_types={"statement": arg_type}, **extra)


def math(id, name, statement, **extra):
    return step(id, "math_variable", name, {"statement": statement}, arg_types={"statement": "float"}, **extra)


def block(instrument, statement, uuid, *rows):
    """An if, while or repeat block with ``rows`` inside; an ``"else"`` in ``rows`` is its else row."""
    opener = step(0, instrument, instrument, {"statement": statement}, uuid=uuid,
                  arg_types={"statement": "int" if instrument == "repeat" else ""})
    inside = [step(0, instrument, "else", uuid=uuid) if row == "else" else row for row in rows]
    return [opener, *inside, step(0, instrument, f"end{instrument}", uuid=uuid)]


def steps_of(*parts):
    """The rows in order, numbered as the canvas numbers them."""
    rows = [row for part in parts for row in (part if isinstance(part, list) else [part])]
    return [{**row, "id": index} for index, row in enumerate(rows, start=1)]


ORDER_CASES = {
    "set further down": (steps_of(dose(1, "x"), variable(2, "x", 1)), ["x"]),
    "set above": (steps_of(variable(1, "x", 1), dose(2, "x")), []),
    "saved above": (steps_of(read(1, "x"), dose(2, "x")), []),
    "saved further down": (steps_of(dose(1, "x"), read(2, "x")), ["x"]),
    "reads itself": (steps_of(math(1, "x", "#x + 1")), ["x"]),
    "set in a loop body further down": (steps_of(block("repeat", 2, "r", dose(1, "x"), read(2, "x"))), ["x"]),
    "set in a while body it tests": (steps_of(block("while", "#more", "w", read(1, "more"))), ["more"]),
    "repeat count set in its body": (steps_of(block("repeat", "#n", "r", variable(1, "n", 2))), ["n"]),
    "set in a loop body above": (steps_of(block("repeat", 2, "r", read(1, "x")), dose(2, "x")), []),
    "counter set before its while": (
        steps_of(variable(1, "i", 0), block("while", "#i < 3", "w", math(2, "i", "#i + 1"))), []),
    "set in the if branch, read in the else": (
        steps_of(block("if", "True", "b", read(1, "x"), "else", dose(2, "x"))), ["x"]),
    "set in both branches, read after": (
        steps_of(block("if", "True", "b", variable(1, "x", 1), "else", variable(2, "x", 2)), dose(3, "x")), []),
    # a name only one branch sets counts as set after the block, as one a loop body sets does, rather than
    # making every value an if sets an input of the run
    "set in the if branch, read after": (
        steps_of(block("if", "True", "b", variable(1, "x", 1), "else"), dose(2, "x")), []),
    "set in an outer branch, read in an inner else": (
        steps_of(block("if", "True", "a", read(1, "x"),
                       *block("if", "True", "b", read(2, "y"), "else", dose(3, "x")),
                       "else", dose(4, "y"))), ["y"]),
    "set in an inner branch, read in the outer else": (
        steps_of(block("if", "True", "a", *block("if", "True", "b", read(1, "x"), "else"),
                       "else", dose(2, "x"))), ["x"]),
}


@pytest.mark.parametrize("steps, expected", ORDER_CASES.values(), ids=ORDER_CASES.keys())
def test_inputs_follow_the_order_steps_run_in(steps, expected):
    assert inputs(steps)[0] == expected


@pytest.mark.parametrize("steps, expected", ORDER_CASES.values(), ids=ORDER_CASES.keys())
def test_the_exported_function_has_a_value_for_every_name_it_reads(app, steps, expected):
    script = make_script(steps)
    call_exported(app, script, **{name: 1 for name in expected})


def test_a_repeat_count_set_in_its_body_is_typed_by_the_repeat():
    assert inputs(ORDER_CASES["repeat count set in its body"][0])[1] == {"n": "int"}


def test_a_disabled_step_sets_nothing():
    assert inputs(steps_of(variable(1, "x", 1, disabled=True), dose(2, "x")))[0] == ["x"]
    assert inputs(steps_of(read(1, "x", disabled=True), dose(2, "x")))[0] == ["x"]


def test_a_disabled_step_reads_nothing():
    assert inputs(steps_of(dose(1, "x", disabled=True)))[0] == []
    # so it does not make the name an input ahead of the step that sets it
    assert inputs(steps_of(dose(1, "x", disabled=True), read(2, "x"), dose(3, "x")))[0] == []


def test_the_steps_of_a_disabled_block_neither_read_nor_set():
    rows = block("if", "#flag", "b", variable(1, "x", 1), dose(2, "y"))
    for row in rows[::len(rows) - 1]:  # toggling a block disables its own rows, not the steps inside
        row["disabled"] = True
    assert inputs(steps_of(rows, dose(3, "x")))[0] == ["x"]


def test_a_reused_workflows_own_steps_read_in_its_scope():
    workflow = [dose(1, "level"), dose(2, "inner_only")]

    assert inputs(steps_of(reuse(1, "w", {"level": "#amount"}, workflow)))[0] == ["amount"]


def test_a_reused_workflows_variable_read_above_it_is_an_input():
    workflow = [variable(1, "doubled", "#amount * 2", "float")]

    assert inputs(steps_of(dose(1, "doubled"), reuse(2, "w", {"amount": 2}, workflow)))[0] == ["doubled"]
    assert inputs(steps_of(reuse(1, "w", {"amount": 2}, workflow), dose(2, "doubled")))[0] == []


def test_a_value_it_hands_back_under_another_name_sets_that_name_only():
    hands_back_x_2 = reuse(1, "w", {}, [read(1, "x")], saved_as=["x_2"])

    assert inputs(steps_of(hands_back_x_2, dose(2, "x_2")))[0] == []
    assert inputs(steps_of(hands_back_x_2, dose(2, "x")))[0] == ["x"]


def test_a_reused_workflow_reading_a_name_before_setting_it_takes_it_as_an_argument(app):
    # workflow_2, reused elsewhere, still has score as a parameter, and its step gives it
    outer = make_script(steps_of(reuse(1, "workflow_2", {"score": 2.5, "rate_ml_per_minute": 3.0, "temp": 40.0},
                                       workflow_2)), name="outer")

    code = exported(app, outer)
    assert "def workflow_2(score: float, rate_ml_per_minute: float, temp):" in code
    assert call_exported(app, outer) == [
        ("dose_solvent", 2.5, 3.0), ("heat", 40.0), ("measure",), ("dose_solvent", 0.5, 1.0)]


def test_prep_and_cleanup_follow_the_order_too():
    rows = steps_of(dose(1, "x"), variable(2, "x", 1), variable(3, "y", 1), dose(4, "y"))

    assert inputs(rows, "prep")[0] == ["x"]
    assert inputs(rows, "cleanup")[0] == ["x"]


def test_the_designer_offers_inputs_and_the_names_set_above_a_step():
    editor = ScriptEditor(make_script(steps_of(dose(1, "x"), variable(2, "x", 1), dose(3, "y"),
                                               variable(4, "z", 1), dose(5, "z"))))

    # a name set further down is not an input of the run, so it is not offered above the step setting it
    assert editor.get_autocomplete_variables(before_id=1) == ["#x", "#y"]
    # x is set above step 3, so it is offered by name
    assert editor.get_autocomplete_variables(before_id=3) == ["x", "#y"]
