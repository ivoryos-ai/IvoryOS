"""A reused workflow's steps read their names in a scope of its own, as the function it is exported as does.

Inside it, its blocks (if, repeat, while), its variables and its steps read its arguments and its own values,
never the calling workflow's. What it sets and saves comes back out as it is set, as it always has: its
variables under their own names, the values its steps save under the names its step gives them. Its arguments
stay inside.
"""
import asyncio
from unittest.mock import MagicMock

import pytest

from ivoryos.models import WorkflowPhase, WorkflowRun, WorkflowStep, db
from ivoryos.runtime.control_flow import validate_and_nest_control_flow
from ivoryos.runtime.runner_runtime import global_state
from ivoryos.runtime.script_runner import ScriptRunner
from ivoryos.script import Script, ScriptEditor


class Recorder:
    """An instrument that notes each call."""

    def __init__(self):
        self.calls = []

    def dose(self, amount=None):
        self.calls.append(("dose", amount))

    def read(self):
        self.calls.append(("read",))
        return 7.0


@pytest.fixture
def recorder(monkeypatch):
    instrument = Recorder()
    monkeypatch.setitem(global_state.defined_variables, "rec", instrument)
    return instrument


def step(id, instrument, action, args=None, uuid=None, **extra):
    return {"id": id, "uuid": uuid or id, "instrument": instrument, "action": action,
            "args": args or {}, "return": "", "arg_types": {}, **extra}


def reuse(id, name, args, workflow, saved_as=""):
    return step(id, "workflows", name, args, workflow=workflow, **{"return": saved_as})


def run(app, steps, contexts):
    with app.app_context():
        db.create_all()
        workflow_run = WorkflowRun(name="r", platform="p")
        db.session.add(workflow_run)
        db.session.flush()
        phase = WorkflowPhase(run_id=workflow_run.id, name="script")
        db.session.add(phase)
        db.session.commit()

        runner = ScriptRunner()
        runner.logger = MagicMock()
        runner.socketio = MagicMock()
        # an error pauses for the operator, and nothing would resume it here
        runner.toggle_pause = MagicMock(side_effect=AssertionError("a step failed"))
        asyncio.run(runner._execute_steps_batched(validate_and_nest_control_flow(steps), contexts,
                                                  phase_id=phase.id, section_name="script"))
        # what each step recorded: the sample's values when it ended
        run.records = [record.output for record in
                       WorkflowStep.query.filter_by(phase_id=phase.id).order_by(WorkflowStep.id)]
    return contexts


dose_amount_twice = [
    step(1, "repeat", "repeat", {"statement": 2}, uuid="r"),
    step(2, "rec", "dose", {"amount": "#amount"}),
    step(3, "repeat", "endrepeat", uuid="r"),
]


def test_a_step_inside_its_repeat_reads_its_argument(app, recorder):
    run(app, [reuse(1, "dose_twice", {"amount": 5}, dose_amount_twice)], [{}])

    assert recorder.calls == [("dose", 5), ("dose", 5)]


def test_the_calling_workflows_value_of_the_same_name_is_not_read(app, recorder):
    run(app, [reuse(1, "dose_twice", {"amount": 5}, dose_amount_twice)], [{"amount": 99}])

    assert recorder.calls == [("dose", 5), ("dose", 5)]


def test_a_repeat_count_and_a_condition_come_from_its_arguments(app, recorder):
    workflow = [
        step(1, "repeat", "repeat", {"statement": "#times"}, uuid="r"),
        step(2, "if", "if", {"statement": "#amount > 1"}, uuid="i"),
        step(3, "rec", "dose", {"amount": "#amount"}),
        step(4, "if", "else", uuid="i"),
        step(5, "rec", "dose", {"amount": 0}),
        step(6, "if", "endif", uuid="i"),
        step(7, "repeat", "endrepeat", uuid="r"),
    ]

    run(app, [reuse(1, "dose_some", {"times": 3, "amount": 2}, workflow)], [{}])

    assert recorder.calls == [("dose", 2)] * 3


def test_a_while_loop_counts_with_its_own_variable_and_hands_it_back(app, recorder):
    workflow = [
        step(1, "variable", "count", {"statement": 0}, arg_types={"statement": "int"}),
        step(2, "while", "while", {"statement": "#count < #limit"}, uuid="w"),
        step(3, "rec", "dose", {"amount": "#count"}),
        step(4, "math_variable", "count", {"statement": "#count + 1"}, arg_types={"statement": "int"}),
        step(5, "while", "endwhile", uuid="w"),
    ]

    [context] = run(app, [reuse(1, "count_up", {"limit": 2}, workflow)], [{"count": "outer"}])

    assert recorder.calls == [("dose", 0), ("dose", 1)]
    # its count replaces the calling workflow's, as it always has; its argument stays inside
    assert context == {"count": 2, "while_index": 1}


def test_what_it_saves_and_its_variables_come_out_and_its_arguments_do_not(app, recorder):
    workflow = [
        step(1, "variable", "doubled", {"statement": "#amount * 2"}, arg_types={"statement": "float"}),
        step(2, "rec", "dose", {"amount": "#doubled"}),
        step(3, "rec", "read", **{"return": "reading"}),
    ]

    [context] = run(app, [reuse(1, "dose_double", {"amount": 5}, workflow),
                          step(2, "rec", "dose", {"amount": "#reading"}),
                          step(3, "rec", "dose", {"amount": "#doubled"})], [{"doubled": "outer"}])

    assert recorder.calls == [("dose", 10.0), ("read",), ("dose", 7.0), ("dose", 10.0)]
    assert context == {"doubled": 10.0, "reading": 7.0}


def test_a_workflow_reused_inside_another_gets_its_arguments_and_hands_back_what_it_saves(app, recorder):
    inner = [
        step(1, "rec", "dose", {"amount": "#level"}),
        step(2, "rec", "read", **{"return": "reading"}),
    ]
    middle = [
        reuse(1, "inner", {"level": "#amount"}, inner),
        step(2, "rec", "dose", {"amount": "#reading"}),
    ]

    [context] = run(app, [reuse(1, "middle", {"amount": 4}, middle)], [{}])

    assert recorder.calls == [("dose", 4), ("read",), ("dose", 7.0)]
    assert context == {"reading": 7.0}


def test_each_sample_of_a_batch_calls_it_with_its_own_arguments(app, recorder):
    contexts = run(app, [reuse(1, "dose_twice", {"amount": "#amount"}, dose_amount_twice)],
                   [{"amount": 1}, {"amount": 2}])

    assert recorder.calls == [("dose", 1), ("dose", 1), ("dose", 2), ("dose", 2)]
    assert contexts == [{"amount": 1}, {"amount": 2}]


def test_the_designer_offers_what_a_reused_workflow_saves_and_its_variables():
    script = Script(name="outer", author="tester")
    script.script_dict["script"] = [
        step(1, "variable", "label", {"statement": '"A1"'}, arg_types={"statement": "str"}),
        reuse(2, "dose_double", {"amount": 5}, [
            step(1, "variable", "doubled", {"statement": "#amount * 2"}, arg_types={"statement": "float"}),
            step(2, "rec", "read", **{"return": "reading"}),
        ]),
    ]

    # so a step after it reading #doubled is not taken for an input of the run
    assert ScriptEditor(script).get_variables() == {"reading": "function_output", "label": "str", "doubled": "float"}
    assert ScriptEditor(script).config("script")[0] == []


# the case of a workflow that sets x = 5 and reuses one that saves its own x
saves_x = [step(1, "rec", "read", **{"return": "x"})]


def test_what_it_saves_replaces_a_value_of_the_same_name_as_a_call_would(app, recorder):
    [context] = run(app, [step(1, "variable", "x", {"statement": 5}, arg_types={"statement": "int"}),
                          reuse(2, "reads", {}, saves_x)], [{}])

    assert context == {"x": 7.0}


def test_a_value_it_saves_under_another_name_leaves_the_callers_value_alone(app, recorder):
    [context] = run(app, [step(1, "variable", "x", {"statement": 5}, arg_types={"statement": "int"}),
                          reuse(2, "reads", {}, saves_x, saved_as=["x_2"]),
                          step(3, "rec", "dose", {"amount": "#x"})], [{}])

    assert recorder.calls == [("read",), ("dose", 5)]
    assert context == {"x": 5, "x_2": 7.0}


def test_a_value_with_its_box_left_empty_comes_back_under_its_own_name(app, recorder):
    workflow = saves_x + [step(2, "rec", "read", **{"return": "y"})]

    [context] = run(app, [reuse(1, "reads", {}, workflow, saved_as=["", "y_2"])], [{"x": 5}])

    assert context == {"x": 7.0, "y_2": 7.0}


def test_its_steps_inside_still_use_the_names_they_save_as(app, recorder):
    workflow = saves_x + [step(2, "rec", "dose", {"amount": "#x"})]

    [context] = run(app, [reuse(1, "reads", {}, workflow, saved_as=["reading"])], [{}])

    assert recorder.calls == [("read",), ("dose", 7.0)]
    assert context == {"reading": 7.0}


def test_a_workflow_reused_inside_another_hands_back_under_the_names_it_is_given(app, recorder):
    middle = [
        reuse(1, "reads", {}, saves_x, saved_as=["inner_x"]),
        step(2, "rec", "dose", {"amount": "#inner_x"}),
    ]

    [context] = run(app, [reuse(1, "middle", {}, middle, saved_as=["outer_x"])], [{"x": 5}])

    assert recorder.calls == [("read",), ("dose", 7.0)]
    assert context == {"x": 5, "outer_x": 7.0}


def test_run_once_for_a_batch_every_sample_gets_what_it_hands_back(app, recorder):
    shared = reuse(1, "reads", {}, saves_x, saved_as=["reading"])
    shared["batch_action"] = True

    contexts = run(app, [shared], [{"x": 1}, {"x": 2}])

    assert recorder.calls == [("read",)]
    assert contexts == [{"x": 1, "reading": 7.0}, {"x": 2, "reading": 7.0}]


def test_the_designer_offers_a_value_under_the_name_its_step_gives_it():
    script = Script(name="outer", author="tester")
    script.script_dict["script"] = [reuse(1, "reads", {}, saves_x + [step(2, "rec", "read", **{"return": "y"})],
                                          saved_as=["x_2", ""])]

    assert ScriptEditor(script).get_variables() == {"x_2": "function_output", "y": "function_output"}


def test_a_step_saved_before_names_could_change_hands_back_every_value_as_it_is():
    from ivoryos.parsers.returns import workflow_outputs

    workflow = saves_x + [step(2, "rec", "read", **{"return": "y"}), step(3, "rec", "read", disabled=True,
                                                                         **{"return": "z"})]

    assert workflow_outputs({"workflow": workflow, "return": ""}) == [("x", "x"), ("y", "y")]
    # one name typed in the single box such a step had, for a workflow with one value
    assert workflow_outputs({"workflow": saves_x, "return": "reading"}) == [("x", "reading")]


def test_a_value_it_hands_back_reaches_the_sample_as_its_step_saves_it(app, recorder):
    """So the step's record has it, and a run stopped later in the workflow keeps it."""
    workflow = [
        step(1, "rec", "read", **{"return": "x"}),
        step(2, "rec", "read", **{"return": "y"}),
        step(3, "variable", "note", {"statement": '"inside"'}, arg_types={"statement": "str"}),
        step(4, "rec", "dose", {"amount": 1}),
    ]

    run(app, [reuse(1, "reads", {}, workflow, saved_as=["x_2", "y"])], [{"x": 5}])

    # each as soon as it is read, x under the step's name; the variable as soon as it is set
    assert run.records == [{"x": 5, "x_2": 7.0}, {"x": 5, "x_2": 7.0, "y": 7.0},
                           {"x": 5, "x_2": 7.0, "y": 7.0, "note": "inside"}]


def test_a_workflow_reused_inside_another_hands_on_a_value_as_it_is_saved(app, recorder):
    middle = [
        reuse(1, "reads", {}, saves_x, saved_as=["inner_x"]),
        step(2, "rec", "dose", {"amount": "#inner_x"}),
    ]

    run(app, [reuse(1, "middle", {}, middle, saved_as=["outer_x"])], [{}])

    assert run.records == [{"outer_x": 7.0}, {"outer_x": 7.0}]


def test_the_designer_counts_a_reused_workflows_variable_as_set_after_it():
    """So a value saved under its name further down is said to replace it."""
    from ivoryos.forms.dynamic_forms import names_before

    steps = [reuse(1, "dose_double", {"amount": 5}, [
                 step(1, "variable", "doubled", {"statement": "#amount * 2"}, arg_types={"statement": "float"})]),
             reuse(2, "reads", {}, saves_x, saved_as=["doubled"])]

    assert names_before(steps, 1) == {"doubled"}
