"""Проверка подключения к LLM и качества её ответов для этого агента.

  python tests/check_llm.py          # связь, модели, JSON, валидатор+эталон на мини-задаче
  python tests/check_llm.py --full   # + полный прогон агента на демо-задаче (тратит запросы)

Настройки берутся из переменных окружения (.env), как у сервера.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import prompts, sandbox                      # noqa: E402
from app.config import settings                       # noqa: E402
from app.llm import GigaChatLLM, LLMError, extract_json, make_llm  # noqa: E402

STATEMENT = ("Дан массив из n целых чисел (1 <= n <= 10^5, |a_i| <= 10^9). Выведите сумму всех элементов. "
             "Ограничение времени: 1 секунда.")
CPP = """#include <iostream>
using namespace std;
int main(){int n;cin>>n;int s=0;for(int i=0;i<n;i++){int x;cin>>x;s+=x;}cout<<s<<endl;}"""

HINTS = {
    "CERTIFICATE_VERIFY_FAILED": "Нужен корневой сертификат Минцифры: скачайте его и укажите путь в GIGACHAT_CA_BUNDLE_FILE "
                                 "(для быстрой проверки можно GIGACHAT_VERIFY_SSL=false).",
    "HTTP 401": "Ключ неверный/просрочен или не тот GIGACHAT_SCOPE (PERS для физлиц, B2B/CORP для юрлиц).",
    "HTTP 400": "Проверьте GIGACHAT_SCOPE и формат ключа (нужен «ключ авторизации», а не Client Secret).",
    "HTTP 402": "Закончились токены/лимит пакета.",
    "HTTP 429": "Слишком частые запросы: уменьшите MAX_CONCURRENT_JOBS (для PERS обычно хватает 1).",
    "timed out": "Нет связи с сервером: проверьте интернет/VPN/прокси и адреса GIGACHAT_AUTH_URL, GIGACHAT_BASE_URL.",
    "Name or service not known": "Не резолвится адрес: проверьте интернет и GIGACHAT_BASE_URL / GIGACHAT_AUTH_URL.",
}


def ok(msg): print(f"[ OK ] {msg}")
def bad(msg, err=None):
    print(f"[FAIL] {msg}")
    if err:
        print(f"       {err}")
        for key, hint in HINTS.items():
            if key in str(err):
                print(f"       -> {hint}")
                break


async def main(full: bool) -> int:
    print(f"Провайдер: {settings.llm_provider}, модель: {settings.llm_model or '(по умолчанию)'}")
    llm = make_llm()
    failed = 0

    if isinstance(llm, GigaChatLLM):
        try:
            await asyncio.to_thread(llm._get_token)
            ok("токен доступа получен")
        except Exception as e:
            bad("не удалось получить токен", e)
            return 1
        try:
            models = await asyncio.to_thread(llm.list_models)
            ok(f"доступные модели: {', '.join(models)}")
        except Exception as e:
            bad("не удалось получить список моделей", e)

    try:
        text = await llm.complete("Ответь одним словом: привет")
        ok(f"ответ модели: {text.strip()[:60]!r}")
    except Exception as e:
        bad("запрос к модели не прошёл", e)
        return 1

    # Умеет ли модель отвечать СТРОГО JSON с рабочим кодом валидатора и эталона?
    try:
        data = extract_json(await llm.complete(prompts.spec(STATEMENT), prompts.SYSTEM))
        for k in ("time_limit_s", "validator_code", "reference_code"):
            assert k in data, f"нет поля {k}"
        ok("ответ в формате JSON с нужными полями")
        wd = Path(tempfile.mkdtemp())
        val = sandbox.build("python", data["validator_code"], wd, "v")
        ref = sandbox.build("python", data["reference_code"], wd, "r")
        good, bad_in = "3\n1 2 3\n", "0\n"
        assert val.run(good, 5).status == "ok", "валидатор отверг валидный тест"
        assert val.run(bad_in, 5).status != "ok", "валидатор принял невалидный тест (n=0)"
        assert val.run("3\n1000000001 1 1\n", 5).status != "ok", "валидатор не проверяет |a_i| <= 10^9"
        assert ref.run(good, 5).stdout.split() == ["6"], "эталон ответил неверно"
        ok("валидатор и эталон от модели работают правильно")
    except Exception as e:
        failed += 1
        bad("модель не справилась с мини-задачей (валидатор/эталон)", e)

    if full:
        from app.jobs import JobManager
        mgr = JobManager(llm)
        job = await mgr.wait(mgr.create("cpp", STATEMENT, CPP))
        if job.status == "done":
            r = job.result
            (ok if r["verdict"] == "WA" else bad)(f"полный прогон: вердикт {r['verdict']} (ждали WA), тестов {r['tests']}, {r['timeMs']} мс")
            failed += r["verdict"] != "WA"
            print("       вход:", r["input"][:60].replace("\n", " | "))
        else:
            failed += 1
            bad("полный прогон завершился ошибкой", job.error)
    print("\nИТОГ:", "всё работает" if not failed else f"проблем: {failed}")
    return 1 if failed else 0


sys.exit(asyncio.run(main("--full" in sys.argv)))

print("\nПопытки агента:")
for attempt in r["attempts"]:
    print(
        f"  [{attempt['status']}] "
        f"{attempt['kind']}: {attempt['name']}"
    )