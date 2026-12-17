"""A reused workflow runs in a scope of its own, as the function it is exported as does.

Inside it, its blocks (if, repeat, while), its variables and its steps read its arguments and its own values,
never the calling workflow's. Only what its steps save comes back out.
"""
import asyncio
from unittest.mock import MagicMock

import pytest

from ivoryos.models import WorkflowPhase, WorkflowRun, db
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


def reuse(id, name, args, workflow):
    return step(id, "workflows", name, args, workflow=workflow)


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


def test_a_while_loop_counts_with_a_variable_that_stays_inside(app, recorder):
    workflow = [
        step(1, "variable", "count", {"statement": 0}, arg_types={"statement": "int"}),
        step(2, "while", "while", {"statement": "#count < #limit"}, uuid="w"),
        step(3, "rec", "dose", {"amount": "#count"}),
        step(4, "math_variable", "count", {"statement": "#count + 1"}, arg_types={"statement": "int"}),
        step(5, "while", "endwhile", uuid="w"),
    ]

    [context] = run(app, [reuse(1, "count_up", {"limit": 2}, workflow)], [{"count": "outer"}])

    assert recorder.calls == [("dose", 0), ("dose", 1)]
    assert context == {"count": "outer"}


def test_what_it_saves_comes_out_and_its_variables_do_not(app, recorder):
    workflow = [
        step(1, "variable", "doubled", {"statement": "#amount * 2"}, arg_types={"statement": "float"}),
        step(2, "rec", "dose", {"amount": "#doubled"}),
        step(3, "rec", "read", **{"return": "reading"}),
    ]

    [context] = run(app, [reuse(1, "dose_double", {"amount": 5}, workflow),
                          step(2, "rec", "dose", {"amount": "#reading"})], [{"doubled": "outer"}])

    assert recorder.calls == [("dose", 10.0), ("read",), ("dose", 7.0)]
    assert context == {"doubled": "outer", "reading": 7.0}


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


def test_the_designer_offers_what_a_reused_workflow_saves_but_not_its_variables():
    script = Script(name="outer", author="tester")
    script.script_dict["script"] = [
        step(1, "variable", "label", {"statement": '"A1"'}, arg_types={"statement": "str"}),
        reuse(2, "dose_double", {"amount": 5}, [
            step(1, "variable", "doubled", {"statement": "#amount * 2"}, arg_types={"statement": "float"}),
            step(2, "rec", "read", **{"return": "reading"}),
        ]),
    ]

    assert ScriptEditor(script).get_variables() == {"reading": "function_output", "label": "str"}
