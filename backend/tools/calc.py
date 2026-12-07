"""Sums, unit conversion and money conversion. The model never does arithmetic itself.

SUMS are NEVER run with eval(). The text is parsed into a tree (ast.parse) and walked by
_walk(), which knows only: numbers, + - * / ** %, brackets, a minus sign and sqrt().
Anything else (a name, an attribute, another function) is refused.

MONEY comes from open.er-api.com (ExchangeRate-API's free "open access" address: no key,
updated once a day, includes the Gulf currencies). Only the word "USD" is sent: your amounts
never leave the PC. The rates are kept in data/fx_rates.json. Offline, rates up to 7 days
old are used WITH their date; older than that, DAS says it cannot, and never guesses.
Rates by Exchange Rate API: https://www.exchangerate-api.com
"""

import ast
import json
import math
import operator
import re
import time
from datetime import datetime

import requests

from backend import config
from backend.tools.base import Tool, ToolError

# ---------- sums ----------
MAX_EXPRESSION_CHARS = 200
MAX_EXPONENT = 100
MAX_RESULT = 10 ** 100
_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_NOT_A_SUM = ("That is not a sum Sahayi can work out. Use numbers with + - * / ** % ( ) and sqrt() "
              "only. A percentage is written x*18/100.")

# "2.5 lakh" and "1 crore 20 lakh" are how amounts are said here.
_WORD_VALUES = (("lakh", 100_000), ("lac", 100_000), ("ലക്ഷം", 100_000), ("crore", 10_000_000),
                ("കോടി", 10_000_000), ("thousand", 1_000), ("million", 1_000_000),
                ("billion", 1_000_000_000))
_NUMBER = r"\d+(?:\.\d+)?"
_WORD = "(?:" + "|".join(word for word, _ in _WORD_VALUES) + ")s?"
_NUMBER_WORD = re.compile(rf"({_NUMBER})\s*({_WORD})(?![a-z])", re.IGNORECASE)
_NUMBER_WORDS = re.compile(rf"(?:{_NUMBER}\s*{_WORD}(?![a-z])\s*(?:and\s+)?)+", re.IGNORECASE)


def _value_of(word):
    word = word.lower()
    return next(value for name, value in _WORD_VALUES if word in (name, name + "s"))


def _expand_number_words(text):
    """"1 crore 20 lakh" -> "(1*10000000+20*100000)"."""
    def one_run(found):
        parts = [f"{number}*{_value_of(word)}" for number, word in _NUMBER_WORD.findall(found[0])]
        return "(" + "+".join(parts) + ")"
    return _NUMBER_WORDS.sub(one_run, text)


def _tidy_expression(text):
    text = text.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)          # "2,450" and "1,00,000"
    return _expand_number_words(text).strip()


def _walk(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = node.value
    elif isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _walk(node.left), _walk(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise ToolError(f"The power is too big (the limit is {MAX_EXPONENT}).")
        value = _OPERATORS[type(node.op)](left, right)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = -_walk(node.operand) if isinstance(node.op, ast.USub) else _walk(node.operand)
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt"
          and len(node.args) == 1 and not node.keywords):
        value = math.sqrt(_walk(node.args[0]))
    else:
        raise ToolError(_NOT_A_SUM)
    # Checked after EVERY step, so a number can never grow without limit.
    if isinstance(value, complex) or not abs(value) <= MAX_RESULT:     # "not <=" also stops nan
        raise ToolError("The result is too big, or not an ordinary number.")
    return value


def work_out(expression):
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise ToolError("That sum is too long.")
    try:
        return _walk(ast.parse(_tidy_expression(expression), mode="eval").body)
    except ZeroDivisionError:
        raise ToolError("You cannot divide by zero.") from None
    except OverflowError:
        raise ToolError("The result is too big.") from None
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ToolError(_NOT_A_SUM) from None


def tidy(value):
    """A number the way you would say it: no float noise, lakh and crore for big ones."""
    if abs(value) >= 1e15:
        return f"{float(value):.6g}"
    if abs(value - round(value)) < 1e-9:
        text = str(round(value))
    else:
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        if text in ("0", "-0"):
            text = f"{value:.4g}"
    for size, word in ((10_000_000, "crore"), (100_000, "lakh")):
        if abs(value) >= size:
            return f"{text} ({round(value / size, 2):g} {word})"
    return text


def calculate(expression):
    return f"{expression.strip()} = {tidy(work_out(expression))}"


# ---------- units ----------
# Each kind of unit has one base (metre, gram, litre, square metre...). A unit's number is how
# many base units it is. To convert: amount * from / to.
_UNITS = {
    "length": {"mm": 0.001, "millimetre": 0.001, "millimeter": 0.001, "cm": 0.01, "centimetre": 0.01,
               "centimeter": 0.01, "m": 1, "metre": 1, "meter": 1, "km": 1000, "kilometre": 1000,
               "kilometer": 1000, "inch": 0.0254, "inches": 0.0254, "in": 0.0254, "foot": 0.3048,
               "feet": 0.3048, "ft": 0.3048, "yard": 0.9144, "yd": 0.9144, "mile": 1609.344,
               "mi": 1609.344, "nautical mile": 1852},
    "mass": {"mg": 0.001, "milligram": 0.001, "g": 1, "gram": 1, "kg": 1000, "kilogram": 1000,
             "kilo": 1000, "tonne": 1_000_000, "ton": 1_000_000, "quintal": 100_000,
             "pound": 453.59237, "lb": 453.59237, "lbs": 453.59237, "ounce": 28.349523125,
             "oz": 28.349523125},
    "volume": {"ml": 0.001, "millilitre": 0.001, "milliliter": 0.001, "l": 1, "litre": 1, "liter": 1,
               "gallon": 3.785411784, "cup": 0.2365882365, "tablespoon": 0.01478676, "tbsp": 0.01478676,
               "teaspoon": 0.00492892, "tsp": 0.00492892, "fl oz": 0.02957353, "fluid ounce": 0.02957353},
    # "cent" is the land measure used in Kerala (1/100 acre), not money.
    "area": {"sq m": 1, "square metre": 1, "square meter": 1, "sq ft": 0.09290304,
             "square foot": 0.09290304, "square feet": 0.09290304, "sqft": 0.09290304,
             "sq km": 1_000_000, "square kilometre": 1_000_000, "square kilometer": 1_000_000,
             "cent": 40.468564224, "acre": 4046.8564224, "hectare": 10_000},
    "speed": {"m/s": 1, "metres per second": 1, "km/h": 1 / 3.6, "kmph": 1 / 3.6, "kph": 1 / 3.6,
              "kilometres per hour": 1 / 3.6, "kilometers per hour": 1 / 3.6, "mph": 0.44704,
              "miles per hour": 0.44704, "knot": 0.514444},
    "data": {"byte": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4,
             "kilobyte": 1024, "megabyte": 1024 ** 2, "gigabyte": 1024 ** 3, "terabyte": 1024 ** 4},
    "time": {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400,
             "week": 604800},
}
_TEMPERATURES = {"c": "C", "celsius": "C", "centigrade": "C", "degrees celsius": "C",
                 "f": "F", "fahrenheit": "F", "degrees fahrenheit": "F", "k": "K", "kelvin": "K"}


def _unit(name):
    """(kind, size in base units), or None if this is not a unit we know."""
    name = " ".join(name.lower().replace(".", "").replace("°", "").split())
    # also try without a plural "s": "cents", "acres", "square metres"
    for candidate in (name, name[:-1] if name.endswith("s") else name):
        if candidate in _TEMPERATURES:
            return "temperature", _TEMPERATURES[candidate]
        for kind, units in _UNITS.items():
            if candidate in units:
                return kind, units[candidate]
    return None


def _temperature(amount, source, target):
    celsius = {"C": amount, "F": (amount - 32) * 5 / 9, "K": amount - 273.15}[source]
    return {"C": celsius, "F": celsius * 9 / 5 + 32, "K": celsius + 273.15}[target]


# ---------- money ----------
FX_URL = "https://open.er-api.com/v6/latest/USD"
FX_TIMEOUT_SECONDS = 5
FX_MIN_CACHE_SECONDS = 12 * 3600
FX_MAX_AGE_SECONDS = 7 * 86400
FX_OFFLINE_TEXT = "I can't get exchange rates without the internet."
_CURRENCY_WORDS = {"rupee": "INR", "indian rupee": "INR", "dollar": "USD", "us dollar": "USD",
                   "euro": "EUR", "dirham": "AED", "riyal": "SAR", "saudi riyal": "SAR",
                   "qatari riyal": "QAR", "dinar": "KWD", "kuwaiti dinar": "KWD", "omani rial": "OMR",
                   "pound": "GBP", "pound sterling": "GBP", "british pound": "GBP", "yen": "JPY"}


def _currency(name):
    """A 3-letter currency code, or None."""
    name = " ".join(name.lower().split())
    for candidate in (name, name[:-1] if name.endswith("s") else name):
        if candidate in _CURRENCY_WORDS:
            return _CURRENCY_WORDS[candidate]
    return name.upper() if len(name) == 3 and name.isascii() and name.isalpha() else None


def _fetch_rates():
    response = requests.get(FX_URL, timeout=FX_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()
    if data["result"] != "success":
        raise ValueError("the rate service did not succeed")
    return {"fetched": time.time(), "updated": float(data["time_last_update_unix"]),
            "next": float(data["time_next_update_unix"]),
            "rates": {code: float(rate) for code, rate in data["rates"].items() if float(rate) > 0}}


def _saved_rates():
    try:
        saved = json.loads(config.FX_CACHE_FILE.read_text(encoding="utf-8"))
        return {"fetched": float(saved["fetched"]), "updated": float(saved["updated"]),
                "next": float(saved["next"]), "rates": dict(saved["rates"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_rates(rates):
    try:
        config.FX_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.FX_CACHE_FILE.write_text(json.dumps(rates), encoding="utf-8")
    except OSError as e:
        print(f"[DAS] Could not save the exchange rates: {e}")


def fx_rates():
    """(rates, offline). Kept until the service's next update, and at least 12 hours."""
    saved = _saved_rates()
    if saved and time.time() < max(saved["next"], saved["fetched"] + FX_MIN_CACHE_SECONDS):
        return saved, False
    try:
        fresh = _fetch_rates()
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        if saved and time.time() - saved["updated"] <= FX_MAX_AGE_SECONDS:
            return saved, True
        raise ToolError(FX_OFFLINE_TEXT) from None
    _save_rates(fresh)
    return fresh, False


_MONTHS_ML = ("ജനുവരി", "ഫെബ്രുവരി", "മാർച്ച്", "ഏപ്രിൽ", "മേയ്", "ജൂൺ", "ജൂലൈ", "ഓഗസ്റ്റ്",
              "സെപ്റ്റംബർ", "ഒക്ടോബർ", "നവംബർ", "ഡിസംബർ")


def rate_date_line(updated, offline, lang):
    """The sentence DAS itself says after a money answer."""
    day = datetime.fromtimestamp(updated)
    if lang == "ml-IN":
        date_text = f"{_MONTHS_ML[day.month - 1]} {day.day}"
        if offline:
            return f"നിരക്ക് സേവനം കിട്ടിയില്ല, അതുകൊണ്ട് ഇത് {date_text}-ലെ നിരക്ക് പ്രകാരമാണ്."
        return f"ഇത് {date_text}-ലെ വിനിമയ നിരക്ക് പ്രകാരമാണ്."
    date_text = f"{day.day} {day:%B}"
    if offline:
        return f"I couldn't reach the rate service, so that's using rates from {date_text}."
    return f"That's using the exchange rate of {date_text}."


def _money(amount, source, target, ctx=None):
    table, offline = fx_rates()
    rates = table["rates"]
    for code in (source, target):
        if code not in rates:
            raise ToolError(f"There is no exchange rate for {code}.")
    result = amount / rates[source] * rates[target]
    line = f"{tidy(amount)} {source} = {tidy(round(result, 2))} {target}"
    if ctx is not None and ctx.say_after is not None:
        ctx.say_after(rate_date_line(table["updated"], offline, ctx.lang))
        return f"{line}. Sahayi itself says the date of the rate after your answer, so do not mention it."
    # Nobody to say it (tests): the date goes into the result.
    return f"{line}. {rate_date_line(table['updated'], offline, 'en-IN')}"


# ---------- the converter ----------
def convert(value, from_unit, to_unit, ctx=None):
    amount = work_out(value) if isinstance(value, str) else value      # "2 lakh" works too
    if not abs(amount) <= MAX_RESULT:
        raise ToolError("That number is too big.")
    source, target = _unit(from_unit), _unit(to_unit)
    if source and target and source[0] == target[0]:
        if source[0] == "temperature":
            result = _temperature(amount, source[1], target[1])
        else:
            result = amount * source[1] / target[1]
        return f"{tidy(amount)} {from_unit} = {tidy(result)} {to_unit}."
    # Not a pair of the same kind: is it money? ("pounds to rupees": pounds are money here)
    money_from, money_to = _currency(from_unit), _currency(to_unit)
    if money_from and money_to:
        return _money(amount, money_from, money_to, ctx)
    raise ToolError(f"Sahayi cannot convert {from_unit} to {to_unit}.")


TOOLS = [
    Tool(
        name="calculate", group="calc", risk="read", icon="pc", func=calculate,
        description=("Do arithmetic exactly; never work a sum out yourself. expression: numbers with "
                     "+ - * / ** % (remainder), brackets and sqrt(). '15 percent of 2400' is "
                     "2400*15/100. lakh and crore are allowed."),
        parameters={"type": "object", "properties": {
            "expression": {"type": "string", "maxLength": MAX_EXPRESSION_CHARS}},
            "required": ["expression"]},
        describe=lambda a: "Work out a sum",
    ),
    Tool(
        name="convert", group="calc", risk="read", icon="pc", func=convert, wants_ctx=True,
        # "How many cents is 2 acres?" was searched on the web, then (when the description gave the
    # factor) worked out by the model itself: say that cent is land, never what it is worth.
        description=("Convert units or money, never by web search. Call it even when you know the answer. "
                     "Units in English (km, kg, celsius, sq ft; land in cent and acre, as in Kerala); "
                     "currencies as 3-letter codes (INR, AED, USD)."),
        parameters={"type": "object", "properties": {
            "value": {"type": ["number", "string"], "maxLength": 60},
            "from_unit": {"type": "string", "maxLength": 40},
            "to_unit": {"type": "string", "maxLength": 40}},
            "required": ["value", "from_unit", "to_unit"]},
        describe=lambda a: "Convert a value",
    ),
]
