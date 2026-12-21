"""Recursive-descent arithmetic expression parser and evaluator."""

from __future__ import annotations
import math


class CalcError(ValueError):
    """Raised on syntax or evaluation errors."""


def tokenize(expr: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit() or ch == ".":
            start = i
            dots = 0
            while i < n and (expr[i].isdigit() or expr[i] == "."):
                if expr[i] == ".":
                    dots += 1
                    if dots > 1:
                        raise CalcError(f"invalid number at index {start}")
                i += 1
            tokens.append(("NUM", expr[start:i]))
            continue
        if ch == "*" and i + 1 < n and expr[i + 1] == "*":
            tokens.append(("POW", "**"))
            i += 2
            continue
        if ch in "+-*/%()":
            tokens.append((ch, ch))
            i += 1
            continue
        raise CalcError(f"unexpected character {ch!r} at index {i}")
    tokens.append(("EOF", ""))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def consume(self, expected: str | None = None) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        if expected is not None and tok[0] != expected:
            raise CalcError(f"expected {expected}, got {tok[1]!r}")
        self.pos += 1
        return tok

    def parse(self) -> float:
        val = self.expr()
        if self.peek()[0] != "EOF":
            raise CalcError(f"unexpected token {self.peek()[1]!r}")
        return val

    def expr(self) -> float:
        left = self.term()
        while self.peek()[0] in ("+", "-"):
            op = self.consume()[0]
            right = self.term()
            left = left + right if op == "+" else left - right
        return left

    def term(self) -> float:
        left = self.power()
        while self.peek()[0] in ("*", "/", "%"):
            op = self.consume()[0]
            right = self.power()
            if op == "*":
                left = left * right
            elif op == "/":
                # BUG 1: raises raw ZeroDivisionError instead of CalcError("division by zero")
                left = left / right
            else:
                if right == 0:
                    raise CalcError("modulo by zero")
                left = left % right
        return left

    def power(self) -> float:
        # BUG 2: unary binds tighter than ** AND ** is left-associative instead of right-associative
        # Expected: 2 ** 3 ** 2 == 512, and -2 ** 2 == -4 (while (-2) ** 2 == 4)
        left = self.unary()
        while self.peek()[0] == "POW":
            self.consume("POW")
            right = self.unary()
            left = left ** right
        return left

    def unary(self) -> float:
        if self.peek()[0] == "+":
            self.consume("+")
            return self.unary()
        if self.peek()[0] == "-":
            self.consume("-")
            return -self.unary()
        return self.primary()

    def primary(self) -> float:
        kind, text = self.peek()
        if kind == "NUM":
            self.consume("NUM")
            return float(text)
        if kind == "(":
            self.consume("(")
            val = self.expr()
            self.consume(")")
            return val
        raise CalcError(f"unexpected token {text!r}")


def evaluate(expr: str) -> float:
    if not expr or not expr.strip():
        raise CalcError("empty expression")
    tokens = tokenize(expr)
    return _Parser(tokens).parse()


def format_number(val: float) -> str:
    # BUG 3: does not normalize -0.0 and formats whole floats like 4.0 instead of 4
    if math.isnan(val) or math.isinf(val):
        raise CalcError("non-finite result")
    return f"{val:.6f}".rstrip("0")
