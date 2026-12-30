#!/usr/bin/env python3
"""MiniLang compiler.

Phases:  source -> lexer -> parser (AST) -> semantic analyser
         -> three-address code -> optimizer -> stack-machine assembly -> VM

Usage:   python minilang.py program.mini            compile and run
         python minilang.py program.mini --all      show the output of every phase
         python minilang.py --help                  list the other options
"""
import argparse
import operator
import re
import sys
from dataclasses import dataclass, field, fields

# ====================================================================
# Errors
# ====================================================================


class Diagnostics:
    """Collects errors and warnings so one run can report many of them."""

    def __init__(self, source):
        self.lines = source.splitlines()
        self.errors = []
        self.warnings = []

    def _format(self, kind, message, line, col):
        text = f"{kind} at line {line}, column {col}: {message}"
        if 1 <= line <= len(self.lines):
            code = self.lines[line - 1].replace("\t", " ")
            text += f"\n    {code}\n    {' ' * (col - 1)}^"
        return text

    def error(self, phase, message, pos):
        self.errors.append(self._format(f"{phase} error", message, *pos))

    def warn(self, message, pos):
        self.warnings.append(self._format("Warning", message, *pos))


class CompileError(Exception):
    """Raised after a phase that reported errors."""


class MiniRuntimeError(Exception):
    """Raised by the VM, e.g. on division by zero."""


# ====================================================================
# Phase 1: Lexical analysis
# ====================================================================

KEYWORDS = {
    "int", "float", "bool", "string", "void", "if", "else", "while", "for",
    "break", "continue", "return", "print", "read", "true", "false",
}
TYPES = {"int", "float", "bool", "string"}
INT_MAX = 2 ** 63 - 1

TOKEN_REGEX = re.compile(
    r"""
    (?P<SPACE>[ \t\r\f]+)
  | (?P<NEWLINE>\n)
  | (?P<COMMENT>//[^\n]*|/\*.*?\*/)
  | (?P<BADCOMMENT>/\*.*)
  | (?P<BADNUMBER>\d+(?:\.\d+)?[A-Za-z_]\w*)
  | (?P<FLOAT>\d+\.\d+)
  | (?P<INT>\d+)
  | (?P<ID>[A-Za-z_]\w*)
  | (?P<STRING>"(?:\\.|[^"\\\n])*")
  | (?P<BADSTRING>"[^\n]*)
  | (?P<OP>\+\+|--|\+=|-=|\*=|/=|%=|==|!=|<=|>=|&&|\|\||[-+*/%<>=!(){},;])
  | (?P<BAD>.)
    """,
    re.VERBOSE | re.DOTALL | re.ASCII,
)
ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


@dataclass
class Token:
    kind: str      # INT, FLOAT, STRING, ID, KEYWORD, OP or EOF
    value: object
    pos: tuple     # (line, column)


def tokenize(source, diag):
    tokens = []
    line, line_start = 1, 0
    for m in TOKEN_REGEX.finditer(source):
        kind, text = m.lastgroup, m.group()
        pos = (line, m.start() - line_start + 1)

        if kind == "INT":
            if int(text[:25]) > INT_MAX:
                diag.error("Lexical", "integer literal is too large", pos)
                text = "0"
            tokens.append(Token("INT", int(text), pos))
        elif kind == "FLOAT":
            tokens.append(Token("FLOAT", float(text), pos))
        elif kind == "ID":
            tokens.append(Token("KEYWORD" if text in KEYWORDS else "ID", text, pos))
        elif kind == "OP":
            tokens.append(Token("OP", text, pos))
        elif kind == "STRING":
            for esc in re.findall(r"\\(.)", text[1:-1]):
                if esc not in ESCAPES:
                    diag.error("Lexical", f"unknown escape sequence '\\{esc}'", pos)
            value = re.sub(r"\\(.)", lambda e: ESCAPES.get(e[1], e[1]), text[1:-1])
            tokens.append(Token("STRING", value, pos))
        elif kind == "BADSTRING":
            diag.error("Lexical", "string is not closed", pos)
            tokens.append(Token("STRING", "", pos))
        elif kind == "BADCOMMENT":
            diag.error("Lexical", "comment is not closed", pos)
        elif kind == "BADNUMBER":
            diag.error("Lexical", f"invalid number or identifier '{text}'", pos)
            tokens.append(Token("INT", 0, pos))
        elif kind == "BAD":
            diag.error("Lexical", f"unexpected character '{text}'", pos)

        if "\n" in text:  # newline token or multi-line comment
            line += text.count("\n")
            line_start = m.start() + text.rindex("\n") + 1
    tokens.append(Token("EOF", "end of file", (line, len(source) - line_start + 1)))
    return tokens


# ====================================================================
# AST nodes
# ====================================================================


@dataclass
class Node:
    pos: tuple = field(repr=False)


@dataclass
class Program(Node):
    body: list

@dataclass
class Function(Node):
    type: str
    name: str
    params: list
    body: "Block"

@dataclass
class Param(Node):
    type: str
    name: str

@dataclass
class Block(Node):
    body: list

@dataclass
class VarDecl(Node):
    type: str
    name: str
    value: Node

@dataclass
class Assign(Node):
    name: str
    value: Node

@dataclass
class If(Node):
    cond: Node
    then: Node
    otherwise: Node

@dataclass
class While(Node):
    cond: Node
    body: Node

@dataclass
class For(Node):
    init: Node
    cond: Node
    step: Node
    body: Node

@dataclass
class Break(Node):
    pass

@dataclass
class Continue(Node):
    pass

@dataclass
class Return(Node):
    value: Node

@dataclass
class Print(Node):
    args: list

@dataclass
class Read(Node):
    name: str

@dataclass
class ExprStmt(Node):
    expr: Node

@dataclass
class Binary(Node):
    op: str
    left: Node
    right: Node

@dataclass
class Unary(Node):
    op: str
    operand: Node

@dataclass
class Call(Node):
    name: str
    args: list

@dataclass
class Var(Node):
    name: str

@dataclass
class Literal(Node):
    type: str
    value: object

@dataclass
class Cast(Node):  # int -> float, inserted by the semantic analyser
    expr: Node


def format_ast(node, label="", depth=0):
    pad = "  " * depth + (f"{label}: " if label else "")
    if isinstance(node, list):
        if not node:
            return [pad + "(empty)"]
        out = [pad.rstrip()]
        for item in node:
            out += format_ast(item, "", depth + 1)
        return out
    simple, children = [], []
    for f in fields(node):
        value = getattr(node, f.name)
        if f.name == "pos" or value is None:
            continue
        if isinstance(value, (Node, list)):
            children.append((f.name, value))
        else:
            simple.append(repr(value) if f.name == "value" else str(value))
    out = [pad + type(node).__name__ + (f" [{', '.join(simple)}]" if simple else "")]
    for name, value in children:
        out += format_ast(value, name, depth + 1)
    return out


# ====================================================================
# Phase 2: Syntax analysis (recursive descent)
# ====================================================================


class ParseError(Exception):
    pass


# Binary operators, lowest precedence first.
PRECEDENCE = [
    ("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%"),
]


class Parser:
    def __init__(self, tokens, diag):
        self.tokens = tokens
        self.i = 0
        self.diag = diag

    # ---- helpers ----
    @property
    def cur(self):
        return self.tokens[self.i]

    def at(self, *values):
        return self.cur.kind in ("OP", "KEYWORD") and self.cur.value in values

    def advance(self):
        tok = self.cur
        if tok.kind != "EOF":
            self.i += 1
        return tok

    def accept(self, value):
        return self.advance() if self.at(value) else None

    def fail(self, expected):
        tok = self.cur
        found = tok.value if tok.kind != "STRING" else "string"
        self.diag.error("Syntax", f"expected {expected} but found '{found}'", tok.pos)
        raise ParseError

    def expect(self, value):
        return self.accept(value) or self.fail(f"'{value}'")

    def expect_id(self):
        return self.advance() if self.cur.kind == "ID" else self.fail("an identifier")

    def synchronize(self):
        """Panic mode: skip to a likely start of the next statement."""
        while self.cur.kind != "EOF":
            if self.accept(";"):
                return
            if self.accept("{"):  # skip a whole block, so its '}' is not a new error
                depth = 1
                while depth and self.cur.kind != "EOF":
                    depth += self.at("{") - self.at("}")
                    self.advance()
                return
            if self.at("}", "if", "while", "for", "return", "print", "read",
                       "break", "continue", *TYPES, "void"):
                return
            self.advance()

    # ---- statements ----
    def parse(self):
        pos, body = self.cur.pos, []
        while self.cur.kind != "EOF":
            self.recover_into(body, self.top_level)
        return Program(pos, body)

    def recover_into(self, body, rule):
        start = self.i
        try:
            body.append(rule())
        except ParseError:
            self.synchronize()
            if self.i == start:  # stopped on the same bad token: always make progress
                self.advance()

    def top_level(self):
        is_func = (self.at("void") or
                   (self.at(*TYPES) and self.tokens[self.i + 1].kind == "ID"
                    and self.tokens[self.i + 2].value == "("
                    and self.tokens[self.i + 2].kind == "OP"))
        return self.function() if is_func else self.statement()

    def function(self):
        ftype = self.advance().value
        name = self.expect_id()
        params = []
        self.expect("(")
        if not self.at(")"):
            while True:
                if not self.at(*TYPES):
                    self.fail("a parameter type")
                ptype = self.advance()
                params.append(Param(ptype.pos, ptype.value, self.expect_id().value))
                if not self.accept(","):
                    break
        self.expect(")")
        return Function(name.pos, ftype, name.value, params, self.block())

    def block(self):
        pos, body = self.expect("{").pos, []
        while not self.at("}") and self.cur.kind != "EOF":
            self.recover_into(body, self.statement)
        self.expect("}")
        return Block(pos, body)

    def statement(self):
        tok = self.cur
        if self.at("{"):
            return self.block()
        if self.at(*TYPES):
            node = self.declaration()
            self.expect(";")
            return node
        if self.accept("if"):
            self.expect("(")
            cond = self.expression()
            self.expect(")")
            then = self.statement()
            otherwise = self.statement() if self.accept("else") else None
            return If(tok.pos, cond, then, otherwise)
        if self.accept("while"):
            self.expect("(")
            cond = self.expression()
            self.expect(")")
            return While(tok.pos, cond, self.statement())
        if self.accept("for"):
            self.expect("(")
            init = cond = step = None
            if not self.at(";"):
                init = self.declaration() if self.at(*TYPES) else self.assignment()
            self.expect(";")
            if not self.at(";"):
                cond = self.expression()
            self.expect(";")
            if not self.at(")"):
                step = self.assignment()
            self.expect(")")
            return For(tok.pos, init, cond, step, self.statement())
        if self.accept("break"):
            node = Break(tok.pos)
        elif self.accept("continue"):
            node = Continue(tok.pos)
        elif self.accept("return"):
            node = Return(tok.pos, None if self.at(";") else self.expression())
        elif self.accept("print"):
            self.expect("(")
            node = Print(tok.pos, self.arguments())
        elif self.accept("read"):
            self.expect("(")
            name = self.expect_id()
            self.expect(")")
            node = Read(name.pos, name.value)
        elif tok.kind == "ID":
            nxt = self.tokens[self.i + 1]
            if nxt.kind == "OP" and nxt.value == "(":
                node = ExprStmt(tok.pos, self.expression())
            else:
                node = self.assignment()
        else:
            self.fail("a statement")
        self.expect(";")
        return node

    def declaration(self):
        vtype = self.advance().value
        name = self.expect_id()
        value = self.expression() if self.accept("=") else None
        return VarDecl(name.pos, vtype, name.value, value)

    def assignment(self):
        name = self.expect_id()
        op = self.cur
        if self.accept("="):
            return Assign(name.pos, name.value, self.expression())
        # x += e, x++ and friends are rewritten to x = x + e
        target = Var(name.pos, name.value)
        if self.at("+=", "-=", "*=", "/=", "%="):
            self.advance()
            value = Binary(op.pos, op.value[0], target, self.expression())
        elif self.at("++", "--"):
            self.advance()
            value = Binary(op.pos, op.value[0], target, Literal(op.pos, "int", 1))
        else:
            self.fail("an assignment operator")
        return Assign(name.pos, name.value, value)

    def arguments(self):
        args = []
        if not self.at(")"):
            args.append(self.expression())
            while self.accept(","):
                args.append(self.expression())
        self.expect(")")
        return args

    # ---- expressions ----
    def expression(self, level=0):
        if level == len(PRECEDENCE):
            return self.unary()
        left = self.expression(level + 1)
        while self.at(*PRECEDENCE[level]):
            op = self.advance()
            left = Binary(op.pos, op.value, left, self.expression(level + 1))
        return left

    def unary(self):
        if self.at("-", "!"):
            op = self.advance()
            return Unary(op.pos, op.value, self.unary())
        return self.primary()

    def primary(self):
        tok = self.cur
        if tok.kind in ("INT", "FLOAT", "STRING"):
            self.advance()
            return Literal(tok.pos, tok.kind.lower(), tok.value)
        if self.at("true", "false"):
            return Literal(tok.pos, "bool", self.advance().value == "true")
        if tok.kind == "ID":
            self.advance()
            if self.accept("("):
                return Call(tok.pos, tok.value, self.arguments())
            return Var(tok.pos, tok.value)
        if self.accept("("):
            node = self.expression()
            self.expect(")")
            return node
        self.fail("an expression")


# ====================================================================
# Phase 3: Semantic analysis (scopes and types)
# ====================================================================


@dataclass
class Symbol:
    name: str
    type: str
    scope: str
    pos: tuple
    unique: str          # name used in three-address code
    is_global: bool
    used: bool = False


ERROR = "<error>"  # type of a bad expression; suppresses follow-up errors


class SemanticAnalyzer:
    def __init__(self, diag):
        self.diag = diag
        self.functions = {}
        self.symbols = []        # every variable, for the symbol table listing
        self.scopes = []
        self.current = None      # function being analysed
        self.loop_depth = 0

    def error(self, message, pos):
        self.diag.error("Semantic", message, pos)

    def analyze(self, program):
        # Register functions first so they can be called before their definition.
        for node in program.body:
            if isinstance(node, Function):
                if node.name in self.functions:
                    self.error(f"function '{node.name}' is already defined", node.pos)
                else:
                    self.functions[node.name] = node
        self.scopes = [{}]
        for node in program.body:
            self.visit(node)
        for sym in self.symbols:
            if not sym.used:
                self.diag.warn(f"variable '{sym.name}' is never used", sym.pos)

    # ---- symbols ----
    def declare(self, name, vtype, pos):
        if name in self.scopes[-1]:
            self.error(f"variable '{name}' is already declared in this scope", pos)
        is_global = len(self.scopes) == 1
        scope = "global" if is_global else (
            f"{self.current.name if self.current else 'main'}, level {len(self.scopes) - 1}")
        unique = name if is_global else f"{name}.{len(self.symbols)}"
        sym = Symbol(name, vtype, scope, pos, unique, is_global)
        self.scopes[-1][name] = sym
        self.symbols.append(sym)
        return sym

    def lookup(self, name, pos):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        self.error(f"variable '{name}' is not declared", pos)
        return None

    def coerce(self, expr, target, what):
        """Check that expr fits target; insert an int -> float cast if needed."""
        actual = self.visit(expr)
        if ERROR in (actual, target) or actual == target:
            return expr
        if (actual, target) == ("int", "float"):
            return self.cast(expr)
        self.error(f"{what} must be {target}, not {actual}", expr.pos)
        return expr

    @staticmethod
    def cast(expr):
        node = Cast(expr.pos, expr)
        node.etype = "float"
        return node

    # ---- statements ----
    def visit(self, node):
        result = getattr(self, "visit_" + type(node).__name__)(node)
        node.etype = result
        return result

    def scoped(self, node):
        self.scopes.append({})
        self.visit(node)
        self.scopes.pop()

    def visit_Function(self, node):
        self.current = node
        self.scopes.append({})
        node.symbols = []
        for p in node.params:
            sym = self.declare(p.name, p.type, p.pos)
            sym.used = True
            node.symbols.append(sym)
        for stmt in node.body.body:  # same scope as the parameters
            self.visit(stmt)
        self.scopes.pop()
        self.current = None
        if node.type != "void" and not self.always_returns(node.body):
            self.error(f"function '{node.name}' does not return a value on every path", node.pos)

    def always_returns(self, node):
        if isinstance(node, Return):
            return True
        if isinstance(node, Block):
            return any(self.always_returns(s) for s in node.body)
        if isinstance(node, If):
            return (node.otherwise is not None and self.always_returns(node.then)
                    and self.always_returns(node.otherwise))
        return False

    def visit_Block(self, node):
        self.scopes.append({})
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()

    def visit_VarDecl(self, node):
        if node.value is not None:  # checked first: 'int x = x;' is an error
            node.value = self.coerce(node.value, node.type, f"value of '{node.name}'")
        node.sym = self.declare(node.name, node.type, node.pos)

    def visit_Assign(self, node):
        node.sym = self.lookup(node.name, node.pos)
        target = node.sym.type if node.sym else ERROR
        node.value = self.coerce(node.value, target, f"value of '{node.name}'")

    def visit_Read(self, node):
        node.sym = self.lookup(node.name, node.pos)

    def visit_If(self, node):
        node.cond = self.coerce(node.cond, "bool", "'if' condition")
        self.scoped(node.then)
        if node.otherwise:
            self.scoped(node.otherwise)

    def visit_While(self, node):
        node.cond = self.coerce(node.cond, "bool", "'while' condition")
        self.loop_body(node.body)

    def visit_For(self, node):
        self.scopes.append({})
        if node.init:
            self.visit(node.init)
        if node.cond:
            node.cond = self.coerce(node.cond, "bool", "'for' condition")
        if node.step:
            self.visit(node.step)
        self.loop_body(node.body)
        self.scopes.pop()

    def loop_body(self, body):
        self.loop_depth += 1
        self.scoped(body)
        self.loop_depth -= 1

    def visit_Break(self, node):
        if not self.loop_depth:
            self.error("'break' is outside a loop", node.pos)

    def visit_Continue(self, node):
        if not self.loop_depth:
            self.error("'continue' is outside a loop", node.pos)

    def visit_Return(self, node):
        if self.current is None:
            self.error("'return' is outside a function", node.pos)
            if node.value:
                self.visit(node.value)
        elif self.current.type == "void":
            if node.value:
                self.error(f"void function '{self.current.name}' cannot return a value", node.pos)
                self.visit(node.value)
        elif node.value is None:
            self.error(f"function '{self.current.name}' must return {self.current.type}", node.pos)
        else:
            node.value = self.coerce(node.value, self.current.type, "return value")

    def visit_Print(self, node):
        for arg in node.args:
            if self.visit(arg) == "void":
                self.error("cannot print a void value", arg.pos)

    def visit_ExprStmt(self, node):
        self.visit(node.expr)

    # ---- expressions (each returns its type) ----
    def visit_Literal(self, node):
        return node.type

    def visit_Var(self, node):
        node.sym = self.lookup(node.name, node.pos)
        if node.sym is None:
            return ERROR
        node.sym.used = True
        return node.sym.type

    def visit_Call(self, node):
        func = self.functions.get(node.name)
        if func is None:
            self.error(f"function '{node.name}' is not defined", node.pos)
            for arg in node.args:
                self.visit(arg)
            return ERROR
        if len(node.args) != len(func.params):
            self.error(f"function '{node.name}' expects {len(func.params)} argument(s), "
                       f"got {len(node.args)}", node.pos)
            for arg in node.args:
                self.visit(arg)
            return func.type
        node.args = [self.coerce(a, p.type, f"argument '{p.name}' of '{node.name}'")
                     for a, p in zip(node.args, func.params)]
        return func.type

    def visit_Unary(self, node):
        t = self.visit(node.operand)
        if t == ERROR:
            return "bool" if node.op == "!" else ERROR
        if node.op == "!" and t == "bool":
            return "bool"
        if node.op == "-" and t in ("int", "float"):
            return t
        self.error(f"operator '{node.op}' cannot be used on {t}", node.pos)
        return ERROR

    def visit_Binary(self, node):
        left, right, op = self.visit(node.left), self.visit(node.right), node.op
        is_bool_result = op in ("==", "!=", "<", ">", "<=", ">=", "&&", "||")
        if ERROR in (left, right):
            return "bool" if is_bool_result else ERROR
        both = {left, right}
        operand = left if left == right else ("float" if both == {"int", "float"} else None)
        allowed = {
            "&&": {"bool"}, "||": {"bool"}, "%": {"int"},
            "+": {"int", "float", "string"},
            "-": {"int", "float"}, "*": {"int", "float"}, "/": {"int", "float"},
            "==": TYPES, "!=": TYPES,
        }.get(op, {"int", "float", "string"})
        if operand not in allowed:
            self.error(f"operator '{op}' cannot be used on {left} and {right}", node.pos)
            return "bool" if is_bool_result else ERROR
        if operand == "float":
            if left == "int":
                node.left = self.cast(node.left)
            if right == "int":
                node.right = self.cast(node.right)
        return "bool" if is_bool_result else operand


# ====================================================================
# Phase 4: Intermediate code (three-address code)
# ====================================================================


@dataclass(frozen=True)
class Const:
    type: str
    value: object

    def __str__(self):
        return format_const(self)


@dataclass(frozen=True)
class Name:
    text: str
    is_global: bool = False
    is_temp: bool = False

    def __str__(self):
        return self.text


@dataclass
class Instr:
    """res = a op b.  Jumps and calls keep their target in 'label'."""
    op: str
    res: Name = None
    a: object = None
    b: object = None
    label: str = None

    def __str__(self):
        op, res, a, b = self.op, self.res, self.a, self.b
        if op == "label":
            return f"{self.label}:"
        if op == "goto":
            return f"goto {self.label}"
        if op in ("iffalse", "iftrue"):
            return f"{op} {a} goto {self.label}"
        if op == "call":
            return (f"{res} = " if res else "") + f"call {self.label}, {b}"
        if op == "read":
            return f"{res} = read {b}"
        if op == "copy":
            return f"{res} = {a}"
        if op in ("neg", "not", "itof"):
            return f"{res} = {op} {a}"
        if op in BINARY_OPS:
            return f"{res} = {a} {op} {b}"
        return op + (f" {a}" if a is not None else "")  # param, print, println, return


DEFAULTS = {"int": 0, "float": 0.0, "bool": False, "string": ""}
MAIN = "<main>"


class TacGenerator:
    def __init__(self):
        self.code = []
        self.temps = 0
        self.labels = 0
        self.loops = []  # (continue label, break label)

    def generate(self, program):
        """Return {function name: [Instr]}; top-level statements go in <main>."""
        units = {MAIN: self.code}
        for node in program.body:
            if not isinstance(node, Function):
                self.gen(node)
        self.emit("return")
        for node in program.body:
            if isinstance(node, Function):
                self.code = units[node.name] = []
                self.gen_block(node.body)
                self.emit("return")  # reached only by void functions
        return units

    def emit(self, op, **kw):
        self.code.append(Instr(op, **kw))

    def temp(self):
        self.temps += 1
        return Name(f"t{self.temps}", is_temp=True)

    def label(self):
        self.labels += 1
        return f"L{self.labels}"

    def place(self, label):
        self.emit("label", label=label)

    @staticmethod
    def name(sym):
        return Name(sym.unique, is_global=sym.is_global)

    def gen(self, node):
        return getattr(self, "gen_" + type(node).__name__)(node)

    # ---- statements ----
    def gen_block(self, node):
        for stmt in node.body:
            self.gen(stmt)

    gen_Block = gen_block

    def gen_VarDecl(self, node):
        value = self.gen(node.value) if node.value else Const(node.type, DEFAULTS[node.type])
        self.emit("copy", res=self.name(node.sym), a=value)

    def gen_Assign(self, node):
        value = self.gen(node.value)
        self.emit("copy", res=self.name(node.sym), a=value)

    def gen_Read(self, node):
        self.emit("read", res=self.name(node.sym), b=node.sym.type)

    def gen_If(self, node):
        end = self.label()
        other = self.label() if node.otherwise else end
        self.emit("iffalse", a=self.gen(node.cond), label=other)
        self.gen(node.then)
        if node.otherwise:
            self.emit("goto", label=end)
            self.place(other)
            self.gen(node.otherwise)
        self.place(end)

    def gen_While(self, node):
        self.gen_loop(node.cond, None, node.body)

    def gen_For(self, node):
        if node.init:
            self.gen(node.init)
        self.gen_loop(node.cond, node.step, node.body)

    def gen_loop(self, cond, step, body):
        start, end = self.label(), self.label()
        cont = self.label() if step else start
        self.place(start)
        if cond:
            self.emit("iffalse", a=self.gen(cond), label=end)
        self.loops.append((cont, end))
        self.gen(body)
        self.loops.pop()
        if step:
            self.place(cont)
            self.gen(step)
        self.emit("goto", label=start)
        self.place(end)

    def gen_Break(self, node):
        self.emit("goto", label=self.loops[-1][1])

    def gen_Continue(self, node):
        self.emit("goto", label=self.loops[-1][0])

    def gen_Return(self, node):
        self.emit("return", a=self.gen(node.value) if node.value else None)

    def gen_Print(self, node):
        for value in self.gen_operands(node.args):
            self.emit("print", a=value)
        self.emit("println")

    def gen_ExprStmt(self, node):
        self.gen(node.expr)

    # ---- expressions (each returns its operand) ----
    def gen_operands(self, exprs):
        """Evaluate left to right. A global is copied to a temp when a later
        operand contains a call, because that call could change the global."""
        out = []
        for i, expr in enumerate(exprs):
            value = self.gen(expr)
            if (isinstance(value, Name) and value.is_global
                    and any(contains_call(e) for e in exprs[i + 1:])):
                saved = self.temp()
                self.emit("copy", res=saved, a=value)
                value = saved
            out.append(value)
        return out

    def gen_Literal(self, node):
        return Const(node.type, node.value)

    def gen_Var(self, node):
        return self.name(node.sym)

    def gen_Cast(self, node):
        value, res = self.gen(node.expr), self.temp()
        self.emit("itof", res=res, a=value)
        return res

    def gen_Unary(self, node):
        value, res = self.gen(node.operand), self.temp()
        self.emit("neg" if node.op == "-" else "not", res=res, a=value)
        return res

    def gen_Binary(self, node):
        if node.op in ("&&", "||"):  # short-circuit: skip the right side if possible
            res, end = self.temp(), self.label()
            self.emit("copy", res=res, a=self.gen(node.left))
            self.emit("iffalse" if node.op == "&&" else "iftrue", a=res, label=end)
            self.emit("copy", res=res, a=self.gen(node.right))
            self.place(end)
            return res
        a, b = self.gen_operands([node.left, node.right])
        res = self.temp()
        self.emit(node.op, res=res, a=a, b=b)
        return res

    def gen_Call(self, node):
        for value in self.gen_operands(node.args):
            self.emit("param", a=value)
        res = None if node.etype == "void" else self.temp()
        self.emit("call", res=res, b=len(node.args), label=node.name)
        return res


def contains_call(node):
    if isinstance(node, Call):
        return True
    children = [getattr(node, f.name) for f in fields(node)]
    return any(isinstance(c, Node) and contains_call(c) for c in children)


# ====================================================================
# Arithmetic shared by the optimizer and the VM, so both always agree
# ====================================================================


def wrap(n):
    """Limit an int to signed 64 bits, like real hardware."""
    return (n + 2 ** 63) % 2 ** 64 - 2 ** 63


def divide(a, b):
    if b == 0:
        raise MiniRuntimeError("division by zero")
    if isinstance(a, float):
        return a / b
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q  # truncate toward zero, as in C


def modulo(a, b):
    if b == 0:
        raise MiniRuntimeError("modulo by zero")
    return a - b * divide(a, b)


BINARY_OPS = {
    "+": operator.add, "-": operator.sub, "*": operator.mul, "/": divide, "%": modulo,
    "==": operator.eq, "!=": operator.ne, "<": operator.lt, ">": operator.gt,
    "<=": operator.le, ">=": operator.ge,
}
UNARY_OPS = {"neg": operator.neg, "not": operator.not_, "itof": float}


def evaluate(op, *args):
    value = (UNARY_OPS if len(args) == 1 else BINARY_OPS)[op](*args)
    return wrap(value) if type(value) is int else value


def to_text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def format_const(c):
    if c.type == "string":
        text = c.value.replace("\\", "\\\\").replace('"', '\\"')
        return '"' + text.replace("\n", "\\n").replace("\t", "\\t") + '"'
    return to_text(c.value)


# ====================================================================
# Phase 5: Optimization
# ====================================================================

TYPE_OF = {bool: "bool", int: "int", float: "float", str: "string"}


def optimize(code):
    """Repeat all passes until the code stops changing."""
    while True:
        before = [str(i) for i in code]
        code = remove_dead_code(propagate_and_fold(code))
        if [str(i) for i in code] == before:
            return code


def propagate_and_fold(code):
    """Constant/copy propagation, constant folding and algebraic
    simplification. 'known' is valid inside one basic block only."""
    known, out = {}, []

    def forget(name):
        for key in [k for k, v in known.items() if k == name or v == name]:
            del known[key]

    for old in code:
        ins = Instr(old.op, old.res, known.get(old.a, old.a) if old.a is not None else None,
                    known.get(old.b, old.b) if isinstance(old.b, Name) else old.b, old.label)
        if ins.op == "label":
            known.clear()
        elif ins.op in ("iffalse", "iftrue") and isinstance(ins.a, Const):
            if ins.a.value != (ins.op == "iftrue"):
                continue  # the jump is never taken
            ins = Instr("goto", label=ins.label)
        elif ins.op in BINARY_OPS or ins.op in UNARY_OPS:
            ins = simplify(ins)
        elif ins.op == "call":  # the function may change any global
            for key in [k for k, v in known.items()
                        if k.is_global or (isinstance(v, Name) and v.is_global)]:
                del known[key]

        if ins.res:
            forget(ins.res)
            if ins.op == "copy" and ins.a != ins.res:
                known[ins.res] = ins.a
        out.append(ins)
    return out


def simplify(ins):
    args = [x for x in (ins.a, ins.b) if x is not None]
    if all(isinstance(x, Const) for x in args):
        try:
            value = evaluate(ins.op, *(x.value for x in args))
        except MiniRuntimeError:
            return ins  # leave division by zero for run time
        return Instr("copy", ins.res, Const(TYPE_OF[type(value)], value))

    zero, one = Const("int", 0), Const("int", 1)  # ints only: floats have -0.0 and inf
    a, b, op = ins.a, ins.b, ins.op
    result = None
    if (op in "+-" and b == zero) or (op in "*/" and b == one):
        result = a
    elif (op == "+" and a == zero) or (op == "*" and a == one):
        result = b
    elif op == "*" and zero in (a, b):
        result = zero
    return ins if result is None else Instr("copy", ins.res, result)


def remove_dead_code(code):
    # 1. Unreachable code: everything between a jump/return and the next label.
    out, reachable = [], True
    for ins in code:
        if ins.op == "label":
            reachable = True
        if reachable:
            out.append(ins)
        if ins.op in ("goto", "return"):
            reachable = False

    # 2. Jumps to the label that directly follows.
    code = []
    for i, ins in enumerate(out):
        if ins.op in ("goto", "iffalse", "iftrue"):
            j = i + 1
            while j < len(out) and out[j].op == "label" and out[j].label != ins.label:
                j += 1
            if j < len(out) and out[j].op == "label":
                continue
        code.append(ins)

    # 3. Unused labels, self-copies, and results that nobody reads.
    targets = {i.label for i in code if i.op in ("goto", "iffalse", "iftrue")}
    read = {x for i in code for x in (i.a, i.b) if isinstance(x, Name)}
    result = []
    for ins in code:
        if ins.op == "label" and ins.label not in targets:
            continue
        if ins.op == "copy" and ins.a == ins.res:
            continue
        if ins.res and not ins.res.is_global and ins.res not in read:
            if ins.op == "call":
                ins = Instr("call", None, None, ins.b, ins.label)
            elif ins.op != "read" and not may_fail(ins):
                continue
        result.append(ins)
    return result


def may_fail(ins):
    return ins.op in "/%" and not (isinstance(ins.b, Const) and ins.b.value != 0)


# ====================================================================
# Phase 6: Code generation (stack-machine assembly)
# ====================================================================

MNEMONICS = {
    "+": "ADD", "-": "SUB", "*": "MUL", "/": "DIV", "%": "MOD",
    "==": "EQ", "!=": "NE", "<": "LT", ">": "GT", "<=": "LE", ">=": "GE",
    "neg": "NEG", "not": "NOT", "itof": "ITOF",
}
OP_OF = {m: op for op, m in MNEMONICS.items()}


@dataclass
class Unit:
    """Machine code of one function. Each instruction is (opcode, arg, comment)."""
    name: str
    code: list
    size: int      # number of local slots


def generate_code(tac_units, analyzer):
    global_slots = {}
    for sym in analyzer.symbols:
        if sym.is_global:
            global_slots[sym.unique] = len(global_slots)
    units = {}
    for name, tac in tac_units.items():
        params = [] if name == MAIN else analyzer.functions[name].symbols
        units[name] = generate_unit(name, tac, params, global_slots)
    initial = [DEFAULTS[s.type] for s in analyzer.symbols if s.is_global]
    return units, initial


def generate_unit(name, tac, params, global_slots):
    slots = {sym.unique: i for i, sym in enumerate(params)}  # arguments come first
    code, labels = [], {}

    def access(action, var):
        if var.is_global:
            code.append((f"G{action}", global_slots[var.text], var.text))
        else:
            code.append((action, slots.setdefault(var.text, len(slots)), var.text))

    def push(x):
        if isinstance(x, Const):
            code.append(("PUSH", x, ""))
        else:
            access("LOAD", x)

    for ins in tac:
        op = ins.op
        if op == "label":
            labels[ins.label] = len(code)
            continue
        if op in MNEMONICS:
            push(ins.a)
            if ins.b is not None:
                push(ins.b)
            code.append((MNEMONICS[op], None, ""))
        elif op in ("copy", "param"):
            push(ins.a)
        elif op == "print":
            push(ins.a)
            code.append(("PRINT", None, ""))
        elif op == "println":
            code.append(("PRINTLN", None, ""))
        elif op == "read":
            code.append(("READ", ins.b, ""))
        elif op == "goto":
            code.append(("JMP", ins.label, ""))
        elif op in ("iffalse", "iftrue"):
            push(ins.a)
            code.append(("JZ" if op == "iffalse" else "JNZ", ins.label, ""))
        elif op == "call":
            code.append(("CALL", ins.label, f"{ins.b} argument(s)"))
        elif op == "return":
            if ins.a is not None:
                push(ins.a)
            if name == MAIN:
                code.append(("HALT", None, ""))
            else:
                code.append(("RETV" if ins.a is not None else "RET", None, ""))
        if ins.res:
            access("STORE", ins.res)

    # Replace label names by instruction addresses.
    code = [(o, labels[a], c or a) if o in ("JMP", "JZ", "JNZ") else (o, a, c)
            for o, a, c in code]
    return Unit(name, code, len(slots))


def format_assembly(units):
    out = []
    for unit in units.values():
        out.append(f"{unit.name}:    ; {unit.size} local slot(s)")
        for i, (op, arg, comment) in enumerate(unit.code):
            text = f"  {i:4}  {op:8}{'' if arg is None else arg}"
            out.append(f"{text:<32}; {comment}" if comment else text)
        out.append("")
    return out[:-1]


# ====================================================================
# Virtual machine: runs the generated assembly
# ====================================================================

MAX_CALL_DEPTH = 10_000


def read_value(vtype):
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise MiniRuntimeError("no more input to read")
    text = line.rstrip("\r\n")
    if vtype == "string":
        return text
    text = text.strip()
    if vtype == "int" and re.fullmatch(r"[+-]?\d{1,19}", text) and wrap(int(text)) == int(text):
        return int(text)
    if vtype == "float" and re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
        return float(text)
    if vtype == "bool" and text in ("true", "false"):
        return text == "true"
    raise MiniRuntimeError(f"'{text}' is not a valid {vtype}")


def run(units, global_values, arg_counts):
    unit, pc = units[MAIN], 0
    code, local, stack, frames = unit.code, [None] * unit.size, [], []
    while True:
        op, arg, _ = code[pc]
        pc += 1
        if op == "PUSH":
            stack.append(arg.value)
        elif op == "LOAD":
            stack.append(local[arg])
        elif op == "STORE":
            local[arg] = stack.pop()
        elif op == "GLOAD":
            stack.append(global_values[arg])
        elif op == "GSTORE":
            global_values[arg] = stack.pop()
        elif op == "JMP":
            pc = arg
        elif op == "JZ":
            if not stack.pop():
                pc = arg
        elif op == "JNZ":
            if stack.pop():
                pc = arg
        elif op == "CALL":
            if len(frames) >= MAX_CALL_DEPTH:
                raise MiniRuntimeError(f"stack overflow in function '{arg}'")
            frames.append((code, pc, local))
            unit, n = units[arg], arg_counts[arg]
            args = stack[len(stack) - n:]
            del stack[len(stack) - n:]
            code, pc, local = unit.code, 0, args + [None] * (unit.size - n)
        elif op in ("RET", "RETV"):  # RETV leaves the result on the stack
            code, pc, local = frames.pop()
        elif op == "PRINT":
            sys.stdout.write(to_text(stack.pop()))
        elif op == "PRINTLN":
            sys.stdout.write("\n")
        elif op == "READ":
            stack.append(read_value(arg))
        elif op == "HALT":
            return
        elif op in ("NEG", "NOT", "ITOF"):
            stack.append(evaluate(OP_OF[op], stack.pop()))
        else:
            b, a = stack.pop(), stack.pop()
            stack.append(evaluate(OP_OF[op], a, b))


# ====================================================================
# Driver
# ====================================================================


def compile_source(source, diag, show=lambda phase, lines: None, use_optimizer=True):
    """Run every phase. Raises CompileError after the first phase with errors."""
    def check():
        if diag.errors:
            raise CompileError

    tokens = tokenize(source, diag)
    show("tokens", (f"{t.pos[0]:4}:{t.pos[1]:<4} {t.kind:8} {t.value!r}" for t in tokens))
    check()

    program = Parser(tokens, diag).parse()
    check()
    show("ast", format_ast(program))

    analyzer = SemanticAnalyzer(diag)
    analyzer.analyze(program)
    check()
    table = [f"{'NAME':<14}{'KIND':<10}{'TYPE':<26}{'SCOPE':<20}LINE"]
    for f in analyzer.functions.values():
        sig = f"({', '.join(p.type for p in f.params)}) -> {f.type}"
        table.append(f"{f.name:<14}{'function':<10}{sig:<26}{'global':<20}{f.pos[0]}")
    for s in analyzer.symbols:
        table.append(f"{s.name:<14}{'variable':<10}{s.type:<26}{s.scope:<20}{s.pos[0]}")
    show("symbols", table)

    tac = TacGenerator().generate(program)
    show("tac", format_tac(tac))
    if use_optimizer:
        tac = {name: optimize(code) for name, code in tac.items()}
        show("opt", format_tac(tac))

    units, global_values = generate_code(tac, analyzer)
    show("asm", format_assembly(units))
    arg_counts = {f.name: len(f.params) for f in analyzer.functions.values()}
    return units, global_values, arg_counts


def format_tac(units):
    out = []
    for name, code in units.items():
        out.append(f"{name}:")
        out += [("  " if i.op == "label" else "      ") + str(i) for i in code]
        out.append("")
    return out[:-1]


TITLES = {
    "tokens": "PHASE 1: TOKENS",
    "ast": "PHASE 2: ABSTRACT SYNTAX TREE",
    "symbols": "PHASE 3: SYMBOL TABLE",
    "tac": "PHASE 4: THREE-ADDRESS CODE",
    "opt": "PHASE 5: OPTIMIZED CODE",
    "asm": "PHASE 6: STACK-MACHINE ASSEMBLY",
}


def main(argv=None):
    ap = argparse.ArgumentParser(description="MiniLang compiler")
    ap.add_argument("file", help="MiniLang source file (.mini)")
    for flag, title in TITLES.items():
        ap.add_argument(f"--{flag}", action="store_true", help="show " + title.split(": ")[1].lower())
    ap.add_argument("--all", action="store_true", help="show the output of every phase")
    ap.add_argument("--no-opt", action="store_true", help="skip the optimizer")
    ap.add_argument("--no-run", action="store_true", help="compile only")
    args = ap.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        with open(args.file, encoding="utf-8-sig") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError) as e:
        print(f"Cannot read {args.file}: {e}", file=sys.stderr)
        return 2

    shown = False

    def show(phase, lines):
        nonlocal shown
        if args.all or getattr(args, phase):
            shown = True
            print(f"===== {TITLES[phase]} =====")
            print("\n".join(lines), end="\n\n")

    diag = Diagnostics(source)
    sys.setrecursionlimit(10_000)
    try:
        compiled = compile_source(source, diag, show, not args.no_opt)
    except CompileError:
        sys.stdout.flush()
        print("\n".join(diag.errors), file=sys.stderr)
        print(f"\nCompilation failed: {len(diag.errors)} error(s).", file=sys.stderr)
        return 1
    except RecursionError:
        print("Compilation failed: the program is nested too deeply.", file=sys.stderr)
        return 1
    sys.stdout.flush()
    for w in diag.warnings:
        print(w, file=sys.stderr)

    if not args.no_run:
        if shown:
            print("===== PROGRAM OUTPUT =====")
        try:
            run(*compiled)
        except MiniRuntimeError as e:
            sys.stdout.flush()
            print(f"Runtime error: {e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
