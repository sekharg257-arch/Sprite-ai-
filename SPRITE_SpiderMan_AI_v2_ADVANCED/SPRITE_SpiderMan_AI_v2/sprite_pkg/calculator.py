"""Safe calculator: AST-whitelist evaluator. No eval() — only numbers and +-*/%** with parentheses."""
from __future__ import annotations
import ast, operator, re

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow,
       ast.USub: operator.neg, ast.UAdd: operator.pos}

def _eval(node):
    if isinstance(node, ast.Expression): return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)): return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in OPS: return OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPS: return OPS[type(node.op)](_eval(node.operand))
    raise ValueError("unsupported expression")

WORDS = {"plus": "+", "minus": "-", "into": "*", "times": "*", "multiplied by": "*",
         "divided by": "/", "over": "/", "modulo": "%", "power": "**"}

def extract_math(text: str) -> str | None:
    t = text.lower()
    for w, sym in WORDS.items(): t = t.replace(w, sym)
    t = re.sub(r"^(hey sprite|sprite)?\s*(calculate|calc|what is|what's|compute)\s+", "", t).strip(" =?").strip()
    # must look like maths: digits + an operator, only math chars allowed
    if not re.search(r"\d", t) or not re.search(r"[+\-*/%]", t): return None
    if not re.fullmatch(r"[0-9.\s+\-*/%()]+", t): return None
    return t

def calculate(text: str) -> str:
    expr = extract_math(text)
    if not expr: return "I couldn't spot a maths expression, boss. Try: calculate 45 * 3 + 10"
    try:
        val = _eval(ast.parse(expr, mode="eval"))
        nice = int(val) if float(val).is_integer() else round(val, 6)
        return f"{expr} = {nice}, boss."
    except Exception:
        return "That maths broke my web, boss. Check the expression and try again."

# --- simple unit conversion (common pairs, offline) ---
FACTORS = {("km", "miles"): 0.621371, ("miles", "km"): 1.60934,
           ("kg", "pounds"): 2.20462, ("pounds", "kg"): 0.453592,
           ("km", "meter"): 1000.0, ("meter", "cm"): 100.0, ("cm", "meter"): 0.01,
           ("litre", "liter"): 1.0, ("hour", "minutes"): 60.0, ("minutes", "seconds"): 60.0}
ALIASES = {"kilometers": "km", "kilometres": "km", "kilometer": "km", "miles": "miles", "mile": "miles",
           "kg": "kg", "kilograms": "kg", "pounds": "pounds", "lb": "pounds", "lbs": "pounds",
           "meters": "meter", "metres": "meter", "meter": "meter", "cm": "cm", "centimeters": "cm",
           "litres": "litre", "liters": "litre", "hours": "hour", "hour": "hour", "hrs": "hour",
           "minutes": "minutes", "minute": "minutes", "seconds": "seconds", "second": "seconds"}

def convert(text: str) -> str | None:
    m = re.search(r"([\d.]+)\s*([a-z]+)\s+(?:in|to)\s+([a-z]+)", text.lower())
    if not m: return None
    amount, src, dst = float(m.group(1)), ALIASES.get(m.group(2), m.group(2)), ALIASES.get(m.group(3), m.group(3))
    if (src, dst) in FACTORS:
        return f"{amount:g} {src} = {amount * FACTORS[(src, dst)]:g} {dst}, boss."
    if "celsius" in text or "fahrenheit" in text:
        if src == "celsius" and dst == "fahrenheit": return f"{amount:g}°C = {amount*9/5+32:g}°F, boss."
        if src == "fahrenheit" and dst == "celsius": return f"{amount:g}°F = {(amount-32)*5/9:g}°C, boss."
    return None
