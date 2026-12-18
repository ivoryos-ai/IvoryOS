import ast
import copy
import inspect
import re

try:
    from ast import unparse as ast_unparse
except ImportError:
    import astor
    ast_unparse = astor.to_source

from ivoryos.script.models import Script
from ivoryos.script.editor import ScriptEditor, statement_expression
from ivoryos.utils.enums import enum_class_from_type, find_member
from ivoryos.models.base import db
from ivoryos.parsers.returns import saved_names, variable_names, workflow_outputs, workflow_values
from ivoryos.parsers.structured_types import (
    find_structured_type, has_variables, is_dict_annotation, load_structured_type, render_python, to_dict,
)

class ScriptRenderer:
    def __init__(self, script: Script):
        self.script = script
        self.editor = ScriptEditor(script)
        self.needs_call_human = False
        self.blocks_included = False
        # each reused workflow written as a function, by the name it is called by, in the order they are defined
        self.workflow_functions = {}
        # names a reused workflow's function cannot take: the functions of the script being compiled
        self.reserved_names = set()
        # a reused workflow's function, which hands back the variables it sets with the values it saves
        self.hands_back_variables = False
        # the names, inside it, of the values a reused workflow's function returns, in order
        self.returned_names = []

    def _apply_type_cast(self, expr: str, action: dict, default_type: str = 'any') -> str:
        arg_types = action.get('arg_types', {})
        arg_type = arg_types.get('statement', default_type) if isinstance(arg_types, dict) else default_type
        
        if arg_type == 'float':
            return f"float({expr})"
        elif arg_type == 'int':
            return f"int({expr})"
        elif arg_type == 'bool':
            return f"bool({expr})"
        return expr

    def indent(self, unit=0):
        string = "\n"
        for _ in range(unit):
            string += "\t"
        return string

    def convert_to_lines(self, exec_str_collection: dict):
        line_collection = {}
        for stype, func_str in exec_str_collection.items():
            if func_str:
                module = ast.parse(func_str)
                func_def = next(
                    node for node in module.body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
                line_collection[stype] = [
                    ast_unparse(node) for node in func_def.body if not isinstance(node, ast.Return)
                ]
        return line_collection

    @staticmethod
    def _is_structured_value(value, arg_type):
        """A dict argument holding #variables (they become bare names)."""
        return isinstance(value, dict) and find_structured_type(arg_type) == "dict" and has_variables(value)

    @staticmethod
    def _display_value(value, arg_type):
        """A dict with #variables as a literal with bare names, anything else as it is."""
        if ScriptRenderer._is_structured_value(value, arg_type):
            return render_python(value, load_structured_type(arg_type))
        return value

    def render_script_lines(self, script_dict):
        def render_args(args, arg_types=None):
            if not args:
                return ""
            arg_types = arg_types if isinstance(arg_types, dict) else {}
            return ", ".join(f"{k}={self._display_value(v, arg_types.get(k))}" for k, v in args.items())

        def parse_block(block):
            lines = []
            indent = 0
            stack = []

            for action in block:
                act = action["action"]
                instrument = action["instrument"]

                if instrument == "if" and act == "if":
                    stmt = action["args"].get("statement", "")
                    lines.append("    " * indent + f"if {stmt}:")
                    indent += 1
                    stack.append("if")
                elif instrument == "if" and act == "else":
                    indent -= 1
                    lines.append("    " * indent + f"else:")
                    indent += 1
                elif instrument == "if" and act == "endif":
                    if stack:
                        stack.pop()
                    indent = max(indent - 1, 0)
                    lines.append("    " * indent + f"# {act}")
                elif instrument == "while" and act == "endwhile":
                    if stack:
                        stack.pop()
                    indent = max(indent - 1, 0)
                    lines.append("    " * indent + f"# {act}")
                elif instrument == "while" and act == "while":
                    stmt = action["args"].get("statement", "")
                    lines.append("    " * indent + f"while {stmt}:")
                    indent += 1
                    stack.append("while")
                elif instrument == "wait" and act == "wait":
                    stmt = action["args"].get("statement", "")
                    if isinstance(stmt, str) and stmt.startswith("#"):
                        stmt = stmt[1:]
                    lines.append("    " * indent + f"time.sleep({stmt})")
                elif instrument == "variable":
                    stmt = action["args"].get("statement", "")
                    expr = str(stmt)
                    if isinstance(stmt, str) and stmt.startswith("#"):
                        expr = stmt[1:]
                    expr = self._apply_type_cast(expr, action)
                    lines.append("    " * indent + f"{act} = {expr}")
                elif instrument == "input":
                    stmt = action["args"].get("statement", "")
                    input_call = f"input({repr(stmt)})"
                    expr = self._apply_type_cast(input_call, action, 'str')
                    lines.append("    " * indent + f"{act} = {expr}")
                elif instrument == "math_variable":
                    stmt = action["args"].get("statement", "")
                    expr = self._apply_type_cast(str(stmt), action)
                    lines.append("    " * indent + f"{act} = {expr}")
                else:
                    instr = action["instrument"]
                    args = render_args(action.get("args", {}), action.get("arg_types"))
                    ret = action.get("return")
                    line = "    " * indent
                    ret_target = self.editor._format_return_target(ret)
                    if ret_target:
                        line += f"{ret_target} = {instr}.{act}({args})"
                    else:
                        line += f"{instr}.{act}({args})"
                    lines.append(line)

            final_lines = []
            for i, line in enumerate(lines):
                final_lines.append(line)
            return final_lines

        return {
            "prep": parse_block(script_dict.get("prep", [])),
            "script": parse_block(script_dict.get("script", [])),
            "cleanup": parse_block(script_dict.get("cleanup", []))
        }

    def render_nested_script_lines(self, script_dict, interface_schema=None):
        def render_args(args, arg_types=None):
            if not args:
                return ""
            arg_types = arg_types if isinstance(arg_types, dict) else {}
            return ", ".join(f"{k}={self._display_value(v, arg_types.get(k))}" for k, v in args.items())

        def parse_block(block, parent_id_prefix, indent=0):
            nodes = []
            for i, action in enumerate(block):
                act = action["action"]
                instrument = action["instrument"]
                current_id = f"{parent_id_prefix}-{i}"

                if instrument == 'workflows':
                    args = render_args(action.get("args", {}))
                    line_code = "    " * indent
                    ret_target = (", ".join(outside for _, outside in workflow_outputs(action))
                                  if isinstance(action.get("workflow"), list)
                                  else self.editor._format_return_target(action.get("return")))
                    if ret_target:
                        line_code += f"{ret_target} = "
                    line_code += f"{act}({args})"
                    
                    children_steps = action.get("workflow", [])
                    if not children_steps:
                        wf_script = Script.query.filter_by(name=act).first()
                        if wf_script:
                            children_steps = wf_script.script_dict.get('script', [])

                    children_nodes = parse_block(children_steps, current_id, indent + 1)
                    if action.get("disabled", False):
                        line_code = "    " * indent + f"# {line_code.lstrip()}"
                    
                    nodes.append({
                        "type": "workflow",
                        "code": line_code,
                        "id": current_id,
                        "children": children_nodes
                    })
                else: 
                    line_code = ""
                    if instrument == "if" and act == "if":
                        stmt = action["args"].get("statement", "")
                        line_code = "    " * indent + f"if {stmt}:"
                    elif instrument == "if" and act == "else":
                         line_code = "    " * (indent -1) + f"else:" if indent > 0 else "else:"
                    elif instrument == "if" and act == "endif":
                         line_code = "    " * (indent -1) + f"# {act}" if indent > 0 else f"# {act}"
                    elif instrument == "while" and act == "endwhile":
                         line_code = "    " * (indent -1) + f"# {act}" if indent > 0 else f"# {act}"
                    elif instrument == "while" and act == "while":
                        stmt = action["args"].get("statement", "")
                        line_code = "    " * indent + f"while {stmt}:"
                    elif instrument == "wait" and act == "wait":
                        stmt = action["args"].get("statement", "")
                        if isinstance(stmt, str) and stmt.startswith("#"):
                            stmt = stmt[1:]
                        line_code = "    " * indent + f"time.sleep({stmt})"
                    elif instrument == "variable":
                        stmt = action["args"].get("statement", "")
                        expr = str(stmt)
                        if isinstance(stmt, str) and stmt.startswith("#"):
                             expr = stmt[1:]
                        expr = self._apply_type_cast(expr, action)
                        line_code = "    " * indent + f"{act} = {expr}"
                    elif instrument == "math_variable":
                        stmt = action["args"].get("statement", "")
                        expr = self._apply_type_cast(str(stmt), action)
                        line_code = "    " * indent + f"{act} = {expr}"
                    elif instrument == "comment":
                        stmt = action["args"].get("statement", "")
                        if isinstance(stmt, str) and stmt.startswith("#"):
                             stmt = stmt[1:]
                             line_code = "    " * indent + f"print({stmt})"
                        else:
                             line_code = "    " * indent + f"print({repr(stmt)})"
                    elif instrument == "input":
                        stmt = action["args"].get("statement", "")
                        input_call = f"input({repr(stmt)})"
                        expr = self._apply_type_cast(input_call, action, 'str')
                        line_code = "    " * indent + f"{act} = {expr}"
                    else:
                        args_dict = action.get("args", {})
                        args = render_args(args_dict, action.get("arg_types"))
                        ret = action.get("return")
                        line_code = "    " * indent
                        
                        is_property_setter = False
                        is_property_getter = False
                        property_name = None
                        
                        if interface_schema and instrument in interface_schema:
                            inst_data = interface_schema[instrument]
                            if act.endswith("_(setter)"):
                                prop_candidate = act[:-9]
                                if prop_candidate in inst_data and inst_data[prop_candidate].get('is_property'):
                                    is_property_setter = True
                                    property_name = prop_candidate
                            elif act in inst_data and inst_data[act].get('is_property'):
                                is_property_getter = True
                                property_name = act
                        
                        if is_property_setter:
                             arg_val = args_dict.get('value')
                             if isinstance(arg_val, str) and not arg_val.startswith("#"):
                                 arg_val = f"'{arg_val}'"
                             elif isinstance(arg_val, str) and arg_val.startswith("#"):
                                 arg_val = arg_val[1:]
                             line_code += f"{instrument}.{property_name} = {arg_val}"
                        elif is_property_getter:
                             ret_target = self.editor._format_return_target(ret)
                             if ret_target:
                                 line_code += f"{ret_target} = {instrument}.{property_name}"
                             else:
                                 line_code += f"{instrument}.{property_name}"
                        else:
                            ret_target = self.editor._format_return_target(ret)
                            if ret_target:
                                line_code += f"{ret_target} = {instrument}.{act}({args})"
                            else:
                                line_code += f"{instrument}.{act}({args})"
                    
                    if action.get("disabled", False):
                        line_code = "    " * indent + f"# {line_code.lstrip()}"
                        
                    nodes.append({
                        "type": "line",
                        "code": line_code,
                        "id": current_id
                    })
                    
            return nodes

        return {
            "prep": parse_block(script_dict.get("prep", []), "prep"),
            "script": parse_block(script_dict.get("script", []), "script"),
            "cleanup": parse_block(script_dict.get("cleanup", []), "cleanup")
        }

    def compile(self, script_path=None, batch=False, mode="sample", interface_schema=None):
        """Each section as a function, by section; with ``workflows`` first, the reused workflows' functions."""
        self.needs_call_human = False
        self.blocks_included = False
        self.workflow_functions = {}

        self.editor.sort_actions()
        run_name = self.script.name if self.script.name else "untitled"
        run_name = self.editor.validate_function_name(run_name)
        self.reserved_names = {run_name, f"{run_name}_prep", f"{run_name}_cleanup"}
        exec_str_collection = {}

        for i in self.script.stypes:
            if self.script.script_dict[i]:
                exec_str_collection[i] = self._function_source(run_name, i, batch, mode, interface_schema)
        if self.workflow_functions:
            # each reused workflow once, as a function of its own, ahead of the functions that call it
            exec_str_collection = {"workflows": "\n\n\n".join(self.workflow_functions.values()), **exec_str_collection}
        if script_path:
            self._write_to_file(script_path, run_name, exec_str_collection)

        return exec_str_collection

    def _function_source(self, run_name, stype, batch=False, mode="sample", interface_schema=None):
        """One section of the script as a function."""
        # a reused workflow with async steps is an async function, so the function calling it awaits it
        is_async = any(a.get("coroutine", False) for a in self._with_embedded_steps(self.script.script_dict[stype]))
        func_str = self._generate_function_header(run_name, stype, is_async, batch) + self._generate_function_body(stype, batch, mode, interface_schema)
        return self._fix_empty_blocks(func_str)

    @staticmethod
    def _literal_annotation(param_type):
        """``Literal:a,1`` as the annotation it was recorded from: ``Literal['a', 1]``."""
        _, literal_args_str = param_type.split(":", 1)
        return f"Literal[{', '.join(ScriptRenderer._literal_source(a) for a in literal_args_str.split(','))}]"

    @staticmethod
    def _literal_source(option):
        """One recorded Literal option, which is text, as Python source: ``1.0``, ``True``, ``'a'``."""
        if option in ("True", "False", "None") or option.lstrip("-").replace(".", "", 1).isdigit():
            return option
        return repr(option)

    def _generate_function_header(self, run_name, stype, is_async, batch=False):
        configure, config_type = self.editor.config(stype)
        new_configure = []
        for param, param_type in config_type.items():
            if isinstance(param_type, str) and param_type.startswith("Enum:"):
                 _, full_path = param_type.split(":", 1)
                 class_name = full_path.split(".")[-1]
                 new_configure.append(f"{param}: {class_name}")
            elif isinstance(param_type, str) and param_type.startswith("Literal:"):
                 new_configure.append(f"{param}: {self._literal_annotation(param_type)}")
            elif isinstance(param_type, list):
                 enum_item = next((item for item in param_type if isinstance(item, str) and item.startswith("Enum:")), None)
                 literal_item = next((item for item in param_type if isinstance(item, str) and item.startswith("Literal:")), None)
                 if enum_item:
                      _, full_path = enum_item.split(":", 1)
                      class_name = full_path.split(".")[-1]
                      if "NoneType" in param_type:
                          new_configure.append(f"{param}: Optional[{class_name}]")
                      else:
                          new_configure.append(f"{param}: {class_name}")
                 elif literal_item:
                      literal = self._literal_annotation(literal_item)
                      if "NoneType" in param_type:
                          new_configure.append(f"{param}: Optional[{literal}]")
                      else:
                          new_configure.append(f"{param}: {literal}")
                 else:
                      valid_types = [t for t in param_type if t != "NoneType"]
                      if len(valid_types) == 1:
                           if "NoneType" in param_type:
                               new_configure.append(f"{param}: Optional[{valid_types[0]}]")
                           else:
                               new_configure.append(f"{param}: {valid_types[0]}")
                      else:
                           new_configure.append(f"{param}: {param_type}")
            elif not param_type == "any":
                 new_configure.append(f"{param}: {param_type}")
            else:
                 new_configure.append(param)
        configure = new_configure

        script_type = f"_{stype}" if stype != "script" else ""
        async_str = "async " if is_async else ""
        function_header = f"{async_str}def {run_name}{script_type}("

        if stype == "script":
            if batch:
                function_header += "param_list" if configure else "n: int"
            else:
                function_header += ", ".join(configure)
        function_header += "):"

        if stype == "script" and batch:
            function_header += self.indent(1) + f'"""Batch mode is experimental and may have bugs."""'
        return function_header

    def _fix_empty_blocks(self, code_str: str) -> str:
        lines = code_str.split('\n')
        fixed_lines = []
        needs_pass = False
        pass_indent = ""
        
        for line in lines:
            stripped = line.strip()
            
            if needs_pass:
                if stripped and not stripped.startswith('#'):
                    current_indent = len(line) - len(line.lstrip())
                    if current_indent <= len(pass_indent):
                        fixed_lines.append(pass_indent + "    pass")
                    needs_pass = False
            
            fixed_lines.append(line)
            
            if stripped and not stripped.startswith('#'):
                if stripped.endswith(':'):
                    needs_pass = True
                    pass_indent = line[:len(line) - len(line.lstrip())]
                else:
                    needs_pass = False
                    
        if needs_pass:
            fixed_lines.append(pass_indent + "    pass")
            
        return "\n".join(fixed_lines)

    def _generate_function_body(self, stype, batch=False, mode="sample", interface_schema=None):
        body = ''
        indent_unit = 1
        if batch and stype == "script":
            return_str, return_list = self.editor.config_return()
            configure, config_type = self.editor.config(stype)
            if not configure:
                body += self.indent(indent_unit) + "param_list = [{} for _ in range(n)]"
            for index, action in enumerate(self.script.script_dict[stype]):
                text, indent_unit = self._process_action(indent_unit, action, index, stype, batch, interface_schema=interface_schema)
                body += text
            if return_list:
                body += self.indent(indent_unit) + "return param_list"

        else:
            for index, action in enumerate(self.script.script_dict[stype]):
                text, indent_unit = self._process_action(indent_unit, action, index, stype, interface_schema=interface_schema)
                body += text
            return_str, return_list = self.editor.config_return()
            if self.hands_back_variables and stype == "script":
                # the run sends out the variables a reused workflow sets with what it saves; the function
                # returns them as plain values, as written by hand, and its call unpacks them in this order
                steps = self.script.script_dict[stype]
                return_list = list(dict.fromkeys([*saved_names(steps), *variable_names(steps)]))
                return_str = ", ".join(return_list)
                self.returned_names = return_list
            if return_list and stype == "script":
                body += self.indent(indent_unit) + f"return {return_str}"
        return body

    def _process_action(self, indent_unit, action, index, stype, batch=False, mode="sample", interface_schema=None, action_list=None):
        output_code, next_indent = self._do_process_action(indent_unit, action, index, stype, batch, mode, interface_schema, action_list)
        if action.get('disabled', False):
            disabled_code = ""
            for line in output_code.split("\n"):
                if line.strip():
                    stripped_len = len(line) - len(line.lstrip())
                    indent_str = line[:stripped_len]
                    disabled_code += f"\n{indent_str}# {line.lstrip()}"
                else:
                    disabled_code += "\n"
            output_code = disabled_code.lstrip("\n")
            if not output_code.startswith("\n"):
                output_code = "\n" + output_code
        return output_code, next_indent

    def _do_process_action(self, indent_unit, action, index, stype, batch=False, mode="sample", interface_schema=None, action_list=None):
        configure, config_type = self.editor.config(stype)

        instrument = action['instrument']
        statement = action['args'].get('statement')
        args = self._process_args(action['args'])

        save_data = action['return']
        action_name = action['action']
        batch_action = action.get("batch_action", False)

        next_action = self._get_next_action(stype, index, action_list)
        if instrument == 'if':
            return self._process_if(indent_unit, action_name, statement, next_action)
        elif instrument == 'while':
            return self._process_while(indent_unit, action_name, statement, next_action)
        elif instrument == 'variable':
            expr = self._apply_type_cast(self._statement_expression(statement), action)

            if batch:
                # a lone #name is skipped; an expression such as `#x * 2` is computed per sample, as math's is
                if isinstance(statement, str) and re.fullmatch(r"#[A-Za-z_]\w*", statement.strip()):
                    return '', indent_unit
                return self.indent(indent_unit) + "for param in param_list:" + self.indent(
                    indent_unit + 1) + f"param['{action_name}'] = {expr}", indent_unit
            else:
                return self.indent(indent_unit) + f"{action_name} = {expr}", indent_unit
        elif instrument == 'input':
            var_name = action_name
            prompt = statement
            
            if isinstance(prompt, str) and prompt.startswith("#"):
                prompt_expr = prompt[1:]
            else:
                prompt_expr = repr(prompt) if prompt else "''"
                
            input_call = f"input({prompt_expr})"
            expr = self._apply_type_cast(input_call, action, 'str')
                
            if batch:
                return self.indent(indent_unit) + "for param in param_list:" + \
                       self.indent(indent_unit + 1) + f"param['{var_name}'] = {expr}", indent_unit
            else:
                return self.indent(indent_unit) + f"{var_name} = {expr}", indent_unit

        elif instrument == 'wait':
            if isinstance(statement, str) and statement.startswith("#"):
                statement = statement[1:]
            if batch and not batch_action:
                return f"{self.indent(indent_unit)}for param in param_list:" + f"{self.indent(indent_unit+1)}time.sleep({statement})", indent_unit
            return f"{self.indent(indent_unit)}time.sleep({statement})", indent_unit
        elif instrument == 'repeat':
            return self._process_repeat(indent_unit, action_name, statement, next_action)
        elif instrument == 'comment':
            if isinstance(statement, str) and statement.startswith("#"):
                statement = statement[1:]
                out_stmt = f"print({statement})"
            else:
                out_stmt = f"print({repr(statement)})"

            if batch:
                return f"{self.indent(indent_unit)}for param in param_list:" + f"{self.indent(indent_unit + 1)}{out_stmt}", indent_unit
            return f"{self.indent(indent_unit)}{out_stmt}", indent_unit
        elif instrument == 'pause':
            self.needs_call_human = True
            if isinstance(statement, str) and statement.startswith("#"):
                statement = f"str({statement[1:]})"
            else:
                # older drafts saved a blank pause message as the number 1
                statement = str(statement if statement is not None else '').encode('unicode_escape').decode()
            if batch:
                return f"{self.indent(indent_unit)}for param in param_list:" + f"{self.indent(indent_unit+1)}pause('''{statement}''')", indent_unit
            return f"{self.indent(indent_unit)}pause('''{statement}''')", indent_unit
        elif instrument == "math_variable":
            math_expression = self._process_math(statement)
            expr = self._apply_type_cast(str(math_expression), action)
            if batch:
                return f"{self.indent(indent_unit)}for param in param_list:" + f"{self.indent(indent_unit + 1)}param['{action_name}'] = {expr}", indent_unit
            else:
                return f"{self.indent(indent_unit)}{action_name} = {expr}", indent_unit
        else:
            is_async = action.get("coroutine", False)
            workflow_steps = action.get("workflow", None)
        arg_types = action.get('arg_types', {})
        return self._process_instrument_action(indent_unit, instrument, action_name, args, save_data, is_async, batch, batch_action, workflow_steps, interface_schema=interface_schema, arg_types=arg_types)

    def _process_args(self, args):
        if isinstance(args, str) and args.startswith("#"):
            return args[1:]
        return args

    def _process_if(self, indent_unit, action, args, next_action):
        exec_string = ""
        if action == 'if':
            args = self._statement_expression(args)
            exec_string += self.indent(indent_unit) + f"if {args}:"
            indent_unit += 1
            if next_action and next_action['instrument'] == 'if' and next_action['action'] == 'else':
                exec_string += self.indent(indent_unit) + "pass"
        elif action == 'else':
            indent_unit -= 1
            exec_string += self.indent(indent_unit) + "else:"
            indent_unit += 1
            if next_action and next_action['instrument'] == 'if' and next_action['action'] == 'endif':
                exec_string += self.indent(indent_unit) + "pass"
        else:
            indent_unit -= 1
        return exec_string, indent_unit

    def _process_while(self, indent_unit, action, args, next_action):
        exec_string = ""
        if action == 'while':
            args = self._statement_expression(args)
            exec_string += self.indent(indent_unit) + f"while {args}:"
            indent_unit += 1
            if next_action and next_action['instrument'] == 'while':
                exec_string += self.indent(indent_unit) + "pass"
        elif action == 'endwhile':
            indent_unit -= 1
        return exec_string, indent_unit

    def _process_repeat(self, indent_unit, action, args, next_action):
        exec_string = ""
        if isinstance(args, str) and args.startswith("#"):
            args = args[1:]
        if args in (None, ''):
            # older drafts saved a blank repeat count as None
            args = 1
        if action == 'repeat':
            exec_string += self.indent(indent_unit) + f"for _ in range({args}):"
            indent_unit += 1
            if next_action and next_action['instrument'] == 'repeat':
                exec_string += self.indent(indent_unit) + "pass"
        elif action == 'endrepeat':
            indent_unit -= 1
        return exec_string, indent_unit

    def _process_math(self, expr: str) -> str:
        cleaned = re.sub(r"#([A-Za-z_]\w*)", r"\1", expr)
        return cleaned

    def _statement_expression(self, statement) -> str:
        """A variable step's statement or a condition as Python, with its #name references as names, as in
        f"{#name}_A" or `#x > 5 and #y < 3`. Text that only parses with its # left in, such as `vial #A1` (a
        name, then a comment), compiles as before."""
        expression = statement_expression(statement)
        if expression is not None:
            return expression
        if isinstance(statement, str) and statement.startswith("#"):
            return statement[1:]
        return str(statement)

    def _process_instrument_action(self, indent_unit, instrument, action, args, save_data, is_async=False,
                                   batch=False, batch_action=False, workflow_steps=None, interface_schema=None, arg_types=None):
        async_str = "await " if is_async else ""

        if instrument == 'workflows':
            if workflow_steps is None:
                workflow_script = db.session.get(Script, action)
                workflow_steps = workflow_script.script_dict.get('script', []) if workflow_script else []
            return self._process_workflow_call(indent_unit, action, args, arg_types, workflow_steps, save_data,
                                               batch, batch_action, interface_schema), indent_unit

        function_call = f"{instrument}.{action}"
        if instrument.startswith("blocks"):
            self.blocks_included = True
            function_call = action

        is_property_setter = False
        is_property_getter = False
        property_name = None
        # the method's annotations, for what a saved step cannot hold as the driver gets it: a dict's int keys
        annotations = {}

        if interface_schema and instrument in interface_schema:
            inst_data = interface_schema[instrument]
            signature = (inst_data.get(action) or {}).get("signature")
            if isinstance(signature, inspect.Signature):
                annotations = {name: param.annotation for name, param in signature.parameters.items()}
            if action.endswith("_(setter)"):
                prop_candidate = action[:-9]
                if prop_candidate in inst_data and inst_data[prop_candidate].get('is_property'):
                     is_property_setter = True
                     property_name = prop_candidate
            elif action in inst_data and inst_data[action].get('is_property'):
                is_property_getter = True
                property_name = action

        if is_property_setter:
            arg_str = "None"
            if isinstance(args, dict):
                 val = args.get('value')
                 if val is not None:
                      arg_str = self._arg_source("value", val, arg_types)
            single_line = f"{async_str}{instrument}.{property_name} = {arg_str}"
        elif is_property_getter:
            single_line = f"{async_str}{instrument}.{property_name}"
        elif isinstance(args, dict) and args != {}:
            args_str = self._process_dict_args(args, arg_types, annotations)
            single_line = f"{async_str}{function_call}(**{args_str})"
        elif isinstance(args, str):
            single_line = f"{function_call} = {args}"
        else:
            single_line = f"{async_str}{function_call}()"

        if batch and not batch_action:
            arg_list = [args[arg][1:] for arg in args if isinstance(args[arg], str) and args[arg].startswith("#")]
            param_str = [f"param['{arg_list}']" for arg_list in arg_list if arg_list]
            args_str = self.indent(indent_unit + 1) +  ", ".join(arg_list) + " = " + ", ".join(param_str) if arg_list else ""
            # param_list always exists in batch mode: it is the argument, or built from n when there are no parameters
            for_string = self.indent(indent_unit) + "for param in param_list:" + args_str
            if isinstance(save_data, list):
                output_code = for_string + self.indent(indent_unit + 1) + f"__ivoryos_result = {single_line}"
                for index, name in enumerate(save_data):
                    if name:
                        output_code += self.indent(indent_unit + 1) + f"{name} = __ivoryos_result[{index}]"
                        output_code += self.indent(indent_unit + 1) + f"param['{name}'] = {name}"
            else:
                save_data_str = save_data + " = " if save_data else ''
                output_code = for_string + self.indent(indent_unit + 1) + save_data_str + single_line
                if save_data:
                    output_code = output_code + self.indent(indent_unit + 1) + f"param['{save_data}'] = {save_data}"
        else:
            if isinstance(save_data, list):
                if any(save_data):
                    output_code = self.indent(indent_unit) + f"__ivoryos_result = {single_line}"
                    for index, name in enumerate(save_data):
                        if name:
                            output_code += self.indent(indent_unit) + f"{name} = __ivoryos_result[{index}]"
                else:
                    output_code = self.indent(indent_unit) + single_line
            else:
                save_data_str = save_data + " = " if save_data else ''
                output_code = self.indent(indent_unit) + save_data_str + single_line

        return output_code, indent_unit

    def _process_workflow_call(self, indent_unit, name, args, arg_types, steps, save_data=None, batch=False,
                               batch_action=False, interface_schema=None):
        """A reused workflow's step: a call to the function the workflow is written as.

        The function reads what the run lets the workflow read: its arguments are parameters, and the rest are
        its own values. What its steps save and the variables it sets come back as plain values, ``a, b =
        f()``, as the run sends them out: a saved value under the name the step gives it, a variable under its
        own name.
        """
        function_name, parameters, is_async, returned = self._define_workflow_function(name, steps, interface_schema)
        args = args if isinstance(args, dict) else {}
        # an argument the step has no value for is None, as the run reads it; one the workflow does not use
        # is left out
        call = f"{'await ' if is_async else ''}{function_name}(" + ", ".join(
            f"{key}={self._arg_source(key, args[key], arg_types) if key in args else 'None'}" for key in parameters
        ) + ")"
        # unpacked in the order the function returns them, each under the name its step gives it
        outside = dict(workflow_values({"workflow": steps, "return": save_data}))
        targets = [outside.get(inside, inside) for inside in returned]

        indent = indent_unit
        code = ""
        if batch and not batch_action:
            names = [args[key][1:] for key in parameters
                     if key in args and isinstance(args[key], str) and args[key].startswith("#")]
            code = self.indent(indent_unit) + "for param in param_list:"
            indent = indent_unit + 1
            if names:
                code += self.indent(indent) + ", ".join(names) + " = " + ", ".join(f"param['{n}']" for n in names)
        if targets:
            code += self.indent(indent) + f"{', '.join(targets)} = {call}"
        else:
            code += self.indent(indent) + call
        if batch and not batch_action:
            # what it hands back goes to the sample, as a step's value does
            for target in targets:
                code += self.indent(indent) + f"param['{target}'] = {target}"
        return code

    def _define_workflow_function(self, name, steps, interface_schema=None):
        """Write the reused workflow ``name``, as its step embeds it, as a function in ``workflow_functions``.

        :return: the function's name, its parameters, whether it is async and the names inside it of the values
            it returns, in order. A workflow is written once however often it is reused; one embedded from a
            different save of it gets a function of its own, ``name_2``.
        """
        workflow = Script(name=name, deck=self.script.deck, author=self.script.author,
                          script_dict={"prep": [], "script": copy.deepcopy(steps), "cleanup": []})
        renderer = ScriptRenderer(workflow)
        renderer.hands_back_variables = True
        renderer.editor.sort_actions()
        # the workflows it reuses are defined once with the rest, ahead of it
        renderer.workflow_functions = self.workflow_functions
        renderer.reserved_names = self.reserved_names
        parameters, _ = renderer.editor.config("script")
        is_async = any(a.get("coroutine", False) for a in self._with_embedded_steps(steps))

        base = self.editor.validate_function_name(name)
        number = 1
        while True:
            function_name = base if number == 1 else f"{base}_{number}"
            if function_name not in self.reserved_names:
                source = renderer._function_source(function_name, "script", interface_schema=interface_schema)
                known = self.workflow_functions.setdefault(function_name, source)
                if known == source:
                    break
            number += 1
        self.needs_call_human = self.needs_call_human or renderer.needs_call_human
        self.blocks_included = self.blocks_included or renderer.blocks_included
        return function_name, parameters, is_async, renderer.returned_names

    def _process_dict_args(self, args, arg_types=None, annotations=None):
        items = [f"'{k}': {self._arg_source(k, v, arg_types, (annotations or {}).get(k))}" for k, v in args.items()]
        return "{" + ", ".join(items) + "}"

    def _arg_source(self, k, v, arg_types=None, annotation=None):
        """One saved argument as Python source; ``annotation`` is the method's, when the deck is there to ask."""
        is_output = isinstance(v, dict) and len(v) == 1 and next(iter(v.values())) == "function_output"
        if isinstance(v, dict) and not is_output and is_dict_annotation(annotation):
            try:
                # keys and values as the driver gets them: a saved step's {"1": 2} is {1: 2.0}
                v = to_dict(v, annotation)
            except ValueError:
                pass  # written as saved; the run reports it
        val_str = repr(v)
        if isinstance(v, str) and v.startswith("#"):
            val_str = v[1:]
        elif arg_types and self._is_structured_value(v, arg_types.get(k)):
            val_str = render_python(v, load_structured_type(arg_types[k]))
        elif isinstance(v, dict):
            if v and isinstance(next(iter(v)), str):
                key = next(iter(v))
                if v[key] == "function_output":
                    val_str = key
        elif arg_types and k in arg_types and v is not None:
            type_str = arg_types[k]
            # an Optional[Enum] is recorded as a list, e.g. ["Enum:deck.Solvent", "NoneType"]
            types = type_str if isinstance(type_str, list) else [type_str]
            enum_type = next((t for t in types if isinstance(t, str) and t.startswith("Enum:")), None)
            literal_type = next((t for t in types if isinstance(t, str) and t.startswith("Literal:")), None)
            if isinstance(v, list) and ("tuple" in types or "Tuple" in types):
                # a saved step holds a tuple as a list, since JSON has no tuples
                val_str = repr(tuple(v))
            elif isinstance(v, list) and ("set" in types or "Set" in types):
                # likewise a set, in the order it was typed
                val_str = "{" + ", ".join(repr(item) for item in v) + "}" if v else "set()"
            elif enum_type:
                # the member by its key; a step saved before keys holds the value
                class_name = enum_type.split(":", 1)[1].split(".")[-1]
                enum_class = enum_class_from_type(enum_type)
                member = find_member(enum_class, v) if enum_class else None
                val_str = f"{class_name}.{member.name}" if member else f"{class_name}[{repr(v)}]"
            elif literal_type and isinstance(v, str):
                # a saved step holds the option as text
                val_str = self._literal_source(v)
        return val_str

    def _get_next_action(self, stype, index, action_list=None):
        lst = action_list if action_list is not None else self.script.script_dict[stype]
        if index < (len(lst) - 1):
            return lst[index + 1]
        return None

    def _is_variable(self, arg):
        return arg in self.script.script_dict and self.script.script_dict[arg].get("arg_types") in ("variable", 'math_variable')

    @classmethod
    def _with_embedded_steps(cls, actions):
        """The steps given and, after a reused workflow's step, the steps it embeds, at any depth."""
        for action in actions:
            yield action
            if isinstance(action.get("workflow"), list):
                yield from cls._with_embedded_steps(action["workflow"])

    def get_required_imports(self):
        imports = set()
        if self.script.deck:
             imports.add(f"import {self.script.deck} as deck")
        for stype in self.script.stypes:
            for action in self._with_embedded_steps(self.script.script_dict[stype]):
                arg_types = action.get('arg_types', {})
                if not arg_types: 
                    continue
                if isinstance(arg_types, dict):
                    for key, type_str in arg_types.items():
                        enum_strs = []
                        if isinstance(type_str, str):
                            enum_strs.append(type_str)
                        elif isinstance(type_str, list):
                            enum_strs.extend([t for t in type_str if isinstance(t, str)])
                        
                        for t in enum_strs:
                            if t.startswith("Enum:"):
                                try:
                                    _, full_path = t.split(":", 1)
                                    module_name, class_name = full_path.rsplit(".", 1)
                                    imports.add(f"from {module_name} import {class_name}")
                                except Exception:
                                    pass
                            elif t.startswith("Literal:"):
                                imports.add("from typing import Literal")
                        if isinstance(type_str, list) and "NoneType" in type_str:
                             imports.add("from typing import Optional")
        return "\n".join(sorted(list(imports)))

    def _write_to_file(self, script_path, run_name, exec_string, call_human=False):
        with open(script_path + run_name + ".py", "w") as s:
            if not self.script.deck:
                 s.write("deck = None\n")
            
            s.write("import time")
            s.write("\nfrom typing import Optional")
            if self.blocks_included:
                s.write(f"\n{self._create_block_import()}")
            
            s.write(f"\n{self.get_required_imports()}")

            if self.needs_call_human:
                s.write("""\n\ndef pause(reason="Manual intervention required"):\n\tprint(f"\\nHUMAN INTERVENTION REQUIRED: {reason}")\n\tinput("Press Enter to continue...\\n")""")

            for i in exec_string.values():
                s.write(f"\n\n\n{i}")

    def _create_block_import(self):
        imports = {}
        from ivoryos.utils.decorators import BUILDING_BLOCKS
        for category, methods in BUILDING_BLOCKS.items():
            for method_name, meta in methods.items():
                func = meta["func"]
                module = meta["path"]
                name = func.__name__
                imports.setdefault(module, set()).add(name)
        lines = []
        for module, funcs in imports.items():
            lines.append(f"from {module} import {', '.join(sorted(funcs))}")
        return "\n".join(lines)
