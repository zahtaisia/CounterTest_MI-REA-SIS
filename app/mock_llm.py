"""Заглушка LLM для демо БЕЗ ключей. Знает только задачу «сумма массива» (как в макете фронтенда)."""
import json

from .llm import LLM

_VALIDATOR = """import sys
d = sys.stdin.read().split()
try:
    n = int(d[0]); a = list(map(int, d[1:]))
except Exception:
    sys.exit(1)
if not (1 <= n <= 10**5) or len(a) != n or any(abs(x) > 10**9 for x in a):
    sys.exit(1)
"""

_REFERENCE = """import sys
d = sys.stdin.read().split()
n = int(d[0])
print(sum(map(int, d[1:1 + n])))
"""

_STRESS = """import random, sys
random.seed(int(sys.argv[1]))
n = random.randint(1, 6)
hi = random.choice([5, 100, 10**9])
print(n)
print(' '.join(str(random.randint(-hi, hi)) for _ in range(n)))
"""

_BIG = "print(100000)\nprint(' '.join(['1000000000'] * 100000))\n"


class MockLLM(LLM):
    async def complete(self, prompt: str, system: str = "") -> str:
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            return json.dumps({
                "time_limit_s": 1.0, "constraints": "1<=n<=1e5, |a_i|<=1e9", "checker": "tokens",
                "multiple_answers": False, "validator_code": _VALIDATOR, "reference_code": _REFERENCE})
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": [
                {"name": "n = 1", "rationale": "минимальный размер", "kind": "input", "content": "1\n5\n"},
                {"name": "Отрицательные значения", "rationale": "знак", "kind": "input", "content": "2\n-3 -4\n"},
                {"name": "Максимальные значения (переполнение int)", "rationale": "сумма > 2^31",
                 "kind": "input", "content": "3\n1000000000 1000000000 1000000000\n"},
                {"name": "n = 10^5, максимальные значения", "rationale": "большой тест",
                 "kind": "generator", "content": _BIG}]})
        if task == "TASK=stress":
            return json.dumps({"generator_code": _STRESS})
        if task == "TASK=max_tests":
            return json.dumps({"tests": [{"name": "максимальный размер", "generator_code": _BIG}]})
        if task == "TASK=explain":
            return json.dumps({"explanation": (
                "Сумма накапливается в 32-битном <code>int</code> и переполняется, когда она выходит за "
                "предел примерно в 2·10<sup>9</sup>. Используйте 64-битный тип (<code>long long</code> / "
                "<code>int64</code>).")})
        return "{}"
