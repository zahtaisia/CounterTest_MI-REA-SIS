"""Regression coverage for author references, strict verdicts, storage and export.

    python -m pytest tests/test_contest_regressions.py -q
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import importlib.util
import json
import math
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import Context, ParseStep, ExhaustiveTupleStep, VerifyStep
from app.checker import compare, tournament_input, tournament_valid, file_manager_valid, file_manager_costs, file_manager_input
from app.config import settings
from app.dataset import load_dataset
from app.jobs import JobManager
from app.llm import LLM, LLMQuotaError
from app.sandbox import RunResult
from app import sandbox
from app.submission import build_submission


async def discard(event):
    pass


@pytest.fixture(autouse=True)
def short_budget(monkeypatch):
    monkeypatch.setattr(settings, "stress_max_iters", 0)
    monkeypatch.setattr(settings, "stress_seconds", 0)
    monkeypatch.setattr(settings, "allow_unvalidated", False)


@pytest.mark.parametrize("actual", ["nan", "NaN", "+inf", "-inf", "1e999"])
def test_nonfinite_output_is_never_accepted(actual):
    assert not compare("1", actual, "float")


@pytest.mark.parametrize("eps", [-1, math.nan, math.inf])
def test_invalid_epsilon(eps):
    with pytest.raises(ValueError):
        compare("1", "1", "float", eps)


def test_numeric_tolerance_and_tokens():
    assert compare("1000000", "1000000.5", "float", 1e-6)
    assert not compare("1000000", "1000002", "float", 1e-6)
    assert compare("YES 1\n", "YES\n1", "tokens")
    assert not compare("1", "1 2", "float")


TOURNAMENT = "4\n3 3 3 3\n"
DRAW_TABLE = "0 1 1 1\n1 0 1 1\n1 1 0 1\n1 1 1 0\n"
OTHER_TABLE = "0 2 0 1\n0 0 2 1\n2 0 0 1\n1 1 1 0\n"


def test_multiple_tournament_answers():
    assert tournament_valid(TOURNAMENT, DRAW_TABLE)
    assert tournament_valid(TOURNAMENT, OTHER_TABLE)
    assert DRAW_TABLE != OTHER_TABLE


FM_INPUT="6\na\nb\nc\nd\ne\nf\n4\n4 3 1 6\n"
FM_REFERENCE="2\nAlt\nd\n1\nup\n2\nAlt\na\n1\nup\n"
FM_ALTERNATIVE="2\nAlt\nd\n1\nup\n2\nup\nup\n1\nup\n"


def test_file_manager_accepts_different_optimal_routes():
    assert file_manager_valid(FM_INPUT,FM_REFERENCE,FM_ALTERNATIVE)
    assert file_manager_costs(FM_INPUT,FM_REFERENCE)==[2,1,2,1]


@pytest.mark.parametrize("output",[
    FM_ALTERNATIVE+" up", FM_ALTERNATIVE.replace("2\nAlt\nd", "2\nAlt\na",1),
    FM_REFERENCE.replace("2\nAlt\nd", "3\ndown\ndown\ndown",1),
    FM_REFERENCE.replace("Alt\nd", "d\nd",1), FM_REFERENCE.replace("Alt\nd", "Alt\nAlt",1),
    FM_REFERENCE.replace("2\nAlt\nd", "-1",1), "",
])
def test_file_manager_rejects_bad_or_nonoptimal_routes(output):
    assert not file_manager_valid(FM_INPUT,FM_REFERENCE,output)


def test_file_manager_zero_moves_and_alt_nearest_match():
    assert file_manager_valid("1\na\n2\n1 1\n","0\n0\n","0 0")
    inp="6\naa\nb\nc\nab\nd\ne\n1\n4\n"
    # Alt+a does not move away from the current aa; a two-letter prefix is needed.
    assert file_manager_costs(inp,"2 Alt a") is None
    assert file_manager_costs(inp,"3 Alt a b")==[3]


@pytest.mark.parametrize("output", [
    "", DRAW_TABLE + "0 0 0 0\n", DRAW_TABLE.replace("0 1", "1 1", 1),
    DRAW_TABLE.replace("0 1", "0 3", 1), DRAW_TABLE.replace("0 1", "0 nan", 1),
    "0 2 1 0\n2 0 1 0\n1 1 0 1\n0 1 2 0\n",  # row sums pass, match symmetry fails
    DRAW_TABLE.replace("\n", " "),
])
def test_bad_tournament_tables(output):
    assert not tournament_valid(TOURNAMENT, output)


def test_tournament_score_validation_against_exhaustive_small_tournaments():
    for n in range(1, 5):
        feasible = set()
        edges = list(itertools.combinations(range(n), 2))
        for points in itertools.product(range(3), repeat=len(edges)):
            scores = [0] * n
            for (i, j), p in zip(edges, points):
                scores[i] += p
                scores[j] += 2 - p
            feasible.add(tuple(sorted(scores, reverse=True)))
        for scores in itertools.combinations_with_replacement(range(2 * n - 1), n):
            ordered = tuple(reversed(scores))
            inp = f"{n}\n" + " ".join(map(str, ordered)) + "\n"
            assert (tournament_input(inp) is not None) == (ordered in feasible)


class StubProgram:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def run(self, *args):
        self.calls += 1
        return self.result


@pytest.mark.parametrize("ref_status,bug_status", list(itertools.product(["re", "tle"], ["ok", "re", "tle"])))
def test_failed_reference_blocks_all_verdicts(tmp_path, ref_status, bug_status):
    ctx = Context(language="python", statement="s", code="pass", llm=LLM(), workdir=tmp_path, emit=discard)
    ctx.validator = StubProgram(RunResult("ok"))
    ctx.reference = StubProgram(RunResult(ref_status))
    ctx.buggy = StubProgram(RunResult(bug_status, stdout="wrong"))
    assert asyncio.run(ctx.evaluate("1\n")).kind == "no_ref"
    assert ctx.buggy.calls == 0


def test_invalid_reference_tournament_answer_blocks_claim(tmp_path):
    ctx = Context(language="python", statement="s", code="pass", llm=LLM(), workdir=tmp_path, emit=discard)
    ctx.spec = {"checker": "tournament", "multiple_answers": True}
    ctx.validator = StubProgram(RunResult("ok"))
    ctx.reference = StubProgram(RunResult("ok", stdout="0"))
    ctx.buggy = StubProgram(RunResult("re"))
    assert asyncio.run(ctx.evaluate(TOURNAMENT)).kind == "no_ref"
    assert ctx.buggy.calls == 0


@pytest.mark.parametrize("bad_field", ["validator_code", "reference_code"])
def test_null_generated_program_is_rejected(tmp_path, bad_field):
    class NullProgramLLM(LLM):
        async def complete(self, prompt, system=""):
            return json.dumps({"validator_code": "pass", "reference_code": "print(5)", bad_field: None})

    async def run():
        mgr = JobManager(NullProgramLLM(), storage_dir=tmp_path)
        job = await mgr.wait(mgr.create("python", "sum", "print(0)"))
        await mgr.drain()
        assert job.status == "error" and not job.result
    asyncio.run(run())


class FixtureLLM(LLM):
    def __init__(self, inp="1\n5\n", checker="tokens"):
        self.inp, self.checker, self.parse_calls = inp, checker, 0

    async def complete(self, prompt, system=""):
        kind = prompt.splitlines()[0]
        if kind == "TASK=spec":
            self.parse_calls += 1
            assert "Do NOT generate reference_code" in prompt
            return json.dumps({"validator_code": f"import sys\nassert sys.stdin.read() == {self.inp!r}\n",
                               "time_limit_s": 1, "checker": self.checker,
                               "multiple_answers": self.checker == "tournament"})
        if kind == "TASK=hypotheses":
            return json.dumps({"hypotheses": [{"name": "generated fixture", "kind": "input", "content": self.inp}]})
        if kind == "TASK=explain":
            return json.dumps({"explanation": "Confirmed test."})
        return json.dumps({"tests": [], "generator_code": "pass"})


REFERENCE = "import sys\na=sys.stdin.read().split()\nprint(sum(map(int,a[1:])))\n"


def test_provided_reference_prepared_once_and_full_test_survives_restart(tmp_path):
    inp = "2000\n" + "2 " * 2000 + "\n"
    llm = FixtureLLM(inp)

    async def run():
        mgr = JobManager(llm, storage_dir=tmp_path)
        options = {"reference_code": REFERENCE, "reference_language": "python"}
        jobs = []
        for code in ["print(0)", "print(1)"]:
            job = await mgr.wait(mgr.create("python", "sum", code, **options))
            assert job.status == "done", job.error
            assert job.result["verified"] and job.result["verdict"] == "WA"
            assert job.result["referenceSource"] == "provided"
            assert job.result["inputTruncated"] and len(job.result["input"]) < len(inp)
            assert job.test_input == inp
            jobs.append(job)
        await mgr.drain()
        assert llm.parse_calls == 1
        assert len(mgr.preparation_cache._ready) == 1
        # Another manager/process can retrieve full exact bytes without keeping the old Job alive.
        restored = JobManager(llm, storage_dir=tmp_path).get(jobs[0].id)
        assert restored.test_input.encode() == inp.encode()
        assert restored.result["inputSha256"] == hashlib.sha256(inp.encode()).hexdigest()
        assert len(list((tmp_path / "prepared").glob("*/reference/main.py"))) == 1
    asyncio.run(run())


def test_author_reference_language_can_differ_from_buggy(tmp_path):
    async def run():
        mgr = JobManager(FixtureLLM(), storage_dir=tmp_path)
        job = await mgr.wait(mgr.create("cpp", "sum", '#include <iostream>\nint main(){std::cout<<0;}',
                                       reference_code=REFERENCE, reference_language="python"))
        assert job.status == "done", job.error
        assert job.result["verdict"] == "WA" and job.result["verified"]
        await mgr.drain()
    asyncio.run(run())


def test_preparation_is_shared_between_concurrent_jobs_and_reloaded(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "max_concurrent_jobs", 2)
    llm = FixtureLLM()

    async def run():
        mgr = JobManager(llm, storage_dir=tmp_path)
        jobs = [mgr.create("python", "sum", "print(0)", reference_code=REFERENCE,
                           reference_language="python") for _ in range(2)]
        await asyncio.gather(*(mgr.wait(job) for job in jobs))
        await mgr.drain()
        assert all(j.result["verified"] for j in jobs)
        assert llm.parse_calls == 1
        fresh = JobManager(llm, storage_dir=tmp_path)
        job = await fresh.wait(fresh.create("python", "sum", "print(1)", reference_code=REFERENCE,
                                            reference_language="python"))
        await fresh.drain()
        assert job.result["verified"] and llm.parse_calls == 1
    asyncio.run(run())


def test_tournament_wa_is_checked_even_with_multiple_answers(tmp_path):
    async def run():
        mgr = JobManager(FixtureLLM(TOURNAMENT, "tournament"), storage_dir=tmp_path)
        ref = f"print({DRAW_TABLE!r}, end='')"
        wrong = await mgr.wait(mgr.create("python", "tournament", "print(0)", reference_code=ref,
                                         reference_language="python", checker="tournament"))
        assert wrong.result["verdict"] == "WA" and wrong.result["verified"]
        valid = await mgr.wait(mgr.create("python", "tournament", f"print({OTHER_TABLE!r}, end='')",
                                         reference_code=ref, reference_language="python", checker="tournament"))
        assert not valid.result["found"]
        await mgr.drain()
    asyncio.run(run())


def test_file_manager_agent_uses_semantics_and_rejects_a_broken_author(tmp_path):
    async def run():
        mgr=JobManager(FixtureLLM(FM_INPUT,'file_manager'),storage_dir=tmp_path)
        options={'reference_code':f'print({FM_REFERENCE!r},end="")','reference_language':'python',
                 'checker':'file_manager','multiple_answers':True}
        valid=await mgr.wait(mgr.create('python','file manager',f'print({FM_ALTERNATIVE!r},end="")',**options))
        assert valid.status=='done' and not valid.result['found']
        wrong=await mgr.wait(mgr.create('python','file manager','print(0)',**options))
        assert wrong.result['verified'] and wrong.result['verdict']=='WA'
        broken=await mgr.wait(mgr.create('python','file manager','print(0)',
                        **{**options,'reference_code':'print(0)'}))
        assert broken.status=='done' and not broken.result['found']
        await mgr.drain()
    asyncio.run(run())


def test_explicit_unique_output_overrides_model_ambiguity(tmp_path):
    class ConfusedLLM(FixtureLLM):
        async def complete(self, prompt, system=""):
            response=json.loads(await super().complete(prompt, system))
            if prompt.startswith("TASK=spec"):
                response["multiple_answers"]=True
            return json.dumps(response)

    async def run():
        llm=ConfusedLLM()
        mgr=JobManager(llm, storage_dir=tmp_path)
        unsafe_to_compare=await mgr.wait(mgr.create("python", "ambiguous data, prescribed sentinel", "print(0)",
                                                    reference_code=REFERENCE, reference_language="python"))
        assert not unsafe_to_compare.result["found"]
        unique=await mgr.wait(mgr.create("python", "ambiguous data, prescribed sentinel", "print(0)",
                                         reference_code=REFERENCE, reference_language="python", multiple_answers=False))
        assert unique.result["verified"] and unique.result["verdict"]=="WA"
        assert llm.parse_calls==2  # Override also invalidates the prepared task cache.
        await mgr.drain()
    asyncio.run(run())


def test_literal_input_mislabeled_as_generator_is_still_checked(tmp_path):
    class WrongKindLLM(FixtureLLM):
        async def complete(self, prompt, system=""):
            response=json.loads(await super().complete(prompt, system))
            if prompt.startswith("TASK=hypotheses"):
                response["hypotheses"][0]["kind"]="generator"
            return json.dumps(response)

    async def run():
        mgr=JobManager(WrongKindLLM(), storage_dir=tmp_path)
        job=await mgr.wait(mgr.create("python", "sum", "print(0)", reference_code=REFERENCE,
                                      reference_language="python"))
        await mgr.drain()
        assert job.result["verified"] and job.result["verdict"]=="WA"
        assert any("готовый вход" in s for s in job.debug["logs"])
    asyncio.run(run())


def test_supplied_validator_skips_spec_and_author_code_reaches_analysis(tmp_path):
    class SpecMustNotRunLLM(FixtureLLM):
        async def complete(self, prompt, system=""):
            assert not prompt.startswith("TASK=spec")
            if prompt.startswith("TASK=hypotheses"):
                assert "AUTHOR REFERENCE (python, trusted):" in prompt
                assert REFERENCE in prompt
            return await super().complete(prompt, system)

    async def run():
        llm=SpecMustNotRunLLM()
        mgr=JobManager(llm, storage_dir=tmp_path)
        job=await mgr.wait(mgr.create("python", "sum", "print(0)", reference_code=REFERENCE,
                                      reference_language="python", checker="tokens", time_limit_s=1,
                                      multiple_answers=False,
                                      validator_code="import sys\nassert sys.stdin.read()=='1\\n5\\n'"))
        await mgr.drain()
        assert job.status=="done",job.error
        assert job.result["verified"] and llm.parse_calls==0
    asyncio.run(run())


def test_bounded_enumeration_finds_counterexample_without_model_search(tmp_path):
    async def run():
        llm=FixtureLLM()
        mgr=JobManager(llm, storage_dir=tmp_path, pipeline=[ParseStep(),ExhaustiveTupleStep(),VerifyStep()])
        job=await mgr.wait(mgr.create("python", "sum of two positive integers", "a,b=map(int,input().split());print(a*b)",
            reference_code="a,b=map(int,input().split());print(a+b)", reference_language="python",
            validator_code="import sys\na=list(map(int,sys.stdin.read().split()))\nassert len(a)==2 and all(1<=v<=2 for v in a)",
            checker="tokens",time_limit_s=1,multiple_answers=False,exhaustive_bounds=[[1,2],[1,2]]))
        await mgr.drain()
        assert job.result["verified"] and job.result["verdict"]=="WA"
        assert job.test_input=="1 1\n" and llm.parse_calls==0
        assert any(a["kind"]=="exhaustive" for a in job.result["attempts"])
    asyncio.run(run())


def test_enumeration_rejects_an_exponential_budget(tmp_path):
    async def run():
        mgr=JobManager(FixtureLLM(),storage_dir=tmp_path,pipeline=[ParseStep(),ExhaustiveTupleStep(),VerifyStep()])
        job=await mgr.wait(mgr.create("python", "sum", "print(0)", reference_code=REFERENCE,
            reference_language="python", validator_code="pass",checker="tokens",time_limit_s=1,
            multiple_answers=False,exhaustive_bounds=[[1,1000]]))
        await mgr.drain()
        assert job.status=="error" and "256" in job.error
    asyncio.run(run())


def test_insufficient_quota_is_an_error_and_not_retried(tmp_path):
    class EmptyQuotaLLM(LLM):
        calls=0
        async def complete(self,prompt,system=''):
            self.calls+=1
            raise LLMQuotaError('insufficient_quota',429)

    async def run():
        llm=EmptyQuotaLLM();mgr=JobManager(llm,storage_dir=tmp_path)
        job=await mgr.wait(mgr.create('python','sum','print(0)',reference_code=REFERENCE,reference_language='python'))
        await mgr.drain()
        assert job.status=='error' and job.error_code=='insufficient_quota' and job.result is None
        assert llm.calls==1
        restored=JobManager(llm,storage_dir=tmp_path).get(job.id)
        assert restored.error_code=='insufficient_quota'
    asyncio.run(run())


def test_explicit_tle_threshold_overrides_a_global_multiplier(tmp_path):
    ctx=Context(language='python',statement='s',code='pass',llm=LLM(),workdir=tmp_path,emit=discard,
                time_limit_s=0.5,tle_threshold_s=0.5)
    assert ctx.tle_timeout==0.5


def test_rss_watchdog_enforces_memory_even_without_ulimit(tmp_path,monkeypatch):
    monkeypatch.setattr(sandbox,'LIMITS_ENABLED',False)
    code='import time\na=[]\nwhile True:\n a.append(bytearray(4*1024*1024))\n time.sleep(0.01)\n'
    program=sandbox.build('python',code,tmp_path,'allocate',memory_mb=32)
    result=program.run('',3)
    assert result.status=='re' and 'memory limit exceeded' in result.stderr
    assert result.observed_peak_rss_bytes>32*1024*1024


def test_output_guard_rejects_large_stderr(tmp_path,monkeypatch):
    monkeypatch.setattr(settings,'max_output_bytes',4096)
    monkeypatch.setattr(sandbox,'LIMITS_ENABLED',False)
    program=sandbox.build('python','import sys\nsys.stderr.write("x"*20000)',tmp_path,'stderr')
    result=program.run('',3)
    # The monitor also protects stderr; a fast process can finish before its next tick.
    assert result.status=='re' and 'output limit exceeded' in result.stderr


def test_timeout_also_stops_a_spawned_child(tmp_path):
    import psutil
    code='import subprocess,sys,time\nfrom pathlib import Path\np=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"])\nPath("child.pid").write_text(str(p.pid))\ntime.sleep(60)\n'
    program=sandbox.build('python',code,tmp_path,'child_tree',memory_mb=128)
    result=program.run('',0.5)
    assert result.status=='tle'
    pid=int((program.workdir/'child.pid').read_text())
    try:
        process=psutil.Process(pid)
        assert not process.is_running() or process.status()==psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


def test_internet_oracle_matches_small_cover_dynamic_programming():
    from app.contest_profiles import oracle
    import random
    rng=random.Random(6)
    for _ in range(12):
        m=rng.randint(1,80);a=[rng.randint(1,30) for _ in range(31)]
        text=str(m)+'\n'+' '.join(map(str,a))+'\n'
        answer=int(oracle('6',text))  # oracle also cross-checks against exact demand DP.
        assert 1<=answer<=m


def test_graph_oracle_keeps_parallel_shortest_edges():
    from app.contest_profiles import oracle
    text='4 6\n1 2\n1 2\n1 3\n2 4\n3 4\n2 3\n1 4\n'
    assert oracle('8',text)=='1'


def test_fibonacci_oracle_uses_exact_large_integers():
    from app.contest_profiles import fib_pair,oracle
    x=fib_pair(21000)[0]
    assert len(str(x))>4300
    assert oracle('9','3\n'+str(x-1)+'\n'+str(x)+'\n'+str(x+1)+'\n').split()==['No','Yes','No']


def test_polygon_oracle_handles_concavity_boundaries_and_self_intersection():
    from app.contest_profiles import oracle,simple_polygon
    points=[(0,0),(4,0),(4,4),(2,4),(2,2),(0,2)]
    assert simple_polygon(points)
    def query(x,y):return '6 '+str(x)+' '+str(y)+'\n'+''.join(f'{a} {b}\n' for a,b in points)
    assert oracle('10',query(1,3))=='NO'
    assert oracle('10',query(3,3))=='YES'
    assert oracle('10',query(0,0))=='YES'
    assert not simple_polygon([(0,0),(3,3),(0,3),(3,0)])


def test_batch_stops_model_calls_after_insufficient_quota(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    class EmptyQuotaLLM(LLM):
        calls=0
        async def complete(self,prompt,system=''):
            self.calls+=1
            raise LLMQuotaError('insufficient_quota',429)
    llm=EmptyQuotaLLM()
    monkeypatch.setattr(main,'manager',JobManager(llm,storage_dir=tmp_path))
    with TestClient(main.app) as client:
        response=client.post('/api/solve_many',json={'language':'python','statement':'sum','codes':['print(0)']*5,
                             'reference_code':REFERENCE,'reference_language':'python'})
        assert response.status_code==200
        rows=response.json()['results']
        assert len(rows)==5 and llm.calls==1
        assert rows[0]['error_code']=='insufficient_quota'
        assert all(r.get('skipped') and r['job_id'] is None for r in rows[1:])


def test_quota_exhaustion_during_explanation_keeps_verified_test(tmp_path):
    class ExplainQuotaLLM(FixtureLLM):
        async def complete(self,prompt,system=''):
            if prompt.startswith('TASK=explain'):raise LLMQuotaError('insufficient_quota',429)
            return await super().complete(prompt,system)

    async def run():
        mgr=JobManager(ExplainQuotaLLM(),storage_dir=tmp_path)
        job=await mgr.wait(mgr.create('python','sum','print(0)',reference_code=REFERENCE,reference_language='python'))
        await mgr.drain()
        assert job.status=='done' and job.result['verified'] and job.result['verdict']=='WA'
    asyncio.run(run())


def test_rolling_hash_attack_generator_finds_an_actual_collision():
    spec=importlib.util.spec_from_file_location('file_manager_stress',ROOT/'scripts/stress_file_manager.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    names,_=file_manager_input(module.collision_case())
    assert names[0][0]!=names[4][0]
    def h(s):
        value=0
        for c in s:value=(7727*value+ord(c))%99733
        return value
    assert h(names[0][:8])==h(names[4][:8])


def test_solve_many_download_and_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    inp = "2000\n" + "2 " * 2000 + "\n"
    llm = FixtureLLM(inp)
    monkeypatch.setattr(main, "manager", JobManager(llm, storage_dir=tmp_path))
    payload = {"language": "python", "statement": "sum", "codes": ["print(0)", "print(1)"],
               "reference_code": REFERENCE, "reference_language": "python"}
    with TestClient(main.app) as client:
        response = client.post("/api/solve_many", json=payload)
        assert response.status_code == 200, response.text
        rows = response.json()["results"]
        assert llm.parse_calls == 1
        assert rows[0]["job_id"] != rows[1]["job_id"]
        for row in rows:
            assert client.get(row["test_url"]).content == inp.encode()
        assert client.post("/api/solve_many", json={**payload, "reference_language": None}).status_code == 422
        assert client.post("/api/solve_many", json={**payload, "codes": ["x"] * 6}).status_code == 422
    monkeypatch.setattr(main, "manager", JobManager(llm, storage_dir=tmp_path))
    with TestClient(main.app) as client:
        assert client.get(rows[0]["test_url"]).content == inp.encode()
        assert client.get(f"/api/jobs/{rows[0]['job_id']}").json()["status"] == "done"


def test_export_excludes_unverified_and_detects_changed_files(tmp_path):
    (tmp_path / "tests").mkdir()
    raw = b"2000\n" + b"2 " * 2000 + b"\n"
    (tmp_path / "tests/1-1.in").write_bytes(raw)
    entries = {"1-1": {"status": "done", "result": {"found": True, "verified": True,
                        "inputSha256": hashlib.sha256(raw).hexdigest()}},
               "1-2": {"status": "done", "result": {"found": True, "verified": False}},
               "1-3": {"status": "done", "result": {"found": True, "verified": True, "unvalidated": True}}}
    destination = tmp_path / "submission.zip"
    assert build_submission(tmp_path, entries, destination) == 1
    first = destination.read_bytes()
    assert build_submission(tmp_path, entries, destination) == 1
    assert destination.read_bytes() == first
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ["1-1.in"]
        assert archive.read("1-1.in") == raw
    (tmp_path / "tests/1-1.in").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        build_submission(tmp_path, entries, destination)


def test_zip_dataset_rejects_path_traversal(tmp_path):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("../1/statement.md", "bad")
    with pytest.raises(ValueError, match="Unsafe"):
        load_dataset(path)


def test_runner_resume_export_and_changed_source_guard(tmp_path):
    dataset = tmp_path / "dataset"
    folder = dataset / "1"
    folder.mkdir(parents=True)
    (folder / "statement.md").write_text("# Sum\n\n**Ввод**\n```\n1\n5\n```\n\n**Вывод**\n```\n5\n```\n")
    (folder / "1-correct.py").write_text(REFERENCE)
    (folder / "1-1.py").write_text("print(0)")
    output = tmp_path / "output"
    cmd = [sys.executable, str(ROOT / "scripts/run_contest.py"), str(dataset), "--mode", "samples", "--output", str(output)]
    first = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert first.returncode == 0, first.stdout + first.stderr
    state = json.loads((output / "state.json").read_text())
    assert state["entries"]["1-1"]["result"]["verified"]
    with zipfile.ZipFile(output / "submission.zip") as archive:
        assert archive.read("1-1.in") == b"1\n5\n"
    second = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert second.returncode == 0 and "saved, skipped" in second.stdout
    assert json.loads((output / "state.json").read_text())["entries"]["1-1"]["job_id"] == state["entries"]["1-1"]["job_id"]
    # A damaged file is re-generated, not silently sent.
    (output / "tests/1-1.in").write_text("damaged")
    again = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert again.returncode == 0, again.stdout + again.stderr
    assert (output / "tests/1-1.in").read_bytes() == b"1\n5\n"
    (folder / "1-1.py").write_text("print(1)")
    changed = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert changed.returncode == 2 and "changed" in changed.stderr


def test_official_client_submission_retry_and_receipt(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("contest_runner", ROOT / "scripts/run_contest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "submission.zip").write_bytes(b"test-archive")
    calls = []
    monkeypatch.delenv("HACK_TOKEN", raising=False)
    monkeypatch.setattr(settings, "team_api_key", "fixture-team-key")

    def failed(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 1, '{"error":{"code":"CONNECTION_ERROR"}}', "")

    monkeypatch.setattr(module.subprocess, "run", failed)
    with pytest.raises(ValueError, match="Retry uses the same key"):
        module.submit(tmp_path)
    assert not (tmp_path / "submission_receipt.json").exists()

    def succeeded(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, '{"id":"test-submission"}', "")

    monkeypatch.setattr(module.subprocess, "run", succeeded)
    module.submit(tmp_path)
    assert calls[0][0] == calls[1][0]
    assert "fixture-team-key" not in calls[0][0]
    assert calls[0][1]["env"]["HACK_TOKEN"] == "fixture-team-key"
    receipt = json.loads((tmp_path / "submission_receipt.json").read_text())
    assert receipt["response"]["id"] == "test-submission"
    module.submit(tmp_path)
    assert len(calls) == 2
