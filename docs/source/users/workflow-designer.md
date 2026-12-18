# Workflow designer

The **Workflow** page is where you put instrument actions in order and save them as a
reusable workflow. Nothing moves while you design: the designer only edits the workflow, and
a run starts from the **Execution** page.

The examples on this page build `solubility_screen` from the abstract SDL example: dose a
solid and a solvent, let the sample equilibrate, then measure its purity.

## Adding actions

Open an action in the toolbox on the left, fill in its fields, and click **Add**, or drag the
action by its handle onto the canvas.

```{image} ../_static/screenshots/design-add-action.png
:alt: The equilibrate action open in the toolbox, its temp field set to the run input temp_c
:width: 1440px
```

1. **A value for each argument.** Type a fixed value, or `#name` to make it an input you fill
   in when the workflow runs. Here `#temp_c` makes the temperature a run input. A
   [safety limit](instruments.md#safety-limits) on the field is shown under it.
2. **Save value as** names what the action returns, so later steps can use it as `#name` and
   the run records it.
3. **The steps** of the phase you are editing, in the order they run.

Above the toolbox, **Search** finds an action in any group, **Auto #** fills every field of
a newly opened action with a `#name` input, and **Fold** closes every group. **Run once per
batch** is for runs with a batch size above 1: tick it for a step that should run once for the
whole batch rather than once per sample, such as homing a robot.

### Flow control

```{image} ../_static/screenshots/design-flow-control.png
:alt: The flow control group of the toolbox, unfolded
:width: 322px
```

| Action | What it does |
| --- | --- |
| `if`, `while` | Run the steps inside only if, or as long as, a condition holds, such as `x > 5`. |
| `repeat` | Run the steps inside a fixed number of times. |
| `wait` | Pause the workflow for a number of seconds. |
| `pause` | Stop and show a message until someone resumes the run, for a manual step. |
| `input` | Ask the person at the bench for a value and save the answer. |
| `variable` | Set a named value: a number, `True`/`False`, `"text"`, or one built from other values. |
| `math` | Compute a number from other values, such as `x + 5 * (y - 2)`. |
| `comment` | Write a line to the run log. |

### Values and expressions

Conditions and the statements of `variable` and `math` steps are written as in Python. A name such
as `x` is a value set by an earlier step: a `variable`, `math` or `input` step, or a **Save value
as** name. `#x` reads the same value, and when no earlier step sets `x`, it also makes `x` a run
input. A step further down doesn't count, even inside a `repeat` or `while` loop, where the first
pass reaches `#x` before the step that sets it, and neither does a step in the other branch of
an `if`.

A `variable` step's **Type** decides what its statement gives. With `name` set to `qwe`, `x` to 3
and `y` to 2.5:

| Type | Statement | Value |
| --- | --- | --- |
| String | `hello`, `sample-1` | The text as typed. |
| String | `"two words"` | `two words`. Text with spaces needs quotes. |
| String | `sample_#x` | `sample_3`. Each `#name` in the text is filled in. |
| String | `name + "_A"`, `f"{name}_A"` | `qwe_A` |
| String | `name.upper()` | `QWE` |
| Integer, Float | `x * 2`, `x + 5 * (y - 2)` | `6`, `5.5` |
| Integer, Float | `values[-1]`, `result['yield']` | An item of a list or a dict. |
| Boolean | `True`, `x > 2 and y < 3`, `status == "done"` | `True` or `False` |

An Integer drops the decimal part, so `x / 2` gives 1. Functions such as `len(x)` or `round(x)`
are not available, and a String step keeps such a statement as text. A misspelt name in an
f-string stops the run with an error.

## The designer at a glance

```{image} ../_static/screenshots/design-overview.png
:alt: The finished solubility_screen workflow in the designer
:width: 1440px
```

1. **Toolbox**: instruments, flow control and registered workflows.
2. **Phases.** **Prep** runs once before the experiment, **Experiment** is the part that
   repeats, and **Clean up** runs once at the end. See [Run behavior](run-behavior.md).
3. **A step.** Click it to change its values; drag it to reorder.
4. **Switch off** (the eye), **Duplicate** and **Delete** the step. A switched-off step is
   struck through and skipped.
5. **Toolbar**: **New**, **Save As**, [undo and history](#undo-and-history), and **More**
   (import and export, rename, lock).
6. **Quick Save**, and **Prepare Run** to open the **Execution** page. Neither starts the
   workflow.

Ticking **Register this workflow** in **Save As** adds it to the toolbox's **Workflows** group,
so other workflows can use it as a single step. Inside, it reads only the values entered in the
step and the ones it sets itself. The variables it sets and the values its steps save come back for
the steps after it, each as soon as it is set. One that comes back under a name that already has a
value replaces that value, as `x = f()` does in Python. The step has a **Save … as** box for each
saved value, filled with the name the workflow saves it under: when that name already has a value,
the step's `→` name turns amber and its box says so. Rename it to keep both, such as `mass_1` and
`mass_2` when the same workflow adds two solids. An empty box saves the value under its own name.
Variables keep their own names. The step keeps a copy of that workflow as it was when you added it,
so later changes to it are not picked up until you add it again. Two workflows can use each other:
each then holds an earlier copy of the other, and an information icon beside the step says that
those earlier steps run again inside it. **More** also has **Import Python**, to turn a
Python function into a workflow, and **Disable editing**, after which the workflow can only be
saved under a new name.

## Undo and history

Every change to the workflow you are editing can be undone: adding, editing, moving,
disabling, duplicating or deleting a step, and renaming it. Undo goes back to when that
workflow was opened from the library, imported, or started with **New**, and no further, so
it never brings back a different workflow.

```{image} ../_static/screenshots/design-history.png
:alt: The history menu open, listing each change to the workflow
:width: 720px
```

1. **Undo** and **Redo**.
2. **History** lists every change with its time.
3. Pick one to go straight back, or forward, to it. The tick marks where you are now.

| Action | Windows and Linux | macOS |
|---|---|---|
| Undo | Ctrl+Z | ⌘Z |
| Redo | Ctrl+Y or Ctrl+Shift+Z | ⇧⌘Z |

The shortcuts leave text fields alone, so Ctrl+Z while typing undoes the typing. The history
is kept per browser session and survives a server restart.

## Previewing the code

Each workflow compiles to plain Python, which is what actually runs. **Preview code** shows it
beside the canvas.

```{image} ../_static/screenshots/design-code-preview.png
:alt: The Python code panel beside the canvas
:width: 1440px
```

1. **Preview code** opens and closes the panel.
2. **Single** or **Batch**: the code for one sample at a time, or for a batch.
3. **Copy** or **Download** the code to run or share outside IvoryOS.
4. **Fill the canvas** widens the panel over the whole canvas, and the same button narrows it
   again. To pick a width, drag the panel's left edge. The toolbox stays in sight, and the width is
   kept for your next visit in the same browser.

Each phase is a function: the `#name` inputs are its arguments, and the **Save value as** names
are what it returns.

If a step is marked with a red or yellow icon, the platform has changed since the step was
added. See [Workflow step warnings](deck-compatibility.md).
