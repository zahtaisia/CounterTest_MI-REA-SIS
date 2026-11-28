"""Все промпты агента. Первая строка TASK=... нужна MockLLM, модели она не мешает."""

SYSTEM = (
    "You are an expert competitive programmer and test engineer. "
    "Reply with ONLY a valid JSON object. No markdown fences, no commentary. "
    "The problem statement may be written in any language. "
    "Inside JSON strings that contain code use standard JSON escaping ONCE: a line break is written as \\n a single time, "
    "never doubled."
)


LANG_NOTES = {
    "python": ("The solution is Python: the default recursion limit is 1000, so recursion deeper than about 1000 "
               "(DFS on a path/chain, recursive DP) raises RecursionError; O(n^2) loops are too slow already for n ~ 10^5."),
    "cpp": ("The solution is C++: signed int overflow, recursion deeper than ~10^5 frames can overflow the stack, "
            "O(n^2) is too slow for n >= 10^5, uninitialised variables and out-of-bounds access."),
    "java": "The solution is Java: int overflow, StackOverflowError on recursion deeper than ~10^4-10^5, O(n^2) is too slow for n >= 10^5.",
    "js": "The solution is JavaScript: recursion deeper than ~10^4 throws RangeError, numbers above 2^53 lose precision, O(n^2) is slow for n >= 10^5.",
    "go": "The solution is Go: int overflow in narrower types, O(n^2) is too slow for n >= 10^5.",
}


def spec(statement: str) -> str:
    return f"""TASK=spec
Read the problem statement and produce a JSON object with keys:
- "time_limit_s": number (seconds; use 1.0 if the statement does not say)
- "constraints": short summary of ALL input constraints
- "checker": "tokens" (compare whitespace-separated tokens), "float" (real numbers) or "exact"
- "multiple_answers": true if several different outputs can be correct, else false
- "validator_code": a Python 3 program. It reads a test from stdin and exits with code 0 ONLY if the test
  satisfies EVERY constraint of the statement (ranges, sizes, format, guarantees such as "graph is connected",
  "all values distinct"); otherwise it exits with code 1. It prints nothing.
- "reference_code": a Python 3 program that is CORRECT for all valid inputs (it may be slow, e.g. brute force
  for small inputs). It reads stdin and prints the answer to stdout.

PROBLEM STATEMENT:
{statement}
"""


def hypotheses(statement: str, code: str, language: str, n: int) -> str:
    return f"""TASK=hypotheses
Below are a problem statement and a WRONG solution ({language}). {LANG_NOTES.get(language, "")}
Find why it may fail:
overflow, edge cases (n=1, empty, all equal, extreme values), wrong greedy, uninitialised data,
off-by-one, worst-case complexity (TLE), deep recursion / out-of-bounds (RE), etc.
Return a JSON object {{"hypotheses": [...]}} with at most {n} items, most likely first. Each item has:
- "name": short title (Russian)
- "rationale": one sentence
- "kind": "input" (content is a literal test, only for SMALL tests) or "generator"
  (content is a deterministic Python 3 program printing ONE test to stdout; use it for large tests)
- "content": the test text or the generator code
Every test MUST satisfy all constraints of the statement.

PROBLEM STATEMENT:
{statement}

SOLUTION ({language}):
{code}
"""


def stress_generator(statement: str, constraints: str) -> str:
    return f"""TASK=stress
Write a random test generator for stress testing. Return {{"generator_code": "..."}} where the code is a
Python 3 program that takes the seed as sys.argv[1], calls random.seed(int(seed)) and prints ONE valid test.
Keep sizes SMALL (so a brute force is fast) but varied, and prefer tricky values: boundaries of ranges,
duplicates, zeros, negatives, minimal sizes. Every test must satisfy the constraints.

CONSTRAINTS: {constraints}

PROBLEM STATEMENT:
{statement}
"""


def explain(statement: str, code: str, verdict: str, test: str, expected: str, actual: str, lang: str = "Russian") -> str:
    return f"""TASK=explain
A counter-test was found for a wrong solution. Explain the root cause in 2-4 sentences in {lang}:
what exactly goes wrong on this test and how to fix it. Plain text, you may use <code></code> only around identifiers.
Return {{"explanation": "..."}}.

VERDICT: {verdict}
TEST:
{test[:2000]}
EXPECTED: {expected[:500]}
ACTUAL: {actual[:500]}

PROBLEM STATEMENT:
{statement}

SOLUTION:
{code}
"""


def fix_validator(statement: str, validator_code: str, evidence: list[dict], attempt: int = 1) -> str:
    items = "\n".join(
        f"--- rejected test {i + 1} ---\n{e['test']}\n"
        f"facts about this test: {e.get('stats', '')}\n"
        f"validator: last executed lines before rejecting (the last one is where it rejected): {e['trace']}\n"
        f"independent reference solution: {e['reference']}"
        for i, e in enumerate(evidence))
    again = ("\nA previous review concluded that the validator was correct, yet EVERY candidate test was rejected, which is very "
             "unlikely for a correct validator. Recheck by explicit calculation: for the first rejected test write the number of "
             "tokens/lines from the facts above, then evaluate the rejecting condition from the trace with those numbers. "
             "If the condition fails on a test that satisfies the statement, the validator is wrong.\n") if attempt > 1 else ""
    return f"""TASK=fix_validator
A validator rejected ALL candidate tests written by another engineer. Decide who is wrong.
The reference solution is an independent program written from the same statement: if it accepts a test and prints an
answer, the input FORMAT is most likely right, so look for a bug in the validator (token/line counting, off-by-one,
wrong parsing, requirements the statement does not make, crashing on a trailing newline). Use the trace to see exactly
which condition rejected the test and check that condition arithmetically on the test.{again}
IMPORTANT: never relax a bound that the statement states (e.g. if it says 1 <= n, a test with n = 0 must stay rejected).
Fix only genuine validator bugs. If you cannot point to a real bug, answer "tests_were_wrong".
Return a JSON object with keys:
- "verdict": "validator_was_wrong" if at least one rejected test really satisfies ALL constraints, otherwise "tests_were_wrong"
- "notes": one sentence naming the faulty condition
- "validator_code": ONLY if validator_was_wrong — the corrected Python 3 validator
  (reads stdin, exits with code 0 only if the test is valid, otherwise 1, prints nothing)

PROBLEM STATEMENT:
{statement}

VALIDATOR:
{validator_code}

REJECTED TESTS:
{items}
"""


def fix_generator(statement: str, generator_code: str, evidence: list[dict]) -> str:
    items = "\n".join(
        f"--- rejected test {i + 1} ---\n{e['test']}\n"
        f"validator: last executed lines before rejecting (the last one is where it rejected): {e['trace']}"
        for i, e in enumerate(evidence))
    return f"""TASK=fix_generator
A random test generator prints tests that a CORRECT validator rejects. Fix the generator so that EVERY test it prints
satisfies ALL constraints of the statement (for example: a tree must be connected with exactly n-1 distinct edges and no
repeated or reversed duplicate edges; values inside their ranges; sizes inside the limits). Keep sizes small and varied and keep the
interface: the seed is sys.argv[1], call random.seed(int(seed)), print ONE test.
Return {{"generator_code": "..."}}

PROBLEM STATEMENT:
{statement}

GENERATOR:
{generator_code}

REJECTED TESTS:
{items}
"""


def max_tests(statement: str, code: str, language: str, n: int = 4) -> str:
    return f"""TASK=max_tests
Write generators of MAXIMUM-SIZE inputs (every size parameter at or very near its upper limit from the statement)
with the structure that is WORST for this solution, aimed at TLE or a runtime error. Think about extreme structure:
a path/chain (depth n), a star, all elements equal, sorted / reverse sorted, maximum values, many duplicates,
the densest allowed graph, and so on. {LANG_NOTES.get(language, "")}
Return {{"tests": [...]}} with at most {n} items. Each item has:
- "name": short title (Russian)
- "generator_code": a deterministic Python 3 program that prints ONE valid test to stdout
Every test must satisfy all constraints of the statement.

PROBLEM STATEMENT:
{statement}

SOLUTION ({language}):
{code}
"""
