"""Run with:  python -m unittest -v"""
import contextlib
import io
import sys
import unittest
from unittest import mock

import minilang as ml


def execute(source, stdin="", optimize=True):
    diag = ml.Diagnostics(source)
    compiled = ml.compile_source(source, diag, use_optimizer=optimize)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
        ml.run(*compiled)
    return out.getvalue().split("\n")[:-1]


def errors(source):
    diag = ml.Diagnostics(source)
    try:
        ml.compile_source(source, diag)
    except ml.CompileError:
        pass
    return diag.errors


class Programs(unittest.TestCase):
    def check(self, source, *expected, stdin=""):
        """Results must be right, and identical with and without the optimizer."""
        for optimize in (False, True):
            with self.subTest(optimize=optimize):
                self.assertEqual(execute(source, stdin, optimize), list(expected))

    def test_precedence(self):
        self.check("print(2 + 3 * 4 - 10 / 5); print((2 + 3) * 4); print(10 - 4 - 3);",
                   "12", "20", "3")

    def test_division_truncates_like_c(self):
        self.check("int a = -7; print(a / 2, \" \", a % 2, \" \", 7 / -2);", "-3 -1 -3")

    def test_int_wraps_at_64_bits(self):
        self.check("int m = 9223372036854775807; print(m + 1); m++; print(m);",
                   "-9223372036854775808", "-9223372036854775808")

    def test_mixed_types(self):
        self.check('float f = 3; print(f / 2, " ", 1 == 1.0, " ", "a" + "b", " ", "a" < "b");',
                   "1.5 true ab true")

    def test_unary(self):
        self.check("print(--5, \" \", !true, \" \", -2 * -3);".replace("--5", "- -5"),
                   "5 false 6")

    def test_defaults_reset_in_loop(self):
        self.check("for (int i = 0; i < 2; i++) { int x; x += 5; print(x); }", "5", "5")

    def test_scopes(self):
        self.check("int x = 1; { int x = 2; { int x = 3; print(x); } print(x); } print(x);",
                   "3", "2", "1")

    def test_nested_loops_break_continue(self):
        self.check("""for (int i = 0; i < 3; i++) {
                        for (int j = 0; j < 5; j++) {
                          if (j == 1) continue;
                          if (j == 3) break;
                          print(i, j);
                        } }""", "00", "02", "10", "12", "20", "22")

    def test_dangling_else(self):
        self.check("if (true) if (false) print(1); else print(2);", "2")

    def test_recursion(self):
        self.check("int fib(int n) { if (n < 2) return n; else return fib(n-1) + fib(n-2); }"
                   "print(fib(15));", "610")

    def test_mutual_recursion_and_forward_call(self):
        self.check("print(even(10)); bool even(int n) { if (n == 0) return true; return odd(n-1); }"
                   "bool odd(int n) { if (n == 0) return false; return even(n-1); }", "true")

    def test_short_circuit(self):
        self.check('bool f() { print("called"); return true; }'
                   "print(false && f()); print(true || f()); print(true && f());",
                   "false", "true", "called", "true")

    def test_call_changing_global_mid_expression(self):
        self.check("int g = 1; int bump() { g = g + 1; return g; }"
                   "print(g + bump()); print(g, bump(), g); g = 5; bump(); print(g);",
                   "3", "233", "6")

    def test_nested_call_arguments(self):
        self.check("int sub(int a, int b) { return a - b; } print(sub(10, sub(5, 2)));", "7")

    def test_swap(self):
        self.check("int a = 1; int b = 2; int t = a; a = b; b = t; print(a, b);", "21")

    def test_read(self):
        self.check("int a; float b; string s; bool c; read(a); read(b); read(s); read(c);"
                   "print(a + 1, b, s, c);", "62.5hi therefalse", stdin="5\n2.5\nhi there\nfalse\n")

    def test_strings_and_comments(self):
        self.check('/* a\n b */ print("x\\ty\\"z\\\\"); // end', 'x\ty"z\\')


class RuntimeErrors(unittest.TestCase):
    def check(self, source, message, stdin=""):
        for optimize in (False, True):
            with self.subTest(optimize=optimize):
                with self.assertRaisesRegex(ml.MiniRuntimeError, message):
                    execute(source, stdin, optimize)

    def test_division_by_zero(self):
        self.check("int a = 0; print(5 / a);", "division by zero")
        self.check("int a = 5 % 0;", "modulo by zero")
        self.check("{ int unused = 1 / 0; }", "division by zero")

    def test_stack_overflow(self):
        self.check("int f(int n) { return f(n + 1); } f(0);", "stack overflow")

    def test_bad_input(self):
        self.check("int a; read(a);", "not a valid int", stdin="abc\n")
        self.check("int a; read(a);", "no more input")


class CompileErrors(unittest.TestCase):
    def check(self, source, *messages):
        found = errors(source)
        self.assertEqual(len(found), len(messages), found)
        for err, msg in zip(found, messages):
            self.assertIn(msg, err)

    def test_lexical(self):
        self.check("int a = 5 @ 3;", "unexpected character '@'")
        self.check('print("abc);', "string is not closed")
        self.check("/* abc", "comment is not closed")
        self.check("int 2abc;", "invalid number or identifier '2abc'")
        self.check("int a = 99999999999999999999;", "too large")

    def test_syntax_recovery_reports_each_error(self):
        self.check("int a = ; int b = 1; print(b; print(1);",
                   "expected an expression", "expected ')'")
        self.check("} print(1);", "expected a statement")
        self.check("if (true { print(1); } print(2);", "expected ')'")
        self.check("void f() { print(1);", "expected '}'")
        self.assertTrue(errors("{ void f() {} }"))  # used to loop forever

    def test_semantic(self):
        self.check('int x = "a";', "must be int, not string")
        self.check("int x = 1.5;", "must be int, not float")
        self.check("int x; int x;", "already declared")
        self.check("print(y);", "not declared")
        self.check("int x = x;", "not declared")
        self.check("{ int a; } print(a);", "not declared")
        self.check("if (1) print(1);", "must be bool")
        self.check("break;", "outside a loop")
        self.check("return 1;", "outside a function")
        self.check("print(true + 1);", "cannot be used on bool and int")
        self.check("f();", "not defined")
        self.check("void f(int a) {} f();", "expects 1 argument")
        self.check("void f() {} int x = f();", "must be int, not void")
        self.check("void f() {} print(f() == f());", "cannot be used on void")
        self.check("int f(int a) { if (a > 0) return 1; }", "every path")
        self.check("int f(int a) { int a; return a; }", "already declared")

    def test_error_position(self):
        self.assertIn("line 3, column 7", errors("/* a\n*/\nprint(zz);")[0])


class Optimizer(unittest.TestCase):
    def tac(self, source):
        shown = {}
        ml.compile_source(source, ml.Diagnostics(source),
                          lambda phase, lines: shown.__setitem__(phase, list(lines)))
        return [line.strip() for line in shown["opt"]]

    def test_folds_to_constant(self):
        self.assertIn("print 28", self.tac("int x = 2 + 3 * 4; int y = x * 1 + 0; print(x + y);"))

    def test_removes_dead_branch(self):
        code = self.tac('if (false) print("no"); print("yes");')
        self.assertEqual(code, ["<main>:", 'print "yes"', "println", "return"])


if __name__ == "__main__":
    unittest.main()
