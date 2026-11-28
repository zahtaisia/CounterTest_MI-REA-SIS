"""Диагностика: почему скомпилированная программа зависает? Сравнивает способы запуска.
   python3 tests/diag_sandbox.py"""
import subprocess, sys, tempfile, time
from pathlib import Path

CPP = '#include <iostream>\nint main(){int n;std::cin>>n;std::cout<<n<<std::endl;}\n'
wd = Path(tempfile.mkdtemp())
(wd / "a.cpp").write_text(CPP)
c = subprocess.run(["g++", "-O2", "-std=c++17", "-o", str(wd / "a"), str(wd / "a.cpp")], capture_output=True)
if c.returncode:
    sys.exit("не компилируется:\n" + c.stderr.decode())
prog = str(wd / "a")

def run(label, cmd):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, input=b"7\n", capture_output=True, timeout=5)
        print(f"{label:34} код={p.returncode} вывод={p.stdout.strip()!r} {time.time()-t0:.2f} c  {p.stderr.decode()[:60]!r}")
    except subprocess.TimeoutExpired:
        print(f"{label:34} ЗАВИС (>5 c)")

run("напрямую", [prog])
run("напрямую ещё раз", [prog])
for name, ul in [("sh без лимитов", ""), ("sh + ulimit -c 0", "ulimit -c 0;"),
                 ("sh + ulimit -f 31250", "ulimit -f 31250;"), ("sh + ulimit -v 262144", "ulimit -v 262144;")]:
    run(name, ["/bin/sh", "-c", ul + ' exec "$@"', "sh", prog])