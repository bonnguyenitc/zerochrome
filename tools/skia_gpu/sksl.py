"""SkSL subset compiler + bytecode VM interface (tools/skia_gpu).

Pipeline:
  source -> tokenize -> parse AST -> (a) AST interpreter reference (Python float64)
                                     (b) bytecode compiler (static type + stack verifier)
                                     (c) C VM (c/sksl_vm.c -> build/librr_skia.so)

Supported SkSL subset
---------------------
  - types: float, half, int, bool, float2/3/4, half2/3/4, vec2/3/4
  - top-level: `uniform <type> <name>;` declarations, one `main(<vec2> p)` function
  - statements: var decl (with optional `const`), expr, return, if/else, blocks,
                constant-bound `for (int i = A; i < B; i++)` (compile-time unrolled;
                break/continue are not supported inside for loops)
  - expressions: + - * / % (component-wise; scalar broadcasts), unary - ! +,
                 comparisons < <= > >= == != (scalars), && ||, ternary ?:,
                 assignment = += -= *= /= (variables only), ++/--,
                 swizzles .xyzw/.rgba/.xxyy/... (any 1..4 channels),
                 constant indexing v[0], constructors float2/float3/float4/...,
                 builtins: mix clamp min max abs floor ceil fract mod sign round
                 trunc saturate step smoothstep sin cos tan asin acos atan(y,x)
                 atan(x) sqrt pow exp exp2 log log2 length distance dot normalize
                 radians degrees
  - implicit built-in uniforms: iResolution (vec2 w,h), iTime (float seconds),
    iFrame (float frame index); user uniforms come from the `uniforms` dict.
  - main() `coord` argument is the pixel coordinate in shader-local space
    (default: canvas pixel center x+0.5, y+0.5).
"""
from __future__ import annotations

import ctypes
import math
import os
import struct

# ----------------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------------

class SkslError(Exception):
    def __init__(self, msg, line=None, col=None):
        self.msg = msg
        self.line = line
        self.col = col
        loc = ""
        if line is not None:
            loc = f" at line {line}, col {col}" if col is not None else f" at line {line}"
        super().__init__(f"SkSL error{loc}: {msg}")


# ----------------------------------------------------------------------------
# Float32 emulation helpers for the AST interpreter
# ----------------------------------------------------------------------------
# The C bytecode VM performs all arithmetic in IEEE-754 float32 and calls the
# C single-precision libm (sinf/cosf/powf/...).  To make the AST interpreter a
# faithful reference (including precision-sensitive hashes like
# fract(sin(dot(p,k))*43758.5453)) the interpreter rounds every operation to
# float32 and calls the same single-precision libm symbols when available.
# Rounding a double-precision exact +,-,*,/,sqrt result to float32 is provably
# identical to direct float32 rounding (double p=53 >= 2*24+2), so only libm
# calls need the float32 entry points.

_CF32 = ctypes.c_float
_LIBM_INIT = False
_LIBM_SYMS = {}
_UNARY_F32 = ("sinf", "cosf", "tanf", "asinf", "acosf", "atanf", "sqrtf",
              "expf", "exp2f", "logf", "log2f", "floorf", "ceilf", "roundf",
              "truncf", "fabsf")
_BINARY_F32 = ("atan2f", "powf")


def _init_libm():
    global _LIBM_INIT
    if _LIBM_INIT:
        return
    _LIBM_INIT = True
    lib = None
    for cand in (None, "libm.so.6", "/usr/lib/libSystem.B.dylib"):
        try:
            lib = ctypes.CDLL(cand)
            break
        except Exception:
            continue
    if lib is None:
        return
    for name in _UNARY_F32:
        try:
            fn = getattr(lib, name)
            fn.argtypes = [ctypes.c_float]
            fn.restype = ctypes.c_float
            _LIBM_SYMS[name] = fn
        except Exception:
            pass
    for name in _BINARY_F32:
        try:
            fn = getattr(lib, name)
            fn.argtypes = [ctypes.c_float, ctypes.c_float]
            fn.restype = ctypes.c_float
            _LIBM_SYMS[name] = fn
        except Exception:
            pass


def _f32(x):
    return _CF32(x).value


def _mf1(name, x):
    if not _LIBM_INIT:
        _init_libm()
    fn = _LIBM_SYMS.get(name)
    if fn is not None:
        return fn(float(x))
    # fallback: double math then round to f32
    xf = _f32(x)
    base = name[:-1] if name.endswith("f") else name
    if base == "floor":
        return xf if not math.isfinite(xf) else _f32(math.floor(xf))
    if base == "ceil":
        return xf if not math.isfinite(xf) else _f32(math.ceil(xf))
    if base == "round":
        return xf if not math.isfinite(xf) else _f32(_py_round(xf))
    if base == "trunc":
        return xf if not math.isfinite(xf) else _f32(math.trunc(xf))
    if base == "fabs":
        return _f32(abs(xf))
    a = "exp2" if base == "exp2" else ("log2" if base == "log2" else base)
    try:
        if base == "asin":
            v = math.asin(xf) if -1.0 <= xf <= 1.0 else float("nan")
        elif base == "acos":
            v = math.acos(xf) if -1.0 <= xf <= 1.0 else float("nan")
        elif base == "sqrt":
            v = math.sqrt(xf) if xf >= 0.0 else float("nan")
        elif base == "log":
            v = math.log(xf) if xf > 0.0 else (float("-inf") if xf == 0.0 else float("nan"))
        elif base == "log2":
            v = math.log2(xf) if xf > 0.0 else (float("-inf") if xf == 0.0 else float("nan"))
        elif base == "exp":
            v = math.exp(xf)
        elif base == "exp2":
            v = 2.0 ** xf
        else:
            v = getattr(math, a)(xf)
    except (ValueError, OverflowError):
        v = float("nan")
        if base in ("exp", "exp2"):
            v = float("inf")
    return _f32(v)


def _mf2(name, x, y):
    if not _LIBM_INIT:
        _init_libm()
    fn = _LIBM_SYMS.get(name)
    if fn is not None:
        return fn(float(x), float(y))
    xf = _f32(x); yf = _f32(y)
    if name == "atan2f":
        return _f32(math.atan2(xf, yf))
    if name == "powf":
        try:
            return _f32(math.pow(xf, yf))
        except (ValueError, OverflowError):
            return float("nan")
    return _f32(float(x) + 0.0)


def _f32_floor(x):
    return _mf1("floorf", x)


def _f32_ceil(x):
    return _mf1("ceilf", x)


def _f32_round(x):
    return _mf1("roundf", x)


def _f32_trunc(x):
    return _mf1("truncf", x)


def _f32_abs(x):
    return _mf1("fabsf", x)


def _f32_mod(x, y):
    if y == 0.0:
        return float("nan")
    q = _f32(x / y)
    return _f32(x - _f32(y * _f32_floor(q)))


def _f32_div(x, y):
    if y == 0.0:
        if x == 0.0 or not math.isfinite(x):
            return float("nan")
        return float("inf") if x > 0 else float("-inf")
    return _f32(x / y)


# ----------------------------------------------------------------------------
# Opcodes / builtin ids  (keep in sync with c/sksl_vm.c)
# ----------------------------------------------------------------------------

OP_CONST = 0
OP_LOAD = 1
OP_STORE = 2
OP_UNIFORM = 3
OP_COORD = 4
OP_POP = 5
OP_ADD = 6
OP_SUB = 7
OP_MUL = 8
OP_DIV = 9
OP_MOD = 10
OP_NEG = 11
OP_NOT = 12
OP_LT = 13
OP_LE = 14
OP_GT = 15
OP_GE = 16
OP_EQ = 17
OP_NE = 18
OP_AND = 19
OP_OR = 20
OP_JMP = 21
OP_JMP_IF_FALSE = 22
OP_CALL = 23
OP_RETURN = 24
OP_SWIZZLE = 25
OP_CTOR = 26
OP_DUP = 27

OP_NAMES = {
    OP_CONST: "CONST", OP_LOAD: "LOAD", OP_STORE: "STORE", OP_UNIFORM: "UNIFORM",
    OP_COORD: "COORD", OP_POP: "POP", OP_ADD: "ADD", OP_SUB: "SUB", OP_MUL: "MUL",
    OP_DIV: "DIV", OP_MOD: "MOD", OP_NEG: "NEG", OP_NOT: "NOT", OP_LT: "LT",
    OP_LE: "LE", OP_GT: "GT", OP_GE: "GE", OP_EQ: "EQ", OP_NE: "NE", OP_AND: "AND",
    OP_OR: "OR", OP_JMP: "JMP", OP_JMP_IF_FALSE: "JMP_IF_FALSE", OP_CALL: "CALL",
    OP_RETURN: "RETURN", OP_SWIZZLE: "SWIZZLE", OP_CTOR: "CTOR", OP_DUP: "DUP",
}

BI_MIX = 0
BI_CLAMP = 1
BI_MIN = 2
BI_MAX = 3
BI_ABS = 4
BI_FLOOR = 5
BI_CEIL = 6
BI_FRACT = 7
BI_MOD = 8
BI_SIN = 9
BI_COS = 10
BI_TAN = 11
BI_ATAN2 = 12
BI_ATAN = 13
BI_ASIN = 14
BI_ACOS = 15
BI_SQRT = 16
BI_POW = 17
BI_EXP = 18
BI_EXP2 = 19
BI_LOG = 20
BI_LOG2 = 21
BI_SIGN = 22
BI_ROUND = 23
BI_TRUNC = 24
BI_SATURATE = 25
BI_STEP = 26
BI_SMOOTHSTEP = 27
BI_LENGTH = 28
BI_DISTANCE = 29
BI_DOT = 30
BI_NORMALIZE = 31
BI_RADIANS = 32
BI_DEGREES = 33

BUILTIN_ID = {
    "mix": BI_MIX, "clamp": BI_CLAMP, "min": BI_MIN, "max": BI_MAX,
    "abs": BI_ABS, "floor": BI_FLOOR, "ceil": BI_CEIL, "fract": BI_FRACT,
    "mod": BI_MOD, "sin": BI_SIN, "cos": BI_COS, "tan": BI_TAN,
    "atan": BI_ATAN,  # special: 1-arg atan or 2-arg atan(y,x); see compiler
    "asin": BI_ASIN, "acos": BI_ACOS, "sqrt": BI_SQRT, "pow": BI_POW,
    "exp": BI_EXP, "exp2": BI_EXP2, "log": BI_LOG, "log2": BI_LOG2,
    "sign": BI_SIGN, "round": BI_ROUND, "trunc": BI_TRUNC,
    "saturate": BI_SATURATE, "step": BI_STEP, "smoothstep": BI_SMOOTHSTEP,
    "length": BI_LENGTH, "distance": BI_DISTANCE, "dot": BI_DOT,
    "normalize": BI_NORMALIZE, "radians": BI_RADIANS, "degrees": BI_DEGREES,
}
BUILTIN_ARGC = {
    "mix": 3, "clamp": 3, "min": 2, "max": 2, "abs": 1, "floor": 1, "ceil": 1,
    "fract": 1, "mod": 2, "sin": 1, "cos": 1, "tan": 1, "asin": 1, "acos": 1,
    "sqrt": 1, "pow": 2, "exp": 1, "exp2": 1, "log": 1, "log2": 1,
    "sign": 1, "round": 1, "trunc": 1, "saturate": 1, "step": 2, "smoothstep": 3,
    "length": 1, "distance": 2, "dot": 2, "normalize": 1, "radians": 1,
    "degrees": 1,
}
UNARY_BUILTINS = {
    "abs", "floor", "ceil", "fract", "sin", "cos", "tan", "asin", "acos",
    "sqrt", "exp", "exp2", "log", "log2", "sign", "round", "trunc",
    "saturate", "radians", "degrees",
}
BINARY_LANEWISE_BUILTINS = {"min", "max", "mod", "pow", "step"}
BI_NAMES = {v: k for k, v in BUILTIN_ID.items()}

TYPE_SIZES = {
    "float": 1, "half": 1, "int": 1, "bool": 1,
    "float2": 2, "float3": 3, "float4": 4,
    "half2": 2, "half3": 3, "half4": 4,
    "vec2": 2, "vec3": 3, "vec4": 4,
}
SCALAR_CASTS = {"float", "half", "int", "bool"}
IMPLICIT_UNIFORMS = {"iResolution": 2, "iTime": 1, "iFrame": 1}
SWIZZLE_MAP = {"x": 0, "y": 1, "z": 2, "w": 3, "r": 0, "g": 1, "b": 2, "a": 3}
SWIZZLE_CHARS = "xyzwrgba"


# ----------------------------------------------------------------------------
# Tokenizer
# ----------------------------------------------------------------------------

class Tok:
    __slots__ = ("type", "value", "line", "col", "pos")

    def __init__(self, type_, value, line, col, pos):
        self.type = type_
        self.value = value
        self.line = line
        self.col = col
        self.pos = pos

    def __repr__(self):
        return f"Tok({self.type},{self.value!r},{self.line}:{self.col})"


_TWO_CHAR_OPS = ("<=", ">=", "==", "!=", "&&", "||", "+=", "-=", "*=", "/=", "++", "--")
_ONE_CHAR_OPS = "+-*/%<>=!?:;,.(){}[]"


def tokenize(src):
    toks = []
    i = 0
    n = len(src)
    line = 1
    col = 1
    while i < n:
        c = src[i]
        if c in " \t\r":
            i += 1
            col += 1
            continue
        if c == "\n":
            i += 1
            line += 1
            col = 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            if j < 0:
                j = n
            col += j - i
            i = j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise SkslError("unterminated block comment", line, col)
            seg = src[i:j + 2]
            nl = seg.count("\n")
            if nl:
                line += nl
                col = len(seg) - seg.rfind("\n")
            else:
                col += len(seg)
            i = j + 2
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (src[j].isdigit() or (src[j] == "." and not seen_dot)):
                if src[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            text = src[i:j]
            try:
                val = float(text)
            except ValueError:
                raise SkslError(f"invalid number literal {text!r}", line, col)
            toks.append(Tok("num", val, line, col, i))
            col += j - i
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            text = src[i:j]
            toks.append(Tok("ident", text, line, col, i))
            col += j - i
            i = j
            continue
        matched = None
        for op in _TWO_CHAR_OPS:
            if src.startswith(op, i):
                matched = op
                break
        if matched is None and c in _ONE_CHAR_OPS:
            matched = c
        if matched is None:
            raise SkslError(f"unexpected character {c!r}", line, col)
        toks.append(Tok("op", matched, line, col, i))
        i += len(matched)
        col += len(matched)
    toks.append(Tok("eof", "", line, col, n))
    return toks


# ----------------------------------------------------------------------------
# AST
# ----------------------------------------------------------------------------

class Node:
    def __init__(self, kind, line, col, **kw):
        self.kind = kind
        self.line = line
        self.col = col
        self.__dict__.update(kw)

    def __repr__(self):
        fields = {k: v for k, v in self.__dict__.items() if k not in ("kind", "line", "col")}
        return f"{self.kind}({fields})"


class UniformDecl:
    def __init__(self, type_, name, init, line, col):
        self.type = type_
        self.name = name
        self.init = init
        self.line = line
        self.col = col


class FunctionDef:
    """User-defined SkSL function: name -> return type / params / body."""

    def __init__(self, name, ret_type, params, body, line, col):
        self.name = name
        self.ret_type = ret_type
        self.params = params        # list of (type, name, line, col)
        self.body = body            # block Node
        self.line = line
        self.col = col


class Program:
    def __init__(self):
        self.uniforms = []          # list[UniformDecl]
        self.uniform_defaults = {}  # name -> list[float] (width-matched default initializer)
        self.functions = {}         # name -> FunctionDef (user helpers, excluding main)
        self.ret_type = None
        self.param_type = None
        self.param_name = None
        self.body = None            # block Node
        self.source = ""
        self._uniform_decl_map = None


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self, k=0):
        idx = self.pos + k
        if idx >= len(self.toks):
            return self.toks[-1]
        return self.toks[idx]

    def nxt(self):
        t = self.toks[self.pos]
        if t.type != "eof":
            self.pos += 1
        return t

    def error(self, tok, msg):
        raise SkslError(msg, tok.line, tok.col)

    def expect_op(self, op):
        t = self.nxt()
        if t.type != "op" or t.value != op:
            self.error(t, f"expected '{op}', got {t.value!r}")
        return t

    def expect_ident(self):
        t = self.nxt()
        if t.type != "ident":
            self.error(t, f"expected identifier, got {t.value!r}")
        return t

    def is_op(self, tok, op):
        return tok.type == "op" and tok.value == op

    # -- top level ----------------------------------------------------------

    def parse_program(self):
        prog = Program()
        seen_uniforms = set()
        while self.peek().type != "eof":
            t = self.peek()
            if t.type == "ident" and t.value == "uniform":
                self.nxt()
                tt = self.expect_ident()
                if tt.value not in TYPE_SIZES:
                    self.error(tt, f"unknown uniform type {tt.value!r}")
                name_tok = self.expect_ident()
                if name_tok.value in seen_uniforms:
                    self.error(name_tok, f"duplicate uniform '{name_tok.value}'")
                seen_uniforms.add(name_tok.value)
                init = None
                if self.is_op(self.peek(), "="):
                    self.nxt()
                    init = self.parse_expr()
                self.expect_op(";")
                prog.uniforms.append(UniformDecl(tt.value, name_tok.value, init,
                                                 name_tok.line, name_tok.col))
            elif t.type == "ident" and (t.value in TYPE_SIZES or t.value == "void"):
                rt = self.nxt()
                name_tok = self.expect_ident()
                if name_tok.value in TYPE_SIZES or name_tok.value in ("uniform", "return",
                                                                      "if", "for", "while", "else"):
                    self.error(name_tok, f"'{name_tok.value}' cannot be used as a function name")
                self.expect_op("(")
                params = []
                if not self.is_op(self.peek(), ")"):
                    while True:
                        pt = self.expect_ident()
                        if pt.value not in TYPE_SIZES:
                            self.error(pt, f"unknown parameter type {pt.value!r}")
                        pn = self.expect_ident()
                        if any(p[1] == pn.value for p in params):
                            self.error(pn, f"duplicate parameter name '{pn.value}'")
                        params.append((pt.value, pn.value, pt.line, pt.col))
                        if self.is_op(self.peek(), ","):
                            self.nxt()
                            continue
                        break
                self.expect_op(")")
                body = self.parse_block()
                if name_tok.value == "main":
                    if rt.value == "void":
                        self.error(name_tok, "main() must return a color vector, not void")
                    if prog.body is not None:
                        self.error(name_tok, "duplicate main() function")
                    if len(params) != 1:
                        self.error(name_tok, "main() must take exactly one vec2 parameter")
                    if TYPE_SIZES[params[0][0]] != 2:
                        self.error(name_tok, "main() parameter must be float2/half2/vec2")
                    prog.ret_type = rt.value
                    prog.param_type = params[0][0]
                    prog.param_name = params[0][1]
                    prog.body = body
                else:
                    if name_tok.value in prog.functions:
                        self.error(name_tok, f"duplicate function '{name_tok.value}'")
                    prog.functions[name_tok.value] = FunctionDef(
                        name_tok.value, rt.value, params, body, name_tok.line, name_tok.col)
            else:
                self.error(t, f"unexpected token {t.value!r} at top level "
                              f"(expected uniform or function definition)")
        if prog.body is None:
            raise SkslError("missing main() function")
        return prog

    # -- statements ---------------------------------------------------------

    def parse_block(self):
        t = self.expect_op("{")
        stmts = []
        while not self.is_op(self.peek(), "}"):
            if self.peek().type == "eof":
                self.error(self.peek(), "unterminated block (missing '}')")
            stmts.append(self.parse_stmt())
        self.expect_op("}")
        return Node("block", t.line, t.col, stmts=stmts)

    def parse_vardecl(self, expect_semi=True):
        const_tok = None
        if self.peek().type == "ident" and self.peek().value == "const":
            const_tok = self.nxt()
        tt = self.expect_ident()
        if tt.value not in TYPE_SIZES:
            self.error(tt, f"unknown type {tt.value!r}")
        line, col = tt.line, tt.col
        items = []
        while True:
            name_tok = self.expect_ident()
            init = None
            if self.is_op(self.peek(), "="):
                self.nxt()
                init = self.parse_expr()
            items.append((name_tok.value, init, name_tok.line, name_tok.col))
            if self.is_op(self.peek(), ","):
                self.nxt()
                continue
            break
        if expect_semi:
            self.expect_op(";")
        return Node("vardecl", line, col, type=tt.value, items=items)

    def parse_stmt(self):
        t = self.peek()
        if self.is_op(t, "{"):
            return self.parse_block()
        if self.is_op(t, ";"):
            self.nxt()
            return Node("block", t.line, t.col, stmts=[])
        if t.type == "ident":
            if t.value == "return":
                self.nxt()
                expr = None
                if not self.is_op(self.peek(), ";"):
                    expr = self.parse_expr()
                self.expect_op(";")
                return Node("return", t.line, t.col, expr=expr)
            if t.value == "if":
                self.nxt()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                then = self.parse_stmt()
                els = None
                if self.peek().type == "ident" and self.peek().value == "else":
                    self.nxt()
                    els = self.parse_stmt()
                return Node("if", t.line, t.col, cond=cond, then=then, els=els)
            if t.value == "while":
                self.nxt()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                body = self.parse_stmt()
                return Node("while", t.line, t.col, cond=cond, body=body)
            if t.value == "for":
                self.nxt()
                self.expect_op("(")
                if self.is_op(self.peek(), ";"):
                    self.nxt()
                    init = None
                elif self.peek().type == "ident" and self.peek().value in TYPE_SIZES and \
                        self.peek(1).type == "ident":
                    init = self.parse_vardecl(expect_semi=False)
                    self.expect_op(";")
                elif self.peek().type == "ident" and self.peek().value == "const":
                    init = self.parse_vardecl(expect_semi=False)
                    self.expect_op(";")
                else:
                    ie = self.parse_expr()
                    self.expect_op(";")
                    init = Node("exprstmt", ie.line, ie.col, expr=ie)
                if self.is_op(self.peek(), ";"):
                    cond = None
                    self.nxt()
                else:
                    cond = self.parse_expr()
                    self.expect_op(";")
                if self.is_op(self.peek(), ")"):
                    update = None
                else:
                    update = self.parse_expr()
                self.expect_op(")")
                body = self.parse_stmt()
                return Node("for", t.line, t.col, init=init, cond=cond,
                            update=update, body=body)
            if t.value == "break":
                self.nxt()
                self.expect_op(";")
                return Node("break", t.line, t.col)
            if t.value == "continue":
                self.nxt()
                self.expect_op(";")
                return Node("continue", t.line, t.col)
            if t.value == "const" and self.peek(1).type == "ident" and \
                    self.peek(1).value in TYPE_SIZES:
                return self.parse_vardecl(expect_semi=True)
            if t.value in TYPE_SIZES and self.peek(1).type == "ident":
                return self.parse_vardecl(expect_semi=True)
        e = self.parse_expr()
        self.expect_op(";")
        return Node("exprstmt", e.line, e.col, expr=e)

    # -- expressions --------------------------------------------------------

    def parse_expr(self):
        lhs = self.parse_ternary()
        t = self.peek()
        if t.type == "op" and t.value in ("=", "+=", "-=", "*=", "/="):
            self.nxt()
            rhs = self.parse_expr()
            if lhs.kind == "var":
                return Node("assign", t.line, t.col, op=t.value, name=lhs.name,
                            swz=None, value=rhs)
            if lhs.kind == "swz" and lhs.base.kind == "var" and len(lhs.chars) == 1:
                return Node("assign", t.line, t.col, op=t.value, name=lhs.base.name,
                            swz=lhs.chars, value=rhs)
            raise SkslError("assignment target must be a variable or single-component swizzle",
                            t.line, t.col)
        return lhs

    def parse_ternary(self):
        cond = self.parse_or()
        if self.is_op(self.peek(), "?"):
            t = self.nxt()
            a = self.parse_expr()
            self.expect_op(":")
            b = self.parse_ternary()
            return Node("tern", t.line, t.col, cond=cond, a=a, b=b)
        return cond

    def parse_or(self):
        lhs = self.parse_and()
        while self.is_op(self.peek(), "||"):
            t = self.nxt()
            rhs = self.parse_and()
            lhs = Node("bin", t.line, t.col, op="||", l=lhs, r=rhs)
        return lhs

    def parse_and(self):
        lhs = self.parse_eq()
        while self.is_op(self.peek(), "&&"):
            t = self.nxt()
            rhs = self.parse_eq()
            lhs = Node("bin", t.line, t.col, op="&&", l=lhs, r=rhs)
        return lhs

    def parse_eq(self):
        lhs = self.parse_rel()
        while self.peek().type == "op" and self.peek().value in ("==", "!="):
            t = self.nxt()
            rhs = self.parse_rel()
            lhs = Node("bin", t.line, t.col, op=t.value, l=lhs, r=rhs)
        return lhs

    def parse_rel(self):
        lhs = self.parse_add()
        while self.peek().type == "op" and self.peek().value in ("<", "<=", ">", ">="):
            t = self.nxt()
            rhs = self.parse_add()
            lhs = Node("bin", t.line, t.col, op=t.value, l=lhs, r=rhs)
        return lhs

    def parse_add(self):
        lhs = self.parse_mul()
        while self.peek().type == "op" and self.peek().value in ("+", "-"):
            t = self.nxt()
            rhs = self.parse_mul()
            lhs = Node("bin", t.line, t.col, op=t.value, l=lhs, r=rhs)
        return lhs

    def parse_mul(self):
        lhs = self.parse_unary()
        while self.peek().type == "op" and self.peek().value in ("*", "/", "%"):
            t = self.nxt()
            rhs = self.parse_unary()
            lhs = Node("bin", t.line, t.col, op=t.value, l=lhs, r=rhs)
        return lhs

    def parse_unary(self):
        t = self.peek()
        if t.type == "op" and t.value in ("-", "!", "+"):
            self.nxt()
            x = self.parse_unary()
            return Node("un", t.line, t.col, op=t.value, x=x)
        return self.parse_postfix()

    def parse_postfix(self):
        base = self.parse_primary()
        while True:
            t = self.peek()
            if self.is_op(t, "."):
                self.nxt()
                sw = self.expect_ident()
                chars = sw.value
                if len(chars) < 1 or len(chars) > 4 or any(ch not in SWIZZLE_CHARS for ch in chars):
                    self.error(sw, f"invalid swizzle '.{chars}'")
                base = Node("swz", t.line, t.col, base=base, chars=chars)
            elif self.is_op(t, "["):
                self.nxt()
                idx = self.parse_expr()
                self.expect_op("]")
                base = Node("index", t.line, t.col, base=base, idx=idx)
            elif t.type == "op" and t.value in ("++", "--"):
                self.nxt()
                if base.kind != "var":
                    self.error(t, "++/-- target must be a variable")
                base = Node("post", t.line, t.col, op=t.value, name=base.name)
            else:
                break
        return base

    def parse_primary(self):
        t = self.peek()
        if t.type == "num":
            self.nxt()
            return Node("num", t.line, t.col, val=t.value)
        if t.type == "ident":
            self.nxt()
            if t.value == "true":
                return Node("num", t.line, t.col, val=1.0)
            if t.value == "false":
                return Node("num", t.line, t.col, val=0.0)
            if self.is_op(self.peek(), "("):
                self.nxt()
                args = []
                if not self.is_op(self.peek(), ")"):
                    while True:
                        args.append(self.parse_expr())
                        if self.is_op(self.peek(), ","):
                            self.nxt()
                            continue
                        break
                self.expect_op(")")
                return Node("call", t.line, t.col, name=t.value, args=args)
            return Node("var", t.line, t.col, name=t.value)
        if self.is_op(t, "("):
            self.nxt()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        self.error(t, f"unexpected token {t.value!r} in expression")


def _collect_user_calls(node, func_names, out):
    if isinstance(node, Node):
        if node.kind == "call" and node.name in func_names:
            out.append((node.name, getattr(node, "line", None), getattr(node, "col", None)))
        for k, v in node.__dict__.items():
            if k in ("kind", "line", "col"):
                continue
            _collect_user_calls(v, func_names, out)
    elif isinstance(node, (list, tuple)):
        for x in node:
            _collect_user_calls(x, func_names, out)


def _check_recursion(prog):
    names = set(prog.functions.keys())
    if not names:
        return
    graph = {}
    for name, fdef in prog.functions.items():
        calls = []
        _collect_user_calls(fdef.body, names, calls)
        graph[name] = calls
    state = {}
    stack = []

    def dfs(name):
        state[name] = 1
        stack.append(name)
        for callee, line, col in graph.get(name, []):
            st = state.get(callee, 0)
            if st == 0:
                dfs(callee)
            elif st == 1:
                idx = stack.index(callee)
                cycle = stack[idx:] + [callee]
                raise SkslError(
                    f"recursive function call cycle is not supported: {' -> '.join(cycle)}",
                    line, col)
        stack.pop()
        state[name] = 2

    for name in sorted(prog.functions.keys()):
        if state.get(name, 0) == 0:
            dfs(name)


def _finalize_program(prog):
    # uniform default initializers (constant expressions; scalar broadcast to vector type)
    defaults = {}
    for u in prog.uniforms:
        if u.init is None:
            continue
        w = TYPE_SIZES[u.type]
        try:
            v = _const_eval(u.init)
        except SkslError as ex:
            raise SkslError(
                f"uniform '{u.name}' default must be a constant expression ({ex.msg})",
                u.line, u.col)
        defaults[u.name] = [_f32(v)] * w
    prog.uniform_defaults = defaults
    _check_recursion(prog)


def parse_sksl(src):
    toks = tokenize(src)
    p = Parser(toks)
    prog = p.parse_program()
    prog.source = src
    _finalize_program(prog)
    return prog


# ----------------------------------------------------------------------------
# Shared semantic helpers (used identically by interpreter & compiler)
# ----------------------------------------------------------------------------

def _swizzle_indices(chars):
    return [SWIZZLE_MAP[c] for c in chars]


def _check_compat(a, b, ctx):
    if a != b and a != 1 and b != 1:
        raise SkslError(f"vector width mismatch in {ctx}: {a} vs {b}")
    return a if a >= b else b


def builtin_result_width(name, arg_w):
    """Validate builtin argument widths & return result width (raises SkslError)."""
    nargs = len(arg_w)
    if name == "atan":
        if nargs == 1:
            return arg_w[0]
        if nargs == 2:
            return _check_compat(arg_w[0], arg_w[1], "atan")
        raise SkslError(f"atan expects 1 or 2 arguments, got {nargs}")
    exp_args = BUILTIN_ARGC.get(name)
    if exp_args is None:
        raise SkslError(f"unknown builtin '{name}'")
    if nargs != exp_args:
        raise SkslError(f"builtin '{name}' expects {exp_args} argument(s), got {nargs}")
    if name in UNARY_BUILTINS:
        return arg_w[0]
    if name in BINARY_LANEWISE_BUILTINS or name == "atan":
        return _check_compat(arg_w[0], arg_w[1], name)
    if name == "mix":
        a, b, t = arg_w
        if a != b:
            raise SkslError(f"mix: first two args must have equal width ({a} vs {b})")
        if t not in (1, a):
            raise SkslError(f"mix: t width {t} incompatible with {a}")
        return a
    if name == "clamp":
        x, lo, hi = arg_w
        if lo not in (1, x) or hi not in (1, x):
            raise SkslError(f"clamp: bounds width incompatible with {x}")
        return x
    if name == "smoothstep":
        e0, e1, x = arg_w
        if e0 not in (1, x) or e1 not in (1, x):
            raise SkslError(f"smoothstep: edge width incompatible with {x}")
        return x
    if name == "length":
        return 1
    if name == "dot":
        if arg_w[0] != arg_w[1]:
            raise SkslError(f"dot: width mismatch {arg_w[0]} vs {arg_w[1]}")
        return 1
    if name == "distance":
        if arg_w[0] != arg_w[1]:
            raise SkslError(f"distance: width mismatch {arg_w[0]} vs {arg_w[1]}")
        return 1
    if name == "normalize":
        return arg_w[0]
    raise SkslError(f"unknown builtin '{name}'")


def ctor_validate(target, arg_w):
    """Validate constructor argument widths; raise SkslError if invalid."""
    nargs = len(arg_w)
    if nargs == 0:
        raise SkslError("constructor requires at least one argument")
    if nargs == 1:
        an = arg_w[0]
        if an == 1 or an >= target or (an + 1 == target):
            return
        raise SkslError(f"cannot construct vec{target} from vec{an}")
    total = sum(arg_w)
    if total != target:
        raise SkslError(f"constructor expects {target} components, got {total}")


# ----------------------------------------------------------------------------
# AST Interpreter (float32-emulated reference, matching the C bytecode VM)
# ----------------------------------------------------------------------------

def _py_round(x):
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _apply_unary(name, x):
    x = _f32(x)
    if name == "abs":
        return _f32_abs(x)
    if name == "floor":
        return _f32_floor(x)
    if name == "ceil":
        return _f32_ceil(x)
    if name == "fract":
        return _f32(x - _f32_floor(x))
    if name == "sin":
        return _mf1("sinf", x)
    if name == "cos":
        return _mf1("cosf", x)
    if name == "tan":
        return _mf1("tanf", x)
    if name == "asin":
        return _mf1("asinf", x)
    if name == "acos":
        return _mf1("acosf", x)
    if name == "atan":
        return _mf1("atanf", x)
    if name == "sqrt":
        return _mf1("sqrtf", x)
    if name == "exp":
        return _mf1("expf", x)
    if name == "exp2":
        return _mf1("exp2f", x)
    if name == "log":
        return _mf1("logf", x)
    if name == "log2":
        return _mf1("log2f", x)
    if name == "sign":
        return 1.0 if x > 0.0 else (-1.0 if x < 0.0 else 0.0)
    if name == "round":
        return _f32_round(x)
    if name == "trunc":
        return _f32_trunc(x)
    if name == "saturate":
        return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
    if name == "radians":
        return _f32(x * _f32(0.017453292519943295))
    if name == "degrees":
        return _f32(x * _f32(57.29577951308232))
    raise SkslError(f"unknown unary builtin {name}")


def _apply_lanewise_unary(name, val):
    return [_apply_unary(name, x) for x in val]


def _broadcast_pair(a, b, ctx):
    na, nb = len(a), len(b)
    nr = _check_compat(na, nb, ctx)
    return nr, [a[0] if na == 1 else a[i] for i in range(nr)], \
        [b[0] if nb == 1 else b[i] for i in range(nr)]


def _apply_builtin(name, args):
    """Evaluate a builtin on list-of-float32 values (same ops as C VM)."""
    arg_w = [len(a) for a in args]
    builtin_result_width(name, arg_w)
    if name == "atan":
        if len(args) == 1:
            return [_mf1("atanf", x) for x in args[0]]
        nr, y, x = _broadcast_pair(args[0], args[1], "atan")
        return [_mf2("atan2f", y[i], x[i]) for i in range(nr)]
    if name in UNARY_BUILTINS:
        return _apply_lanewise_unary(name, args[0])
    if name in BINARY_LANEWISE_BUILTINS:
        nr, a, b = _broadcast_pair(args[0], args[1], name)
        out = []
        for i in range(nr):
            x, y = a[i], b[i]
            if name == "min":
                out.append(x if x < y else y)
            elif name == "max":
                out.append(x if x > y else y)
            elif name == "mod":
                out.append(_f32_mod(x, y))
            elif name == "pow":
                out.append(_mf2("powf", x, y))
            elif name == "step":
                out.append(0.0 if y < x else 1.0)
        return out
    if name == "mix":
        a, b, t = args
        na = len(a)
        out = []
        for i in range(na):
            ti = t[0] if len(t) == 1 else t[i]
            one_minus = _f32(1.0 - ti)
            out.append(_f32(_f32(a[i] * one_minus) + _f32(b[i] * ti)))
        return out
    if name == "clamp":
        x, lo, hi = args
        nx = len(x)
        out = []
        for i in range(nx):
            v = x[i]
            l = lo[0] if len(lo) == 1 else lo[i]
            h = hi[0] if len(hi) == 1 else hi[i]
            out.append(l if v < l else (h if v > h else v))
        return out
    if name == "smoothstep":
        e0, e1, x = args
        nx = len(x)
        out = []
        for i in range(nx):
            a = e0[0] if len(e0) == 1 else e0[i]
            b = e1[0] if len(e1) == 1 else e1[i]
            v = x[i]
            d = _f32(b - a)
            if _f32_abs(d) < _f32(1e-12):
                t = 1.0 if v >= a else 0.0
            else:
                t = _f32_div(_f32(v - a), d)
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
            t2 = _f32(t * t)
            three_minus = _f32(_f32(3.0) - _f32(_f32(2.0) * t))
            out.append(_f32(t2 * three_minus))
        return out
    if name == "length":
        a = args[0]
        if len(a) == 1:
            return [_f32_abs(a[0])]
        s = _f32(0.0)
        for x in a:
            s = _f32(s + _f32(x * x))
        return [_mf1("sqrtf", s)]
    if name == "distance":
        a, b = args
        if len(a) == 1:
            return [_f32_abs(_f32(a[0] - b[0]))]
        s = _f32(0.0)
        for x, y in zip(a, b):
            dd = _f32(x - y)
            s = _f32(s + _f32(dd * dd))
        return [_mf1("sqrtf", s)]
    if name == "dot":
        a, b = args
        s = _f32(0.0)
        for x, y in zip(a, b):
            s = _f32(s + _f32(x * y))
        return [s]
    if name == "normalize":
        a = args[0]
        if len(a) == 1:
            return [1.0 if a[0] > 0.0 else (-1.0 if a[0] < 0.0 else 0.0)]
        s = _f32(0.0)
        for x in a:
            s = _f32(s + _f32(x * x))
        ln = _mf1("sqrtf", s)
        if ln > 0.0:
            return [_f32(x / ln) for x in a]
        return [0.0] * len(a)
    raise SkslError(f"unknown builtin {name}")


class _ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class SkslInterpreter:
    """Reference AST interpreter. `run(coord, uniforms, w, h, time, frame)`."""

    def __init__(self, program):
        if not hasattr(program, "uniform_defaults"):
            _finalize_program(program)
        self.prog = program
        self.declared_uniforms = {u.name: TYPE_SIZES[u.type] for u in program.uniforms}
        self.uniform_defaults = dict(getattr(program, "uniform_defaults", {}))
        self.functions = dict(getattr(program, "functions", {}))
        self._call_depth = 0
        self._cur_ret_type = program.ret_type

    def _get_uniform(self, name, ctx):
        uniforms = ctx["uniforms"]
        declared_w = self.declared_uniforms.get(name)
        # 1) explicitly supplied by caller
        if name in uniforms:
            v = uniforms[name]
            if isinstance(v, (int, float)):
                v = [_f32(v)]
            else:
                v = [_f32(x) for x in v]
            w = declared_w if declared_w is not None else (
                IMPLICIT_UNIFORMS[name] if name in IMPLICIT_UNIFORMS else len(v))
            if len(v) == 1 and w > 1:
                v = v * w
            if len(v) != w:
                raise SkslError(f"uniform '{name}' expects {w} component(s), got {len(v)}")
            return v
        # 2) implicit built-in uniforms (also mapped for explicit declarations)
        if name == "iResolution":
            return [_f32(ctx["w"]), _f32(ctx["h"])]
        if name == "iTime":
            return [_f32(ctx["time"])]
        if name == "iFrame":
            return [_f32(ctx["frame"])]
        # 3) declared default initializer
        if name in self.uniform_defaults:
            return list(self.uniform_defaults[name])
        # 4) declared uniform with no default -> zeros
        if declared_w is not None:
            return [0.0] * declared_w
        raise SkslError(f"undefined variable '{name}'", ctx.get("line"), ctx.get("col"))

    def _call_user(self, name, arg_nodes, env, ctx, call_node):
        """Call a user-defined helper: fresh scope, value args, depth <= 24."""
        fdef = self.functions[name]
        if self._call_depth >= 24:
            raise SkslError(
                f"SkSL call depth limit (24) exceeded calling '{name}' "
                f"(recursive or runaway function calls)",
                call_node.line, call_node.col)
        if len(arg_nodes) != len(fdef.params):
            raise SkslError(
                f"function '{name}' expects {len(fdef.params)} argument(s), got {len(arg_nodes)}",
                call_node.line, call_node.col)
        # evaluate arguments in the caller's scope, pass by value copy
        args = [self.eval_expr(a, env, ctx) for a in arg_nodes]
        fn_env = [{}]
        for (ptype, pname, pline, pcol), val in zip(fdef.params, args):
            pw = TYPE_SIZES[ptype]
            if len(val) != pw:
                if len(val) == 1:
                    val = val * pw
                else:
                    raise SkslError(
                        f"argument '{pname}' of '{name}' expects {ptype} (width {pw}), got vec{len(val)}",
                        call_node.line, call_node.col)
            fn_env[0][pname] = [float(v) for v in val]
        self._call_depth += 1
        old_ret = self._cur_ret_type
        self._cur_ret_type = fdef.ret_type
        ret_val = None
        returned = False
        try:
            try:
                self.exec_stmt(fdef.body, fn_env, ctx)
            except _ReturnSignal as r:
                returned = True
                ret_val = r.value
        finally:
            self._call_depth -= 1
            self._cur_ret_type = old_ret
        if fdef.ret_type == "void":
            if ret_val is not None:
                raise SkslError(f"void function '{name}' returned a value",
                                call_node.line, call_node.col)
            return None
        if not returned or ret_val is None:
            raise SkslError(f"non-void function '{name}' finished without returning a value",
                            fdef.line, fdef.col)
        rw = TYPE_SIZES[fdef.ret_type]
        if len(ret_val) == 1 and rw > 1:
            ret_val = ret_val * rw
        if len(ret_val) != rw:
            raise SkslError(f"function '{name}' return width {len(ret_val)} != {rw}",
                            call_node.line, call_node.col)
        return ret_val

    def _lookup(self, name, env, ctx):
        for scope in reversed(env):
            if name in scope:
                return scope[name]
        return self._get_uniform(name, ctx)

    def _set(self, name, val, env, ctx):
        for scope in reversed(env):
            if name in scope:
                scope[name] = val
                return
        for ee in env:
            if name in ee:
                raise SkslError(f"cannot assign to loop variable '{name}'")
        raise SkslError(f"cannot assign to '{name}' (not a local variable)")

    def eval_expr(self, e, env, ctx):
        k = e.kind
        if k == "num":
            return [_f32(e.val)]
        if k == "var":
            return list(self._lookup(e.name, env, ctx))
        if k == "swz":
            base = self.eval_expr(e.base, env, ctx)
            if len(base) < 2:
                raise SkslError("cannot swizzle a scalar", e.line, e.col)
            out = []
            for ch in e.chars:
                idx = SWIZZLE_MAP[ch]
                if idx >= len(base):
                    raise SkslError(f"swizzle '.{e.chars}' out of range for width {len(base)}", e.line, e.col)
                out.append(base[idx])
            return out
        if k == "index":
            base = self.eval_expr(e.base, env, ctx)
            idx = self.eval_expr(e.idx, env, ctx)
            if len(idx) != 1:
                raise SkslError("index must be scalar", e.line, e.col)
            ii = int(idx[0])
            if ii < 0 or ii >= len(base):
                raise SkslError(f"index {ii} out of range for width {len(base)}", e.line, e.col)
            return [base[ii]]
        if k == "un":
            x = self.eval_expr(e.x, env, ctx)
            if e.op == "-":
                return [_f32(-v) for v in x]
            if e.op == "+":
                return x
            if e.op == "!":
                if len(x) != 1:
                    raise SkslError("'!' requires a scalar operand", e.line, e.col)
                return [1.0 if x[0] == 0.0 else 0.0]
        if k == "bin":
            op = e.op
            a = self.eval_expr(e.l, env, ctx)
            if op in ("&&", "||"):
                if len(a) != 1:
                    raise SkslError(f"'{op}' requires scalar operands", e.line, e.col)
                if op == "&&" and a[0] == 0.0:
                    return [0.0]
                if op == "||" and a[0] != 0.0:
                    return [1.0]
                b = self.eval_expr(e.r, env, ctx)
                if len(b) != 1:
                    raise SkslError(f"'{op}' requires scalar operands", e.line, e.col)
                truth = (b[0] != 0.0)
                if op == "&&":
                    return [1.0 if truth else 0.0]
                return [1.0 if truth else 0.0]
            b = self.eval_expr(e.r, env, ctx)
            if op in ("+", "-", "*", "/", "%"):
                nr, aa, bb = _broadcast_pair(a, b, op)
                out = []
                for i in range(nr):
                    x, y = aa[i], bb[i]
                    if op == "+":
                        out.append(_f32(x + y))
                    elif op == "-":
                        out.append(_f32(x - y))
                    elif op == "*":
                        out.append(_f32(x * y))
                    elif op == "/":
                        out.append(_f32_div(x, y))
                    else:
                        out.append(_f32_mod(x, y))
                return out
            if op in ("<", "<=", ">", ">=", "==", "!="):
                if len(a) != 1 or len(b) != 1:
                    raise SkslError(f"comparison '{op}' requires scalar operands", e.line, e.col)
                x, y = a[0], b[0]
                if op == "<":
                    t = x < y
                elif op == "<=":
                    t = x <= y
                elif op == ">":
                    t = x > y
                elif op == ">=":
                    t = x >= y
                elif op == "==":
                    t = x == y
                else:
                    t = x != y
                return [1.0 if t else 0.0]
            raise SkslError(f"unknown binary operator {op}", e.line, e.col)
        if k == "tern":
            c = self.eval_expr(e.cond, env, ctx)
            if len(c) != 1:
                raise SkslError("ternary condition must be scalar", e.line, e.col)
            if c[0] != 0.0:
                return self.eval_expr(e.a, env, ctx)
            return self.eval_expr(e.b, env, ctx)
        if k == "assign":
            # locate target variable in local env
            scope_ref = None
            for scope in reversed(env):
                if e.name in scope:
                    scope_ref = scope
                    break
            if scope_ref is None:
                raise SkslError(f"cannot assign to non-local '{e.name}'", e.line, e.col)
            cur = scope_ref[e.name]
            target_w = len(cur)
            val = self.eval_expr(e.value, env, ctx)
            if e.swz is not None:
                idx = SWIZZLE_MAP[e.swz]
                if target_w < 2 or idx >= target_w:
                    raise SkslError(f"swizzle '.{e.swz}' out of range for width {target_w}",
                                    e.line, e.col)
                if len(val) != 1:
                    raise SkslError("swizzle assignment requires a scalar value", e.line, e.col)
                newv = list(cur)
                if e.op == "=":
                    newv[idx] = val[0]
                elif e.op == "+=":
                    newv[idx] = _f32(cur[idx] + val[0])
                elif e.op == "-=":
                    newv[idx] = _f32(cur[idx] - val[0])
                elif e.op == "*=":
                    newv[idx] = _f32(cur[idx] * val[0])
                else:
                    newv[idx] = _f32_div(cur[idx], val[0])
                scope_ref[e.name] = newv
                return [val[0]]
            if e.op == "=":
                if len(val) != target_w:
                    if len(val) == 1:
                        val = val * target_w
                    else:
                        raise SkslError(f"cannot assign vec{len(val)} to vec{target_w}", e.line, e.col)
                newv = val
            else:
                if len(val) == 1:
                    val = val * target_w
                if len(val) != target_w:
                    raise SkslError(f"width mismatch in '{e.op}'", e.line, e.col)
                if e.op == "+=":
                    newv = [_f32(cur[i] + val[i]) for i in range(target_w)]
                elif e.op == "-=":
                    newv = [_f32(cur[i] - val[i]) for i in range(target_w)]
                elif e.op == "*=":
                    newv = [_f32(cur[i] * val[i]) for i in range(target_w)]
                else:
                    newv = [_f32_div(cur[i], val[i]) for i in range(target_w)]
            scope_ref[e.name] = newv
            return newv
        if k == "post":
            cur = self._lookup(e.name, env, ctx)
            delta = 1.0 if e.op == "++" else -1.0
            newv = [_f32(v + delta) for v in cur]
            self._set(e.name, newv, env, ctx)
            return newv
        if k == "call":
            name = e.name
            if name in self.functions:
                fdef = self.functions[name]
                if fdef.ret_type == "void":
                    raise SkslError(f"void function '{name}' cannot be used as a value",
                                    e.line, e.col)
                return self._call_user(name, e.args, env, ctx, e)
            if name in TYPE_SIZES:
                target = TYPE_SIZES[name]
                args = [self.eval_expr(a, env, ctx) for a in e.args]
                if name in SCALAR_CASTS:
                    if len(args) != 1:
                        raise SkslError(f"cast '{name}' expects 1 argument", e.line, e.col)
                    if len(args[0]) != 1:
                        raise SkslError(f"cannot cast vec{len(args[0])} to '{name}'", e.line, e.col)
                    x = args[0][0]
                    if name == "bool":
                        return [1.0 if x != 0.0 else 0.0]
                    if name == "int":
                        return [_f32_trunc(x)]
                    return [x]
                ctor_validate(target, [len(a) for a in args])
                if len(args) == 1:
                    a = args[0]
                    if len(a) == 1:
                        return a * target
                    if len(a) >= target:
                        return a[:target]
                    if len(a) + 1 == target:
                        return a + [1.0]
                flat = []
                for a in args:
                    flat.extend(a)
                if len(flat) != target:
                    raise SkslError(f"constructor expects {target} components, got {len(flat)}", e.line, e.col)
                return flat
            if name == "atan":
                args = [self.eval_expr(a, env, ctx) for a in e.args]
                if len(args) == 1:
                    return _apply_lanewise_unary("atan", args[0])
                return _apply_builtin("atan", args)
            if name in BUILTIN_ID:
                args = [self.eval_expr(a, env, ctx) for a in e.args]
                return _apply_builtin(name, args)
            raise SkslError(f"unknown function '{name}'", e.line, e.col)
        raise SkslError(f"cannot evaluate node {k}", e.line, e.col)

    def exec_stmt(self, s, env, ctx):
        k = s.kind
        if k == "block":
            env.append({})
            try:
                for st in s.stmts:
                    self.exec_stmt(st, env, ctx)
            finally:
                env.pop()
            return
        if k == "vardecl":
            w = TYPE_SIZES[s.type]
            for name, init, line, col in s.items:
                if name in env[-1]:
                    raise SkslError(f"redeclaration of '{name}'", line, col)
                if init is None:
                    val = [0.0] * w
                else:
                    val = self.eval_expr(init, env, ctx)
                    if len(val) != w:
                        if len(val) == 1:
                            val = val * w
                        else:
                            raise SkslError(f"cannot initialize {s.type} with vec{len(val)}", line, col)
                env[-1][name] = list(val)
            return
        if k == "exprstmt":
            e = s.expr
            if e.kind == "call" and e.name in self.functions and \
                    self.functions[e.name].ret_type == "void":
                self._call_user(e.name, e.args, env, ctx, e)
            else:
                self.eval_expr(e, env, ctx)
            return
        if k == "return":
            cur_type = self._cur_ret_type
            if s.expr is None:
                if cur_type != "void":
                    raise SkslError("return without a value in a non-void function",
                                    s.line, s.col)
                raise _ReturnSignal(None)
            if cur_type == "void":
                raise SkslError("void function cannot return a value", s.line, s.col)
            val = self.eval_expr(s.expr, env, ctx)
            rw = TYPE_SIZES[cur_type]
            if len(val) == 1 and rw > 1:
                val = val * rw
            if len(val) != rw:
                raise SkslError(f"return type expects vec{rw}, got vec{len(val)}", s.line, s.col)
            raise _ReturnSignal(val)
        if k == "if":
            c = self.eval_expr(s.cond, env, ctx)
            if len(c) != 1:
                raise SkslError("if condition must be scalar", s.line, s.col)
            if c[0] != 0.0:
                self.exec_stmt(s.then, env, ctx)
            elif s.els is not None:
                self.exec_stmt(s.els, env, ctx)
            return
        if k == "while":
            iters = 0
            while True:
                iters += 1
                if iters > 4096:
                    raise SkslError("while loop exceeded 4096 iterations", s.line, s.col)
                c = self.eval_expr(s.cond, env, ctx)
                if len(c) != 1:
                    raise SkslError("while condition must be scalar", s.line, s.col)
                if c[0] == 0.0:
                    break
                env.append({})
                try:
                    self.exec_stmt(s.body, env, ctx)
                finally:
                    env.pop()
            return
        if k == "for":
            if not isinstance(s.init, Node) or s.init.kind != "vardecl":
                raise SkslError("only 'for (int i = ...; ...; ...)' is supported", s.line, s.col)
            env.append({})
            try:
                self.exec_stmt(s.init, env, ctx)
                iters = 0
                while True:
                    iters += 1
                    if iters > 4096:
                        raise SkslError("for loop exceeded 4096 iterations", s.line, s.col)
                    if s.cond is not None:
                        c = self.eval_expr(s.cond, env, ctx)
                        if len(c) != 1:
                            raise SkslError("for condition must be scalar", s.line, s.col)
                        if c[0] == 0.0:
                            break
                    env.append({})
                    try:
                        self.exec_stmt(s.body, env, ctx)
                    finally:
                        env.pop()
                    if s.update is not None:
                        self.eval_expr(s.update, env, ctx)
            finally:
                env.pop()
            return
        if k == "break":
            raise SkslError("break is not supported", s.line, s.col)
        if k == "continue":
            raise SkslError("continue is not supported", s.line, s.col)
        raise SkslError(f"unknown statement {k}", getattr(s, "line", None), getattr(s, "col", None))

    def run(self, coord, uniforms=None, w=1, h=1, time=0.0, frame=0.0):
        ctx = {
            "uniforms": uniforms or {},
            "w": w, "h": h, "time": time, "frame": frame,
        }
        env = [{}]
        # top-level block without extra scope: declare param in env[0]
        env[0][self.prog.param_name] = [_f32(coord[0]), _f32(coord[1])]
        self._call_depth = 0
        self._cur_ret_type = self.prog.ret_type
        try:
            for st in self.prog.body.stmts:
                self.exec_stmt(st, env, ctx)
        except _ReturnSignal as r:
            return r.value
        raise SkslError("main() did not return a value")


# ----------------------------------------------------------------------------
# Compiler AST -> bytecode
# ----------------------------------------------------------------------------

def _const_eval(expr, consts=None):
    """Evaluate a compile-time constant expression to a Python float."""
    k = expr.kind
    if k == "num":
        return float(expr.val)
    if k == "var":
        if consts and expr.name in consts:
            return float(consts[expr.name])
        raise SkslError(f"'{expr.name}' is not a compile-time constant", expr.line, expr.col)
    if k == "un":
        v = _const_eval(expr.x, consts)
        if expr.op == "-":
            return -v
        if expr.op == "+":
            return v
        if expr.op == "!":
            return 1.0 if v == 0.0 else 0.0
    if k == "bin":
        a = _const_eval(expr.l, consts)
        b = _const_eval(expr.r, consts)
        if expr.op == "+":
            return a + b
        if expr.op == "-":
            return a - b
        if expr.op == "*":
            return a * b
        if expr.op == "/":
            return a / b
        if expr.op == "%":
            return a - b * math.floor(a / b)
        if expr.op == "<":
            return 1.0 if a < b else 0.0
        if expr.op == "<=":
            return 1.0 if a <= b else 0.0
        if expr.op == ">":
            return 1.0 if a > b else 0.0
        if expr.op == ">=":
            return 1.0 if a >= b else 0.0
        if expr.op == "==":
            return 1.0 if a == b else 0.0
        if expr.op == "!=":
            return 1.0 if a != b else 0.0
    raise SkslError("expected a compile-time constant expression", expr.line, expr.col)


class CompiledShader:
    """Compiled SkSL program: bytecode, uniform table, ctypes VM wrappers."""

    def __init__(self, source, code, uniform_names, uniform_widths, ret_width, program,
                 uniform_defaults=None):
        self.source = source
        self.code = code                  # list of (op,a,b,n,f0,f1,f2,f3)
        self.uniform_names = uniform_names
        self.uniform_widths = uniform_widths
        self.uniform_defaults = dict(uniform_defaults or {})
        self.ret_width = ret_width
        self.program = program
        self.ncode = len(code)
        self.code_bytes = b"".join(
            struct.pack("<iiii4f", op, a, b, nn, float(f[0]), float(f[1]), float(f[2]), float(f[3]))
            for (op, a, b, nn, f) in code
        )

    def uniform_map(self, uniforms=None, w=1, h=1, time=0.0, frame=0.0):
        uniforms = uniforms or {}
        vals = {}
        for name in self.uniform_names:
            wdt = self.uniform_widths[name]
            if name in uniforms:
                v = uniforms[name]
            elif name == "iResolution":
                v = [float(w), float(h)]
            elif name == "iTime":
                v = [float(time)]
            elif name == "iFrame":
                v = [float(frame)]
            elif name in self.uniform_defaults:
                v = list(self.uniform_defaults[name])
            else:
                v = [0.0] * wdt
            if isinstance(v, (int, float)):
                v = [float(v)] * wdt
            else:
                v = [float(x) for x in v]
                if len(v) == 1 and wdt > 1:
                    v = v * wdt
                if len(v) != wdt:
                    raise SkslError(f"uniform '{name}' expects {wdt} component(s), got {len(v)}")
            vals[name] = v
        return vals

    def _uniform_bytes(self, uniforms=None, w=1, h=1, time=0.0, frame=0.0):
        vals = self.uniform_map(uniforms, w, h, time, frame)
        chunks = []
        for name in self.uniform_names:
            v = vals[name]
            arr = (v + [0.0, 0.0, 0.0, 0.0])[:4]
            chunks.append(struct.pack("<4fi", arr[0], arr[1], arr[2], arr[3], len(v)))
        return b"".join(chunks), len(self.uniform_names)

    def eval(self, coord, uniforms=None, w=1, h=1, time=0.0, frame=0.0):
        """Evaluate a single coord via the C VM; returns list[float] (raw lanes)."""
        lib = _lib()
        ub, nu = self._uniform_bytes(uniforms, w, h, time, frame)
        ubuf = ctypes.create_string_buffer(ub, max(1, len(ub)))
        cbuf = ctypes.create_string_buffer(self.code_bytes, len(self.code_bytes))
        out4 = (ctypes.c_float * 4)()
        out_n = ctypes.c_int(0)
        rc = lib.rr_sksl_eval_pixel(cbuf, self.ncode, ubuf, nu,
                                    ctypes.c_float(coord[0]), ctypes.c_float(coord[1]),
                                    out4, ctypes.byref(out_n))
        if rc != 0:
            raise SkslError(f"C VM evaluation failed (rc={rc})")
        return [float(out4[i]) for i in range(out_n.value)]

    def render_rgba(self, w, h, uniforms=None, time=0.0, frame=0.0, mat6=None):
        """Render full w*h RGBA8 image via C VM; returns bytes (w*h*4)."""
        lib = _lib()
        ub, nu = self._uniform_bytes(uniforms, w, h, time, frame)
        ubuf = ctypes.create_string_buffer(ub, max(1, len(ub)))
        cbuf = ctypes.create_string_buffer(self.code_bytes, len(self.code_bytes))
        out = ctypes.create_string_buffer(w * h * 4)
        if mat6 is not None:
            mat = (ctypes.c_float * 6)(*[float(x) for x in mat6])
            rc = lib.rr_sksl_render(cbuf, self.ncode, ubuf, nu, w, h, mat,
                                    ctypes.cast(out, ctypes.POINTER(ctypes.c_uint8)))
        else:
            rc = lib.rr_sksl_render(cbuf, self.ncode, ubuf, nu, w, h, None,
                                    ctypes.cast(out, ctypes.POINTER(ctypes.c_uint8)))
        if rc != 0:
            raise SkslError(f"C VM render failed (rc={rc})")
        return out.raw

    def disassemble(self):
        lines = []
        for pc, (op, a, b, nn, f) in enumerate(self.code):
            name = OP_NAMES.get(op, f"OP{op}")
            extra = ""
            if op == OP_CONST:
                extra = f"n={nn} f={[round(x, 5) for x in f[:nn]]}"
            elif op in (OP_JMP, OP_JMP_IF_FALSE):
                extra = f"-> {a}"
            elif op == OP_CALL:
                extra = f"{BI_NAMES.get(a, a)} argc={b} n={nn}"
            elif op == OP_CTOR:
                extra = f"vec{a} argc={b}"
            elif op == OP_SWIZZLE:
                ch = [(a >> (2 * k)) & 3 for k in range(nn)]
                extra = f"channels={ch}"
            elif op in (OP_LOAD, OP_STORE):
                extra = f"slot={a}"
            elif op == OP_UNIFORM:
                extra = f"idx={a}"
            lines.append(f"{pc:4d}: {name:14s} {extra}")
        return "\n".join(lines)


# ----------------------------------------------------------------------------
# Bytecode static verifier
# ----------------------------------------------------------------------------

def verify_bytecode(code, nuniforms):
    """Static stack-depth & operand-field verifier. Raises SkslError on any issue."""
    n = len(code)
    if n == 0:
        raise SkslError("bytecode is empty")
    depths = {}
    work = [(0, 0)]
    n_returns = 0
    while work:
        pc, d = work.pop()
        if pc < 0 or pc >= n:
            raise SkslError(f"invalid jump target pc={pc}")
        if pc in depths:
            if depths[pc] != d:
                raise SkslError(f"inconsistent stack depth at pc={pc}: {depths[pc]} vs {d}")
            continue
        depths[pc] = d
        op, a, b, nn, f = code[pc]
        if d < 0 or d > 64:
            raise SkslError(f"stack depth {d} out of range at pc={pc}")

        def need(k):
            if d < k:
                raise SkslError(f"stack underflow at pc={pc} (need {k}, have {d})")

        succs = []
        if op == OP_CONST:
            if nn < 1 or nn > 4:
                raise SkslError(f"CONST bad lane count {nn} at pc={pc}")
            succs.append((pc + 1, d + 1))
        elif op == OP_LOAD:
            if a < 0 or a >= 128:
                raise SkslError(f"LOAD bad slot {a} at pc={pc}")
            succs.append((pc + 1, d + 1))
        elif op == OP_STORE:
            if a < 0 or a >= 128:
                raise SkslError(f"STORE bad slot {a} at pc={pc}")
            need(1)
            succs.append((pc + 1, d - 1))
        elif op == OP_UNIFORM:
            if a < 0 or a >= nuniforms or a >= 256:
                raise SkslError(f"UNIFORM bad index {a} at pc={pc}")
            succs.append((pc + 1, d + 1))
        elif op == OP_COORD:
            succs.append((pc + 1, d + 1))
        elif op == OP_POP:
            need(1)
            succs.append((pc + 1, d - 1))
        elif op == OP_DUP:
            need(1)
            if d + 1 > 64:
                raise SkslError(f"stack overflow at pc={pc}")
            succs.append((pc + 1, d + 1))
        elif op in (OP_ADD, OP_SUB, OP_MUL, OP_DIV, OP_MOD):
            need(2)
            succs.append((pc + 1, d - 1))
        elif op in (OP_NEG, OP_NOT):
            need(1)
            succs.append((pc + 1, d))
        elif op in (OP_LT, OP_LE, OP_GT, OP_GE, OP_EQ, OP_NE, OP_AND, OP_OR):
            need(2)
            succs.append((pc + 1, d - 1))
        elif op == OP_JMP:
            if a < 0 or a >= n:
                raise SkslError(f"JMP bad target {a} at pc={pc}")
            succs.append((a, d))
        elif op == OP_JMP_IF_FALSE:
            if a < 0 or a >= n:
                raise SkslError(f"JMP_IF_FALSE bad target {a} at pc={pc}")
            need(1)
            succs.append((a, d - 1))
            if pc + 1 < n:
                succs.append((pc + 1, d - 1))
            else:
                raise SkslError(f"JMP_IF_FALSE falls off end at pc={pc}")
        elif op == OP_RETURN:
            need(1)
            n_returns += 1
        elif op == OP_SWIZZLE:
            if nn < 1 or nn > 4:
                raise SkslError(f"SWIZZLE bad lane count at pc={pc}")
            need(1)
            for k in range(nn):
                ch = (a >> (2 * k)) & 3
                if ch > 3:
                    raise SkslError(f"SWIZZLE bad channel at pc={pc}")
            succs.append((pc + 1, d))
        elif op == OP_CTOR:
            if a < 1 or a > 4 or b < 1 or b > 4:
                raise SkslError(f"CTOR bad fields at pc={pc}")
            need(b)
            succs.append((pc + 1, d - b + 1))
        elif op == OP_CALL:
            if a < 0 or a > 33 or b < 1 or b > 3:
                raise SkslError(f"CALL bad fields at pc={pc}")
            if nn < 1 or nn > 4:
                raise SkslError(f"CALL bad result width at pc={pc}")
            # validate argc against builtin
            argc_by_id = {0: 3, 1: 3, 2: 2, 3: 2, 4: 1, 5: 1, 6: 1, 7: 1, 8: 2, 9: 1,
                          10: 1, 11: 1, 12: 2, 13: 1, 14: 1, 15: 1, 16: 1, 17: 2, 18: 1,
                          19: 1, 20: 1, 21: 1, 22: 1, 23: 1, 24: 1, 25: 1, 26: 2, 27: 3,
                          28: 1, 29: 2, 30: 2, 31: 1, 32: 1, 33: 1}
            if b != argc_by_id.get(a):
                raise SkslError(f"CALL argc mismatch for builtin {a} at pc={pc}")
            need(b)
            succs.append((pc + 1, d - b + 1))
        else:
            raise SkslError(f"unknown opcode {op} at pc={pc}")
        for (spc, sd) in succs:
            if sd < 0 or sd > 64:
                raise SkslError(f"stack depth {sd} out of range at pc={spc}")
            work.append((spc, sd))
    if n_returns == 0:
        raise SkslError("program has no reachable return")
    return len(depths), max(depths.values())


class SkslCompiler:
    MAX_CALL_DEPTH = 32
    MAX_CODE_INSTR = 200000

    def __init__(self, prog):
        self.prog = prog
        self.code = []
        self.uniform_names = []
        self.uniform_widths = {}
        self.uniform_defaults = {}
        self.functions = dict(getattr(prog, "functions", {}))
        self.scopes = []
        self.next_slot = 1
        self.const_scopes = []
        self.max_slot = 0
        self.call_depth = 0
        self.fn_ctx_stack = []

    def emit(self, op, a=0, b=0, n=0, f=(0.0, 0.0, 0.0, 0.0)):
        if len(self.code) >= self.MAX_CODE_INSTR:
            raise SkslError(
                f"compiled bytecode exceeds {self.MAX_CODE_INSTR} instructions "
                f"(function inlining expansion budget exceeded)")
        self.code.append((op, a, b, n, tuple(f)))
        return len(self.code) - 1

    def error(self, e, msg):
        raise SkslError(msg, getattr(e, "line", None), getattr(e, "col", None))

    def add_uniform(self, name, width):
        if name in self.uniform_widths:
            return
        self.uniform_widths[name] = width
        self.uniform_names.append(name)

    def lookup_var(self, name, e):
        # compile-time constants (unrolled loop vars)
        for cs in reversed(self.const_scopes):
            if name in cs:
                return ("const", float(cs[name]), 1)
        for sc in reversed(self.scopes):
            if name in sc:
                slot, w = sc[name]
                return ("local", slot, w)
        if name in self.uniform_widths:
            return ("uniform", self.uniform_names.index(name), self.uniform_widths[name])
        if name in IMPLICIT_UNIFORMS:
            self.add_uniform(name, IMPLICIT_UNIFORMS[name])
            return ("uniform", self.uniform_names.index(name), IMPLICIT_UNIFORMS[name])
        self.error(e, f"undefined variable '{name}'")

    def new_slot(self, width, e=None):
        slot = self.next_slot
        self.next_slot += 1
        if self.next_slot > 120:
            raise SkslError("too many local variables (function-inlining slot budget exceeded)",
                            getattr(e, "line", None), getattr(e, "col", None))
        self.max_slot = max(self.max_slot, slot)
        return slot

    def alloc_slot(self, name, width, e):
        # shadowing in nested block is allowed; same-scope redeclaration not
        if self.scopes and name in self.scopes[-1]:
            self.error(e, f"redeclaration of '{name}'")
        slot = self.new_slot(width, e)
        self.scopes[-1][name] = (slot, width)
        return slot

    def compile_user_call(self, name, arg_exprs, call_node):
        """Option A: inline the callee AST at the call site with fresh local slots.

        Existing 28-opcode C VM is unchanged:
          - arguments are evaluated onto the stack, then stored (reversed) into
            fresh parameter slots;
          - non-void functions allocate a fresh `retval` slot initialized to 0;
          - `return expr` compiles to `expr -> STORE retval; JMP end`;
            `return;` (void) compiles to `JMP end`;
          - all exit jumps are patched to the instruction after the inlined body;
          - non-void call site loads `retval`; void call site pushes nothing.
        Compile-time budgets: call depth <= 32, emitted instructions <= 200000,
        locals/slots <= 120; recursion is rejected statically in parse_sksl.
        """
        fdef = self.functions[name]
        if self.call_depth >= self.MAX_CALL_DEPTH:
            self.error(call_node,
                       f"function inlining depth limit ({self.MAX_CALL_DEPTH}) exceeded "
                       f"calling '{name}'")
        if len(arg_exprs) != len(fdef.params):
            self.error(call_node,
                       f"function '{name}' expects {len(fdef.params)} argument(s), got {len(arg_exprs)}")
        # evaluate args left-to-right in caller context (values end up on stack)
        arg_w = [self.compile_expr(a) for a in arg_exprs]
        # validate param widths & allocate fresh parameter slots
        param_info = []
        new_scope = {}
        for (ptype, pname, pline, pcol), aw in zip(fdef.params, arg_w):
            pw = TYPE_SIZES[ptype]
            if aw != pw and aw != 1:
                self.error(call_node,
                           f"argument '{pname}' of '{name}' expects {ptype} (width {pw}), got vec{aw}")
            slot = self.new_slot(pw, call_node)
            param_info.append((slot, pw, aw))
            new_scope[pname] = (slot, pw)
        ret_void = (fdef.ret_type == "void")
        ret_w = 0 if ret_void else TYPE_SIZES[fdef.ret_type]
        retval_slot = None
        if not ret_void:
            retval_slot = self.new_slot(ret_w, call_node)
        # store args from stack top (last arg) down into param slots
        for i in range(len(fdef.params) - 1, -1, -1):
            slot, pw, aw = param_info[i]
            if aw != pw:
                self.emit(OP_CTOR, a=pw, b=1, n=pw)  # broadcast scalar arg -> vector param
            self.emit(OP_STORE, a=slot)
        if not ret_void:
            self.emit(OP_CONST, n=ret_w, f=(0.0, 0.0, 0.0, 0.0))
            self.emit(OP_STORE, a=retval_slot)
        fctx = {"ret_type": fdef.ret_type, "ret_width": ret_w,
                "retval_slot": retval_slot, "patches": []}
        # isolate local namespace: helper sees only its params/locals + uniforms/builtins
        saved_scopes = self.scopes
        saved_consts = self.const_scopes
        self.scopes = [new_scope]
        self.const_scopes = []
        self.fn_ctx_stack.append(fctx)
        self.call_depth += 1
        try:
            self.compile_stmt(fdef.body)
        finally:
            self.call_depth -= 1
            self.fn_ctx_stack.pop()
            self.scopes = saved_scopes
            self.const_scopes = saved_consts
        end_pc = len(self.code)
        for j in fctx["patches"]:
            self.patch(j, end_pc)
        if ret_void:
            return 0
        self.emit(OP_LOAD, a=retval_slot)
        return ret_w

    # -- expressions --------------------------------------------------------

    def compile_expr(self, e):
        k = e.kind
        if k == "num":
            self.emit(OP_CONST, n=1, f=(float(e.val), 0.0, 0.0, 0.0))
            return 1
        if k == "var":
            kind, a, w = self.lookup_var(e.name, e)
            if kind == "const":
                self.emit(OP_CONST, n=1, f=(a, 0.0, 0.0, 0.0))
            elif kind == "local":
                self.emit(OP_LOAD, a=a)
            else:
                self.emit(OP_UNIFORM, a=a)
            return w
        if k == "swz":
            bn = self.compile_expr(e.base)
            if bn < 2:
                self.error(e, "cannot swizzle a scalar")
            packed = 0
            for i, ch in enumerate(e.chars):
                idx = SWIZZLE_MAP[ch]
                if idx >= bn:
                    self.error(e, f"swizzle '.{e.chars}' out of range for width {bn}")
                packed |= idx << (2 * i)
            rn = len(e.chars)
            self.emit(OP_SWIZZLE, a=packed, n=rn)
            return rn
        if k == "index":
            bn = self.compile_expr(e.base)
            idx = _const_eval(e.idx, self._const_map())
            ii = int(idx)
            if ii < 0 or ii >= bn:
                self.error(e, f"index {ii} out of range for width {bn}")
            self.emit(OP_SWIZZLE, a=(ii & 3), n=1)
            return 1
        if k == "un":
            xw = self.compile_expr(e.x)
            if e.op == "-":
                self.emit(OP_NEG)
                return xw
            if e.op == "+":
                return xw
            if e.op == "!":
                if xw != 1:
                    self.error(e, "'!' requires a scalar operand")
                self.emit(OP_NOT)
                return 1
            self.error(e, f"unknown unary operator {e.op}")
        if k == "bin":
            op = e.op
            lw = self.compile_expr(e.l)
            if op in ("&&", "||"):
                if lw != 1:
                    self.error(e, f"'{op}' requires scalar operands")
                rw = self.compile_expr(e.r)
                if rw != 1:
                    self.error(e, f"'{op}' requires scalar operands")
                self.emit(OP_AND if op == "&&" else OP_OR)
                return 1
            rw = self.compile_expr(e.r)
            if op in ("+", "-", "*", "/", "%"):
                try:
                    res = _check_compat(lw, rw, op)
                except SkslError as ex:
                    self.error(e, ex.msg)
                opmap = {"+": OP_ADD, "-": OP_SUB, "*": OP_MUL, "/": OP_DIV, "%": OP_MOD}
                self.emit(opmap[op])
                return res
            if op in ("<", "<=", ">", ">=", "==", "!="):
                if lw != 1 or rw != 1:
                    self.error(e, f"comparison '{op}' requires scalar operands")
                opmap = {"<": OP_LT, "<=": OP_LE, ">": OP_GT, ">=": OP_GE, "==": OP_EQ, "!=": OP_NE}
                self.emit(opmap[op])
                return 1
            self.error(e, f"unknown binary operator {op}")
        if k == "tern":
            cw = self.compile_expr(e.cond)
            if cw != 1:
                self.error(e, "ternary condition must be scalar")
            jf = self.emit(OP_JMP_IF_FALSE, a=0)
            aw = self.compile_expr(e.a)
            jend = self.emit(OP_JMP, a=0)
            self.code[jf] = (self.code[jf][0], len(self.code), 0, 0, self.code[jf][4])
            bw = self.compile_expr(e.b)
            self.code[jend] = (self.code[jend][0], len(self.code), 0, 0, self.code[jend][4])
            if aw != bw:
                self.error(e, f"ternary branches have different types (vec{aw} vs vec{bw})")
            return aw
        if k == "assign":
            # find local target slot
            target = None
            for sc in reversed(self.scopes):
                if e.name in sc:
                    target = sc[e.name]
                    break
            if target is None:
                for cs in self.const_scopes:
                    if e.name in cs:
                        self.error(e, f"cannot assign to loop variable '{e.name}'")
                self.error(e, f"cannot assign to non-local '{e.name}'")
            slot, tw = target
            if e.swz is not None:
                idx = SWIZZLE_MAP[e.swz]
                if tw < 2 or idx >= tw:
                    self.error(e, f"swizzle '.{e.swz}' out of range for width {tw}")
                tmp_v = self.alloc_slot(f"__swz_v{self.next_slot}", 1, e)
                tmp_n = self.alloc_slot(f"__swz_n{self.next_slot}", 1, e)
                vw = self.compile_expr(e.value)
                if vw != 1:
                    self.error(e, "swizzle assignment requires a scalar value")
                self.emit(OP_STORE, a=tmp_v)
                if e.op == "=":
                    self.emit(OP_LOAD, a=tmp_v)
                elif e.op in ("+=", "-=", "*=", "/="):
                    self.emit(OP_LOAD, a=slot)
                    self.emit(OP_SWIZZLE, a=idx, n=1)
                    self.emit(OP_LOAD, a=tmp_v)
                    opmap_s = {"+=": OP_ADD, "-=": OP_SUB, "*=": OP_MUL, "/=": OP_DIV}
                    self.emit(opmap_s[e.op])
                else:
                    self.error(e, f"unknown assignment operator {e.op}")
                self.emit(OP_STORE, a=tmp_n)
                for kk in range(tw):
                    if kk == idx:
                        self.emit(OP_LOAD, a=tmp_n)
                    else:
                        self.emit(OP_LOAD, a=slot)
                        self.emit(OP_SWIZZLE, a=kk, n=1)
                self.emit(OP_CTOR, a=tw, b=tw, n=tw)
                self.emit(OP_DUP)
                self.emit(OP_STORE, a=slot)
                self.emit(OP_POP)
                self.emit(OP_LOAD, a=tmp_n)
                return 1
            if e.op == "=":
                vw = self.compile_expr(e.value)
                if vw != tw:
                    if vw == 1:
                        self.emit(OP_CTOR, a=tw, b=1, n=tw)
                    else:
                        self.error(e, f"cannot assign vec{vw} to vec{tw}")
                self.emit(OP_DUP)
                self.emit(OP_STORE, a=slot)
                return tw
            if e.op in ("+=", "-=", "*=", "/="):
                self.emit(OP_LOAD, a=slot)
                vw = self.compile_expr(e.value)
                try:
                    res = _check_compat(tw, vw, e.op)
                except SkslError as ex:
                    self.error(e, ex.msg)
                if res != tw:
                    self.error(e, f"'{e.op}' result width {res} does not match target width {tw}")
                opmap = {"+=": OP_ADD, "-=": OP_SUB, "*=": OP_MUL, "/=": OP_DIV}
                self.emit(opmap[e.op])
                self.emit(OP_DUP)
                self.emit(OP_STORE, a=slot)
                return tw
            self.error(e, f"unknown assignment operator {e.op}")
        if k == "post":
            target = None
            for sc in reversed(self.scopes):
                if e.name in sc:
                    target = sc[e.name]
                    break
            if target is None:
                for cs in self.const_scopes:
                    if e.name in cs:
                        self.error(e, f"cannot assign to loop variable '{e.name}'")
                self.error(e, f"cannot assign to non-local '{e.name}'")
            slot, tw = target
            self.emit(OP_LOAD, a=slot)
            self.emit(OP_CONST, n=1, f=(1.0, 0.0, 0.0, 0.0))
            self.emit(OP_ADD if e.op == "++" else OP_SUB)
            self.emit(OP_DUP)
            self.emit(OP_STORE, a=slot)
            return tw
        if k == "call":
            name = e.name
            if name in self.functions:
                fdef = self.functions[name]
                if fdef.ret_type == "void":
                    self.error(e, f"void function '{name}' cannot be used as a value")
                return self.compile_user_call(name, e.args, e)
            if name in TYPE_SIZES:
                target_w = TYPE_SIZES[name]
                arg_w = [self.compile_expr(a) for a in e.args]
                if name in SCALAR_CASTS:
                    if len(arg_w) != 1:
                        self.error(e, f"cast '{name}' expects 1 argument")
                    if arg_w[0] != 1:
                        self.error(e, f"cannot cast vec{arg_w[0]} to '{name}'")
                    if name == "bool":
                        self.emit(OP_CONST, n=1, f=(0.0, 0.0, 0.0, 0.0))
                        self.emit(OP_NE)
                    elif name == "int":
                        self.emit(OP_CALL, a=BI_TRUNC, b=1, n=1)
                    return 1
                try:
                    ctor_validate(target_w, arg_w)
                except SkslError as ex:
                    self.error(e, ex.msg)
                self.emit(OP_CTOR, a=target_w, b=len(arg_w), n=target_w)
                return target_w
            if name == "atan":
                if len(e.args) == 1:
                    aw = self.compile_expr(e.args[0])
                    self.emit(OP_CALL, a=BI_ATAN, b=1, n=aw)
                    return aw
                if len(e.args) == 2:
                    a0 = self.compile_expr(e.args[0])
                    a1 = self.compile_expr(e.args[1])
                    try:
                        res = _check_compat(a0, a1, "atan")
                    except SkslError as ex:
                        self.error(e, ex.msg)
                    self.emit(OP_CALL, a=BI_ATAN2, b=2, n=res)
                    return res
                self.error(e, f"atan expects 1 or 2 arguments, got {len(e.args)}")
            if name in BUILTIN_ID:
                exp = BUILTIN_ARGC[name]
                if len(e.args) != exp:
                    self.error(e, f"builtin '{name}' expects {exp} argument(s), got {len(e.args)}")
                arg_w = [self.compile_expr(a) for a in e.args]
                try:
                    res = builtin_result_width(name, arg_w)
                except SkslError as ex:
                    self.error(e, ex.msg)
                if res < 1 or res > 4:
                    self.error(e, "invalid builtin result width")
                self.emit(OP_CALL, a=BUILTIN_ID[name], b=exp, n=res)
                return res
            self.error(e, f"unknown function '{name}'")
        self.error(e, f"cannot compile expression node {k}")

    def _const_map(self):
        merged = {}
        for cs in self.const_scopes:
            merged.update(cs)
        return merged

    # -- statements ---------------------------------------------------------

    def compile_stmt(self, s):
        k = s.kind
        if k == "block":
            self.scopes.append({})
            try:
                for st in s.stmts:
                    self.compile_stmt(st)
            finally:
                self.scopes.pop()
            return
        if k == "vardecl":
            w = TYPE_SIZES[s.type]
            for name, init, line, col in s.items:
                slot = self.alloc_slot(name, w, s)
                if init is None:
                    self.emit(OP_CONST, n=w, f=(0.0, 0.0, 0.0, 0.0))
                else:
                    nw = self.compile_expr(init)
                    if nw != w:
                        if nw == 1:
                            self.emit(OP_CTOR, a=w, b=1, n=w)
                        else:
                            self.error(init, f"cannot initialize {s.type} with vec{nw}")
                self.emit(OP_STORE, a=slot)
            return
        if k == "exprstmt":
            e = s.expr
            if e.kind == "call" and e.name in self.functions and \
                    self.functions[e.name].ret_type == "void":
                self.compile_user_call(e.name, e.args, e)
                return
            self.compile_expr(e)
            self.emit(OP_POP)
            return
        if k == "return":
            if self.fn_ctx_stack:
                ctx = self.fn_ctx_stack[-1]
                if ctx["ret_type"] == "void":
                    if s.expr is not None:
                        self.error(s, "void function cannot return a value")
                    j = self.emit(OP_JMP, a=0)
                    ctx["patches"].append(j)
                    return
                rw = ctx["ret_width"]
                if s.expr is None:
                    self.error(s, "non-void function must return a value")
                ew = self.compile_expr(s.expr)
                if ew != rw:
                    if ew == 1:
                        self.emit(OP_CTOR, a=rw, b=1, n=rw)
                    else:
                        self.error(s, f"return type expects vec{rw}, got vec{ew}")
                self.emit(OP_STORE, a=ctx["retval_slot"])
                j = self.emit(OP_JMP, a=0)
                ctx["patches"].append(j)
                return
            rw = TYPE_SIZES[self.prog.ret_type]
            if s.expr is None:
                self.emit(OP_CONST, n=rw, f=(0.0, 0.0, 0.0, 0.0))
            else:
                ew = self.compile_expr(s.expr)
                if ew != rw:
                    if ew == 1:
                        self.emit(OP_CTOR, a=rw, b=1, n=rw)
                    else:
                        self.error(s, f"return type expects vec{rw}, got vec{ew}")
            self.emit(OP_RETURN)
            return
        if k == "if":
            cw = self.compile_expr(s.cond)
            if cw != 1:
                self.error(s, "if condition must be scalar")
            jf = self.emit(OP_JMP_IF_FALSE, a=0)
            self.compile_stmt(s.then)
            if s.els is not None:
                jend = self.emit(OP_JMP, a=0)
                self.patch(jf, len(self.code))
                self.compile_stmt(s.els)
                self.patch(jend, len(self.code))
            else:
                self.patch(jf, len(self.code))
            return
        if k == "for":
            self.compile_for(s)
            return
        if k == "while":
            self.compile_while(s)
            return
        if k == "break" or k == "continue":
            self.error(s, f"'{k}' is not supported")
        self.error(s, f"unknown statement {k}")

    def compile_while(self, s):
        """Dynamic while loop bounded to 4096 iterations via a hidden counter slot.

        Uses only existing VM opcodes (LOAD/CONST/LT/ADD/STORE/JMP/JMP_IF_FALSE),
        matching the AST interpreter's iteration cap for parity.
        """
        iter_slot = self.new_slot(1, s)
        self.emit(OP_CONST, n=1, f=(0.0, 0.0, 0.0, 0.0))
        self.emit(OP_STORE, a=iter_slot)
        loop_start = len(self.code)
        self.emit(OP_LOAD, a=iter_slot)
        self.emit(OP_CONST, n=1, f=(4096.0, 0.0, 0.0, 0.0))
        self.emit(OP_LT)
        jguard = self.emit(OP_JMP_IF_FALSE, a=0)
        cw = self.compile_expr(s.cond)
        if cw != 1:
            self.error(s, "while condition must be scalar")
        jcond = self.emit(OP_JMP_IF_FALSE, a=0)
        self.scopes.append({})
        try:
            self.compile_stmt(s.body)
        finally:
            self.scopes.pop()
        self.emit(OP_LOAD, a=iter_slot)
        self.emit(OP_CONST, n=1, f=(1.0, 0.0, 0.0, 0.0))
        self.emit(OP_ADD)
        self.emit(OP_STORE, a=iter_slot)
        self.emit(OP_JMP, a=loop_start)
        end_pc = len(self.code)
        self.patch(jguard, end_pc)
        self.patch(jcond, end_pc)

    def patch(self, idx, target):
        op, a, b, n, f = self.code[idx]
        self.code[idx] = (op, target, b, n, f)

    def compile_for(self, s):
        init = s.init
        if not isinstance(init, Node) or init.kind != "vardecl" or len(init.items) != 1:
            self.error(s, "only 'for (int i = <const>; i < <const>; i++)' is supported")
        typ = init.type
        if typ not in ("int", "float", "half"):
            self.error(s, "for loop variable must be int/float/half")
        vname, vinit, vline, vcol = init.items[0]
        if vinit is None:
            self.error(s, "for loop variable must be initialized to a constant")
        try:
            start = _const_eval(vinit)
        except SkslError as ex:
            self.error(s, f"for loop bounds must be compile-time constants ({ex.msg})")
        if s.cond is None:
            self.error(s, "for loop requires a constant-bound condition")
        cond = s.cond
        if cond.kind != "bin" or cond.op not in ("<", "<=", ">", ">="):
            self.error(s, "for loop condition must be a comparison like 'i < 8'")
        if cond.l.kind == "var" and cond.l.name == vname:
            cmp_op = cond.op
            rhs = cond.r
        elif cond.r.kind == "var" and cond.r.name == vname:
            cmp_op = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}[cond.op]
            rhs = cond.l
        else:
            self.error(s, "for loop condition must compare the loop variable to a constant")
        # allow condition constant expression referencing outer const loop vars
        try:
            limit = _const_eval(rhs, self._const_map())
        except SkslError as ex:
            self.error(s, f"for loop limit must be a compile-time constant ({ex.msg})")
        # update
        upd = s.update
        step = None
        if upd is not None:
            if upd.kind == "post" and upd.name == vname:
                step = 1.0 if upd.op == "++" else -1.0
            elif upd.kind == "assign" and upd.name == vname:
                if upd.op == "+=":
                    step = _const_eval(upd.value, self._const_map())
                elif upd.op == "-=":
                    step = -_const_eval(upd.value, self._const_map())
                else:
                    self.error(s, "for loop update must be 'i++', 'i--', 'i += k' or 'i -= k'")
            else:
                self.error(s, "for loop update must be 'i++', 'i--', 'i += k' or 'i -= k'")
        else:
            step = 1.0
        if step == 0.0:
            self.error(s, "for loop step cannot be zero")
        # enumerate iterations
        values = []
        v = start
        def cond_ok(val):
            if cmp_op == "<":
                return val < limit
            if cmp_op == "<=":
                return val <= limit
            if cmp_op == ">":
                return val > limit
            return val >= limit
        guard = 0
        while cond_ok(v):
            values.append(v)
            v += step
            guard += 1
            if guard > 64:
                self.error(s, "for loop exceeds 64 iterations (compile-time unrolling limit)")
        for val in values:
            self.const_scopes.append({vname: val})
            self.scopes.append({})
            try:
                self.compile_stmt(s.body)
            finally:
                self.scopes.pop()
                self.const_scopes.pop()
        return

    def compile(self):
        prog = self.prog
        if not hasattr(prog, "uniform_defaults"):
            _finalize_program(prog)
        _check_recursion(prog)
        # uniforms declared in source (in declaration order)
        for u in prog.uniforms:
            if u.name in self.uniform_widths:
                raise SkslError(f"duplicate uniform '{u.name}'", u.line, u.col)
            self.add_uniform(u.name, TYPE_SIZES[u.type])
            if u.name in prog.uniform_defaults:
                dv = list(prog.uniform_defaults[u.name])
                if len(dv) != TYPE_SIZES[u.type]:
                    raise SkslError(f"uniform '{u.name}' default width mismatch",
                                    u.line, u.col)
                self.uniform_defaults[u.name] = dv
        rw = TYPE_SIZES[prog.ret_type]
        self.ret_width = rw
        # root scope + parameter
        self.scopes = [{prog.param_name: (0, 2)}]
        self.emit(OP_COORD)
        self.emit(OP_STORE, a=0)
        # compile body statements directly (avoid extra scope? extra block scope ok)
        for st in prog.body.stmts:
            self.compile_stmt(st)
        # implicit return zeros if control falls off
        self.emit(OP_CONST, n=rw, f=(0.0, 0.0, 0.0, 0.0))
        self.emit(OP_RETURN)
        verify_bytecode(self.code, len(self.uniform_names))
        return CompiledShader(prog.source, self.code, list(self.uniform_names),
                              dict(self.uniform_widths), rw, prog,
                              uniform_defaults=dict(self.uniform_defaults))


def compile_sksl(src_or_prog):
    if isinstance(src_or_prog, Program):
        prog = src_or_prog
        if not hasattr(prog, "uniform_defaults"):
            _finalize_program(prog)
    else:
        prog = parse_sksl(src_or_prog)
    comp = SkslCompiler(prog)
    return comp.compile()


# ----------------------------------------------------------------------------
# ctypes binding to build/librr_skia.so
# ----------------------------------------------------------------------------

_LIB = None


def _lib():
    global _LIB
    if _LIB is not None:
        return _LIB
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "build", "librr_skia.so"),
        os.path.join(here, "build", "librr_skia.dylib"),
    ]
    path = None
    for c in candidates:
        if os.path.exists(c):
            path = c
            break
    if path is None:
        raise RuntimeError("librr_skia.so not built yet; run tools/skia_gpu/build.sh")
    lib = ctypes.CDLL(path)
    lib.rr_sksl_eval_pixel.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_float, ctypes.c_float, ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_int),
    ]
    lib.rr_sksl_eval_pixel.restype = ctypes.c_int
    lib.rr_sksl_render.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.rr_sksl_render.restype = ctypes.c_int
    _LIB = lib
    return lib


def load_skia_lib():
    return _lib()
