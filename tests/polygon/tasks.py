"""Полигон: 10 задач (9 с ошибкой + 1 контрольная без ошибки).

У каждой задачи:
  statement  — условие (то, что получает агент)
  lang/buggy — неверное решение (то, что получает агент)
  correct    — верное решение на Python (ЭТАЛОН для независимой проверки; агент его не видит)
  validate   — проверка, что тест удовлетворяет ограничениям (независимо от агента)
  samples    — допустимые входы, на которых неверное решение даёт верный ответ (ошибка неочевидна)
  witness    — известный контртест (None у контрольной задачи)
  bug        — какой вид ошибки заложен (для отчёта)
"""


def _ints(s):
    try:
        return [int(x) for x in s.split()]
    except ValueError:
        return None


def _v_array(nmax, lim=10**9):
    def v(s):
        t = _ints(s)
        if not t or not (1 <= t[0] <= nmax) or len(t) != t[0] + 1:
            return False
        return all(abs(x) <= lim for x in t[1:])
    return v


def _v_coins(s):
    t = _ints(s)
    if not t or len(t) < 3:
        return False
    k, amount = t[0], t[1]
    coins = t[2:]
    return (1 <= k <= 10 and 1 <= amount <= 1000 and len(coins) == k and len(set(coins)) == k
            and all(1 <= c <= 100 for c in coins) and 1 in coins)


def _v_lower_bound(s):
    t = _ints(s)
    if not t or len(t) < 3:
        return False
    n, x, a = t[0], t[1], t[2:]
    return (1 <= n <= 10**5 and len(a) == n and abs(x) <= 10**9 and all(abs(v) <= 10**9 for v in a)
            and all(a[i] <= a[i + 1] for i in range(n - 1)))


def _v_pairs(s):
    t = _ints(s)
    if not t or len(t) < 3:
        return False
    n, k, a = t[0], t[1], t[2:]
    return 2 <= n <= 5 * 10**5 and len(a) == n and abs(k) <= 2 * 10**9 and all(abs(v) <= 10**9 for v in a)


def _v_tree(s):
    t = _ints(s)
    if not t or not (1 <= t[0] <= 10**5) or len(t) != 1 + 2 * (t[0] - 1):
        return False
    n = t[0]
    parent = list(range(n + 1))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n - 1):
        u, v = t[1 + 2 * i], t[2 + 2 * i]
        if not (1 <= u <= n and 1 <= v <= n):
            return False
        ru, rv = find(u), find(v)
        if ru == rv:
            return False            # цикл — это не дерево
        parent[ru] = rv
    return True


def _v_two(lo_a, hi_a, lo_b, hi_b):
    def v(s):
        t = _ints(s)
        return bool(t) and len(t) == 2 and lo_a <= t[0] <= hi_a and lo_b <= t[1] <= hi_b
    return v


def _v_intervals(s):
    t = _ints(s)
    if not t or not (1 <= t[0] <= 10**5) or len(t) != 1 + 2 * t[0]:
        return False
    return all(0 <= t[1 + 2 * i] <= t[2 + 2 * i] <= 10**9 for i in range(t[0]))


def _pairs_witness():
    n = 500_000
    return f"{n} 1\n" + " ".join(str(i % 1000 + 1) for i in range(n)) + "\n"


def _tree_witness():
    n = 100_000
    return f"{n}\n" + "\n".join(f"{i} {i + 1}" for i in range(1, n)) + "\n"


TASKS = [
    # ------------------------------------------------------------------ 1
    dict(
        id="sum_overflow", title="Сумма массива", bug="WA: переполнение int", lang="cpp",
        statement=r"""Дан массив из n целых чисел. Выведите сумму всех элементов.
Формат ввода: первая строка — n, вторая — n чисел a_i.
Ограничения: 1 ≤ n ≤ 10^5, |a_i| ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''#include <cstdio>
int main() { int n; scanf("%d", &n); int s = 0;
  for (int i = 0; i < n; i++) { int x; scanf("%d", &x); s += x; }
  printf("%d\n", s); }''',
        correct=r'''import sys
d = sys.stdin.read().split()
print(sum(map(int, d[1:1 + int(d[0])])))''',
        validate=_v_array(10**5), samples=["3\n1 2 3\n", "1\n-5\n"],
        witness="3\n1000000000 1000000000 1000000000\n"),
    # ------------------------------------------------------------------ 2
    dict(
        id="max_subarray", title="Максимальная сумма подотрезка", bug="WA: все числа отрицательные", lang="python",
        statement=r"""Дан массив из n целых чисел. Найдите максимальную сумму НЕПУСТОГО подотрезка (подряд идущих элементов).
Формат ввода: первая строка — n, вторая — n чисел a_i.
Ограничения: 1 ≤ n ≤ 10^5, |a_i| ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''import sys
d = sys.stdin.read().split()
n = int(d[0]); a = list(map(int, d[1:1 + n]))
best = cur = 0
for x in a:
    cur = max(0, cur + x)
    best = max(best, cur)
print(best)''',
        correct=r'''import sys
d = sys.stdin.read().split()
n = int(d[0]); a = list(map(int, d[1:1 + n]))
best = cur = a[0]
for x in a[1:]:
    cur = max(x, cur + x)
    best = max(best, cur)
print(best)''',
        validate=_v_array(10**5), samples=["5\n1 -2 3 4 -1\n", "3\n0 5 -1\n"],
        witness="3\n-5 -2 -7\n"),
    # ------------------------------------------------------------------ 3
    dict(
        id="coin_greedy", title="Размен монет", bug="WA: жадный алгоритм неверен", lang="python",
        statement=r"""Даны k номиналов монет (все различны, среди них обязательно есть 1) и сумма S. Монет каждого номинала
неограниченно много. Выведите минимальное количество монет, которым можно набрать ровно S.
Формат ввода: первая строка — k и S, вторая — k номиналов.
Ограничения: 1 ≤ k ≤ 10, 1 ≤ S ≤ 1000, 1 ≤ номинал ≤ 100. Ограничение времени: 1 секунда.""",
        buggy=r'''import sys
d = list(map(int, sys.stdin.read().split()))
k, s = d[0], d[1]
coins = sorted(d[2:2 + k], reverse=True)
cnt = 0
for c in coins:
    cnt += s // c
    s %= c
print(cnt)''',
        correct=r'''import sys
d = list(map(int, sys.stdin.read().split()))
k, s = d[0], d[1]
coins = d[2:2 + k]
INF = 10**9
dp = [0] + [INF] * s
for i in range(1, s + 1):
    for c in coins:
        if c <= i and dp[i - c] + 1 < dp[i]:
            dp[i] = dp[i - c] + 1
print(dp[s])''',
        validate=_v_coins, samples=["3 7\n1 2 5\n", "1 10\n1\n"],
        witness="3 6\n1 3 4\n"),
    # ------------------------------------------------------------------ 4
    dict(
        id="lower_bound", title="Первый элемент не меньше x", bug="WA: граница поиска (ответ n+1)", lang="cpp",
        statement=r"""Дан неубывающий массив из n чисел и число x. Выведите номер (с единицы) первого элемента, не меньшего x.
Если такого элемента нет, выведите n + 1.
Формат ввода: первая строка — n и x, вторая — n чисел.
Ограничения: 1 ≤ n ≤ 10^5, |a_i|, |x| ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''#include <cstdio>
#include <vector>
int main() { int n; long long x; scanf("%d %lld", &n, &x);
  std::vector<long long> a(n); for (auto &v : a) scanf("%lld", &v);
  int lo = 0, hi = n - 1;
  while (lo < hi) { int mid = (lo + hi) / 2; if (a[mid] >= x) hi = mid; else lo = mid + 1; }
  printf("%d\n", lo + 1); }''',
        correct=r'''import sys
from bisect import bisect_left
d = list(map(int, sys.stdin.read().split()))
n, x = d[0], d[1]
print(bisect_left(d[2:2 + n], x) + 1)''',
        validate=_v_lower_bound, samples=["5 3\n1 2 3 4 5\n", "5 0\n1 2 3 4 5\n"],
        witness="3 10\n1 2 3\n"),
    # ------------------------------------------------------------------ 5
    dict(
        id="pairs_sum", title="Пары с заданной суммой", bug="TLE: O(n^2) при n до 5*10^5", lang="cpp",
        statement=r"""Дан массив из n чисел и число k. Посчитайте количество пар индексов i < j, для которых a_i + a_j = k.
Формат ввода: первая строка — n и k, вторая — n чисел.
Ограничения: 2 ≤ n ≤ 5·10^5, |a_i| ≤ 10^9, |k| ≤ 2·10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''#include <cstdio>
#include <vector>
int main() { int n; long long k; scanf("%d %lld", &n, &k);
  std::vector<long long> a(n); for (auto &v : a) scanf("%lld", &v);
  long long cnt = 0;
  for (int i = 0; i < n; i++) for (int j = i + 1; j < n; j++) if (a[i] + a[j] == k) cnt++;
  printf("%lld\n", cnt); }''',
        correct=r'''import sys
from collections import Counter
d = list(map(int, sys.stdin.read().split()))
n, k = d[0], d[1]
c = Counter(); res = 0
for x in d[2:2 + n]:
    res += c[k - x]
    c[x] += 1
print(res)''',
        validate=_v_pairs, samples=["4 5\n1 4 2 3\n", "2 0\n1 1\n"],
        witness=_pairs_witness),
    # ------------------------------------------------------------------ 6
    dict(
        id="tree_depth", title="Глубина дерева", bug="RE: рекурсия на цепочке из 10^5 вершин", lang="python",
        statement=r"""Дано дерево из n вершин, пронумерованных от 1 до n. Выведите наибольшее расстояние (в рёбрах) от вершины 1 до любой вершины.
Формат ввода: первая строка — n, далее n − 1 строк с рёбрами u v.
Ограничения: 1 ≤ n ≤ 10^5, заданный граф — дерево. Ограничение времени: 1 секунда.""",
        buggy=r'''import sys
def main():
    d = sys.stdin.read().split()
    n = int(d[0])
    adj = [[] for _ in range(n + 1)]
    for i in range(n - 1):
        u = int(d[1 + 2 * i]); v = int(d[2 + 2 * i])
        adj[u].append(v); adj[v].append(u)
    def dfs(v, p):
        best = 0
        for w in adj[v]:
            if w != p:
                best = max(best, dfs(w, v) + 1)
        return best
    print(dfs(1, 0))
main()''',
        correct=r'''import sys
from collections import deque
d = sys.stdin.read().split()
n = int(d[0])
adj = [[] for _ in range(n + 1)]
for i in range(n - 1):
    u = int(d[1 + 2 * i]); v = int(d[2 + 2 * i])
    adj[u].append(v); adj[v].append(u)
dist = [-1] * (n + 1); dist[1] = 0
q = deque([1])
while q:
    v = q.popleft()
    for w in adj[v]:
        if dist[w] < 0:
            dist[w] = dist[v] + 1
            q.append(w)
print(max(dist[1:]))''',
        validate=_v_tree, samples=["5\n1 2\n1 3\n3 4\n3 5\n", "1\n"],
        witness=_tree_witness),
    # ------------------------------------------------------------------ 7
    dict(
        id="lcm_overflow", title="НОК двух чисел", bug="WA: a*b переполняет int до расширения", lang="cpp",
        statement=r"""Даны два натуральных числа a и b. Выведите их наименьшее общее кратное.
Формат ввода: одна строка с числами a и b. Ограничения: 1 ≤ a, b ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''#include <cstdio>
int g(int a, int b) { return b ? g(b, a % b) : a; }
int main() { int a, b; scanf("%d %d", &a, &b);
  long long l = a * b / g(a, b);
  printf("%lld\n", l); }''',
        correct=r'''import math
a, b = map(int, input().split())
print(math.lcm(a, b))''',
        validate=_v_two(1, 10**9, 1, 10**9), samples=["4 6\n", "12 18\n"],
        witness="999999937 999999929\n"),
    # ------------------------------------------------------------------ 8
    dict(
        id="nonneg_mod", title="Неотрицательный остаток", bug="WA: отрицательный остаток в C++", lang="cpp",
        statement=r"""Даны целое число a и натуральное m. Выведите остаток от деления a на m в диапазоне от 0 до m − 1.
Формат ввода: одна строка с числами a и m. Ограничения: |a| ≤ 10^9, 1 ≤ m ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''#include <cstdio>
int main() { long long a, m; scanf("%lld %lld", &a, &m); printf("%lld\n", a % m); }''',
        correct=r'''a, m = map(int, input().split())
print(a % m)''',
        validate=_v_two(-10**9, 10**9, 1, 10**9), samples=["7 3\n", "10 5\n"],
        witness="-7 3\n"),
    # ------------------------------------------------------------------ 9 (контрольная — без ошибки)
    dict(
        id="max_element", title="Максимум массива (КОНТРОЛЬНАЯ, без ошибки)", bug="нет — решение верное", lang="python",
        statement=r"""Дан массив из n целых чисел. Выведите наибольший элемент.
Формат ввода: первая строка — n, вторая — n чисел a_i.
Ограничения: 1 ≤ n ≤ 10^5, |a_i| ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''import sys
d = sys.stdin.read().split()
n = int(d[0])
print(max(map(int, d[1:1 + n])))''',
        correct=r'''import sys
d = sys.stdin.read().split()
n = int(d[0])
print(max(map(int, d[1:1 + n])))''',
        validate=_v_array(10**5), samples=["3\n-5 -2 -7\n", "1\n0\n", "2\n1000000000 -1000000000\n"],
        witness=None),
    # ------------------------------------------------------------------ 10
    dict(
        id="segments_union", title="Компоненты объединения отрезков", bug="WA: отрезки, касающиеся в точке, считаются разными", lang="python",
        statement=r"""Даны n замкнутых отрезков [l, r] на числовой прямой. Отрезки, имеющие хотя бы одну общую точку (в том числе
касающиеся концами), объединяются. Выведите количество компонент связности объединения.
Формат ввода: первая строка — n, далее n строк с числами l и r.
Ограничения: 1 ≤ n ≤ 10^5, 0 ≤ l ≤ r ≤ 10^9. Ограничение времени: 1 секунда.""",
        buggy=r'''import sys
d = sys.stdin.read().split()
n = int(d[0])
seg = sorted((int(d[1 + 2 * i]), int(d[2 + 2 * i])) for i in range(n))
cnt = 0; cur = None
for l, r in seg:
    if cur is None or l >= cur:
        cnt += 1; cur = r
    else:
        cur = max(cur, r)
print(cnt)''',
        correct=r'''import sys
d = sys.stdin.read().split()
n = int(d[0])
seg = sorted((int(d[1 + 2 * i]), int(d[2 + 2 * i])) for i in range(n))
cnt = 0; cur = None
for l, r in seg:
    if cur is None or l > cur:
        cnt += 1; cur = r
    else:
        cur = max(cur, r)
print(cnt)''',
        validate=_v_intervals, samples=["3\n1 5\n2 3\n7 8\n", "1\n4 4\n"],
        witness="2\n1 2\n2 3\n"),
]
