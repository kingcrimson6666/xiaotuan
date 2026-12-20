"""Data scripts for the one-shot Linux worker. The OS filter is mandatory.

The AST check limits the programming interface, it is never an isolation boundary.
All modules must be preloaded before installing the filter. No interpreter in the
authority, gateway, MCP client or long-lived worker supervisor executes scripts.
"""
import ast
import json
import math
import statistics
import types


def _exports(module, names):
    return types.SimpleNamespace(**{k: getattr(module, k) for k in names.split()})


MODULES = {
    "math": _exports(math, "ceil floor fabs sqrt exp log log10 log2 sin cos atan2 degrees radians "
                           "isfinite isclose fsum prod hypot gcd trunc pi e"),
    "statistics": _exports(statistics, "mean fmean median median_low median_high mode multimode "
                                     "stdev pstdev variance pvariance quantiles"),
    "json": _exports(json, "loads dumps"),
}
METHODS = frozenset("strip lstrip rstrip lower upper title casefold split splitlines join replace find "
                    "startswith endswith count isdigit isdecimal isalpha isspace partition append "
                    "extend sort reverse add items keys values get setdefault update copy".split())
FUNCTIONS = {fn.__name__: fn for fn in (
    abs, all, any, bool, dict, enumerate, filter, float, int, isinstance, len, list, map,
    max, min, range, reversed, round, set, sorted, str, sum, tuple, zip, divmod
)}
RESERVED = set(FUNCTIONS) | set(MODULES) | {"text", "rows"}
NODES = (ast.Module, ast.Assign, ast.AugAssign, ast.FunctionDef, ast.arguments, ast.arg,
         ast.Return, ast.For, ast.If, ast.Break, ast.Continue, ast.Pass, ast.Expr,
         ast.Name, ast.Load, ast.Store, ast.List, ast.Tuple, ast.Dict, ast.Set,
         ast.Subscript, ast.Slice, ast.Constant, ast.ListComp, ast.DictComp, ast.GeneratorExp,
         ast.SetComp, ast.comprehension, ast.Call, ast.keyword, ast.UnaryOp, ast.USub,
         ast.UAdd, ast.Not, ast.BoolOp, ast.And, ast.Or, ast.BinOp, ast.Add, ast.Sub,
         ast.Div, ast.FloorDiv, ast.Mod, ast.Mult, ast.Pow, ast.Compare, ast.Eq, ast.NotEq,
         ast.Lt, ast.Gt, ast.LtE, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot, ast.IfExp,
         ast.Attribute, ast.Import, ast.alias)


def _valid_name(name):
    return not name.startswith("_") and name not in RESERVED and len(name) <= 64


def checked_program(program):
    if type(program) is not str or not 1 <= len(program) <= 4800:
        raise ValueError()
    tree = ast.parse(program, mode="exec")
    functions = {n.name for n in tree.body if type(n) is ast.FunctionDef}
    for i, n in enumerate(ast.walk(tree)):
        if i >= 750 or type(n) not in NODES:
            raise ValueError()
        if type(n) is ast.Import:
            if n not in tree.body or any(a.asname or a.name not in MODULES for a in n.names):
                raise ValueError()
        elif type(n) is ast.FunctionDef:
            if (n not in tree.body or not _valid_name(n.name) or n.decorator_list or n.returns
                    or n.args.vararg or n.args.kwarg or getattr(n, "type_params", None)):
                raise ValueError()
        elif type(n) is ast.arg:
            if not _valid_name(n.arg) or n.annotation:
                raise ValueError()
        elif type(n) is ast.Name:
            if n.id.startswith("_") or (isinstance(n.ctx, ast.Store) and not _valid_name(n.id)):
                raise ValueError()
        elif type(n) is ast.Attribute:
            module = n.value.id if type(n.value) is ast.Name else None
            if (type(n.ctx) is not ast.Load or n.attr.startswith("_") or
                    (n.attr not in METHODS and (module not in MODULES or n.attr not in vars(MODULES[module])))):
                raise ValueError()
        elif type(n) is ast.Call:
            if type(n.func) is ast.Name:
                if n.func.id not in FUNCTIONS and n.func.id not in functions:
                    raise ValueError()
            elif type(n.func) is not ast.Attribute:
                raise ValueError()
            if any(not k.arg or k.arg.startswith("_") for k in n.keywords):
                raise ValueError()
        elif type(n) is ast.comprehension and n.is_async:
            raise ValueError()
        elif type(n) is ast.Constant and type(n.value) not in (type(None), str, float, int, bool):
            raise ValueError()
    # Imports are declarative. No import machinery is available to the script.
    tree.body[:] = [n for n in tree.body if not isinstance(n, ast.Import)]
    return tree


def run_filtered(program, text, rows):
    tree = checked_program(program)
    ctx = {"__builtins__": {}, "text": text, "rows": rows, **FUNCTIONS, **MODULES}
    exec(compile(tree, "<isolated-data-program>", "exec", dont_inherit=True), ctx, ctx)
    if "result" not in ctx:
        raise ValueError()
    return ctx["result"]
