"""Проверка клиента GigaChat на ЛОКАЛЬНОМ фейковом сервере (без интернета и ключей).
Проверяет: формат запроса токена, кэш токена, обновление при 401, повтор при 429 и полный прогон агента."""
import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings                 # noqa: E402
from app.jobs import JobManager                 # noqa: E402
from app.llm import GigaChatLLM                 # noqa: E402
from app.mock_llm import MockLLM                # noqa: E402

STATE = {"oauth": 0, "chat": 0, "fail_next": [], "oauth_seen": None}
mock = MockLLM()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/api/v2/oauth":
            STATE["oauth"] += 1
            STATE["oauth_seen"] = (self.headers.get("Authorization"), bool(self.headers.get("RqUID")), body.decode())
            return self._send(200, {"access_token": f"tok{STATE['oauth']}", "expires_at": 4102444800000})
        if self.path == "/v1/chat/completions":
            STATE["chat"] += 1
            if STATE["fail_next"]:
                return self._send(STATE["fail_next"].pop(0), {"message": "boom"})
            if self.headers.get("Authorization") != f"Bearer tok{STATE['oauth']}":
                return self._send(401, {"message": "bad token"})
            msgs = json.loads(body)["messages"]
            text = asyncio.run(mock.complete(msgs[-1]["content"]))
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})
        self._send(404, {})

    def do_GET(self):
        self._send(200, {"data": [{"id": "GigaChat"}, {"id": "GigaChat-Pro"}, {"id": "GigaChat-Max"}]})


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
settings.gigachat_auth_url = f"http://127.0.0.1:{port}/api/v2/oauth"
settings.gigachat_base_url = f"http://127.0.0.1:{port}/v1"
settings.llm_api_key = "BASE64KEY"
settings.gigachat_scope = "GIGACHAT_API_PERS"

passed = True
def check(name, cond):
    global passed
    passed &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")


async def main():
    llm = GigaChatLLM()
    r = await llm.complete("TASK=stress\nx")
    check("запрос токена: Basic-ключ, RqUID, scope", STATE["oauth_seen"] == ("Basic BASE64KEY", True, "scope=GIGACHAT_API_PERS"))
    check("ответ модели получен", "generator_code" in r)
    await llm.complete("TASK=stress\nx")
    check("токен кэшируется (1 запрос токена на 2 вызова)", STATE["oauth"] == 1)

    STATE["oauth"] += 0
    llm._token = "stale"                         # имитируем протухший токен
    r = await llm.complete("TASK=stress\nx")
    check("при 401 токен обновляется и запрос повторяется", "generator_code" in r and STATE["oauth"] == 2)

    settings_sleep = __import__("time").sleep
    __import__("time").sleep = lambda s: None    # не ждать реально между повторами
    STATE["fail_next"] = [429, 429]
    r = await llm.complete("TASK=stress\nx")
    __import__("time").sleep = settings_sleep
    check("при 429 запрос повторяется", "generator_code" in r)

    check("список моделей", await asyncio.to_thread(llm.list_models) == ["GigaChat", "GigaChat-Pro", "GigaChat-Max"])

    mgr = JobManager(GigaChatLLM())
    code = '#include <iostream>\nusing namespace std;\nint main(){int n;cin>>n;int s=0;for(int i=0;i<n;i++){int x;cin>>x;s+=x;}cout<<s;}'
    job = await mgr.wait(mgr.create("cpp", "сумма массива", code))
    good = job.status == "done" and job.result["verdict"] == "WA"
    check("агент через GigaChat-клиент находит WA", good)
    if not good:                                   # подробности, чтобы было видно причину
        print("       статус:", job.status, "| ошибка:", job.error)
        if job.result:
            print("       вердикт:", job.result["verdict"], "| попытки:", job.result["attempts"])
        for e in job.events:
            if e["type"] == "log":
                print("       лог:", e["text"])

asyncio.run(main())
print("ВСЁ ХОРОШО" if passed else "ЕСТЬ ОШИБКИ")
sys.exit(0 if passed else 1)
