from ivoryos.parsers.serialize import safe_dump


def extract_return_variables(form_data, validate_function_name=None):
    """
    Pull scalar or tuple return save names out of submitted form data.

    Scalar/dict returns use "return"; tuple returns use "return_0", "return_1", ...
    Empty tuple slots are preserved so runtime indexing stays aligned with the annotation.
    """
    save_data = form_data.pop("return", "")
    tuple_returns = []

    for key in list(form_data.keys()):
        if key.startswith("return_") and key[7:].isdigit():
            tuple_returns.append((int(key[7:]), form_data.pop(key, "")))

    def clean(name):
        if isinstance(name, str):
            name = name.strip()
        if name and validate_function_name:
            return validate_function_name(name)
        return name or ""

    if tuple_returns:
        return [clean(value) for _, value in sorted(tuple_returns)]

    return clean(save_data)


def store_return_value(context, arg_contexts, return_var, result):
    """Store a function result in the script context, supporting tuple item saves.

    ``context`` is None inside a reused workflow: what its steps save goes to its scope, ``arg_contexts``,
    which hands on the values the workflow hands back.
    """
    if not return_var or result is None:
        return

    if isinstance(return_var, list):
        for index, name in enumerate(return_var):
            if not name:
                continue
            try:
                value = result[index]
            except (IndexError, TypeError, KeyError):
                raise ValueError(
                    f"Cannot save return value {index} as '{name}'; result is not indexable at that position."
                )
            value = safe_dump(value)
            if context is not None:
                context[name] = value
            if arg_contexts is not None:
                if isinstance(arg_contexts, list):
                    for arg_context in arg_contexts:
                        arg_context[name] = value
                else:
                    arg_contexts[name] = value
        return

    result = safe_dump(result)
    if context is not None:
        context[return_var] = result
    if arg_contexts is not None:
        if isinstance(arg_contexts, list):
            for arg_context in arg_contexts:
                arg_context[return_var] = result
        else:
            arg_contexts[return_var] = result


def saved_names(steps):
    """The names steps save their return values as, in order, those a workflow reused in them hands back included.

    These are what a reused workflow hands back to the workflow that calls it.
    """
    names = []
    for step in steps or []:
        # a disabled step does not run, so saves nothing
        if not isinstance(step, dict) or step.get("disabled", False):
            continue
        if isinstance(step.get("workflow"), list):
            names.extend(outside for _, outside in workflow_outputs(step))
            continue
        saved = step.get("return")
        names.extend(name for name in (saved if isinstance(saved, list) else [saved]) if name)
    return list(dict.fromkeys(names))


def workflow_outputs(step):
    """``(name inside, name outside)`` for each value a reused workflow's step hands back, in order.

    The workflow's own steps save the values, and its step names them for the workflow that calls it: the
    step's ``return`` holds one name per value, in the order ``saved_names`` gives them. An empty one keeps
    the value's own name, as does a step saved before steps named them, whose ``return`` is empty.
    """
    inside = saved_names(step.get("workflow"))
    saved = step.get("return")
    if isinstance(saved, list) and len(saved) == len(inside):
        return [(name, outside.strip() if isinstance(outside, str) and outside.strip() else name)
                for name, outside in zip(inside, saved)]
    if isinstance(saved, str) and saved.strip() and len(inside) == 1:
        # one name typed in the single box the step had before
        return [(inside[0], saved.strip())]
    return [(name, name) for name in inside]


def variable_names(steps):
    """The names steps set as variables, in order, those a workflow reused in them sets included.

    A reused workflow's variables reach the workflow that calls it under their own names, with what it saves.
    """
    names = []
    for step in steps or []:
        # a disabled step does not run, so sets nothing
        if not isinstance(step, dict) or step.get("disabled", False):
            continue
        if step.get("instrument") in ("variable", "math_variable") and step.get("action"):
            names.append(step["action"])
        if isinstance(step.get("workflow"), list):
            names.extend(variable_names(step["workflow"]))
    return list(dict.fromkeys(names))


def workflow_values(step):
    """``(name inside, name outside)`` for each value a reused workflow's step sends out, in order.

    These are the values its steps save, under the names its step gives them (see ``workflow_outputs``), then
    the variables it sets, under their own names.
    """
    outputs = workflow_outputs(step)
    inside = {name for name, _ in outputs}
    return outputs + [(name, name) for name in variable_names(step.get("workflow")) if name not in inside]
