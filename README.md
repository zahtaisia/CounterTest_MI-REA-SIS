# CounterTest AI — backend

ИИ-агент ищет контртест (WA / RE / TLE) для неверного решения по условию задачи.

## Запуск
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                    # и впишите LLM_PROVIDER / LLM_API_KEY / LLM_MODEL
set -a; source .env; set +a                             # Windows: задайте переменные вручную
uvicorn app.main:app --reload --port 8000
```
Без ключей работает демо: `LLM_PROVIDER=mock` (знает только задачу «сумма массива» из макета).
Проверка ядра без сервера: `python tests/smoke_core.py`.
Для C++ нужен `g++`, для Java — `javac`/`java`, для JS — `node`, для Go — `go` (на сервере).
Документация API: http://localhost:8000/docs

## Подключение GigaChat
1. Личный кабинет GigaChat API (Studio) -> создать проект -> «Настройки API» -> «Получить ключ». Это **ключ авторизации**.
2. Скачать корневой сертификат НУЦ Минцифры (PEM) и положить рядом, например `certs/russian_trusted_root_ca.pem`.
3. В `.env`:
```
LLM_PROVIDER=gigachat
LLM_API_KEY=<ключ авторизации>
LLM_MODEL=GigaChat-Pro                 # или GigaChat-Max / GigaChat; список покажет check_llm.py
GIGACHAT_SCOPE=GIGACHAT_API_PERS       # физлица; для юрлиц B2B / CORP
GIGACHAT_CA_BUNDLE_FILE=certs/russian_trusted_root_ca.pem
MAX_CONCURRENT_JOBS=1                  # у личного доступа ограничены параллельные потоки
```
4. Проверка: `python tests/check_llm.py` (связь, модели, JSON, валидатор+эталон), затем `python tests/check_llm.py --full`
   (полный прогон агента на демо-задаче). Ошибки сопровождаются подсказками (сертификат, scope, лимиты).
5. Клиент сам обменивает ключ на токен (живёт 30 минут), кэширует и обновляет его, повторяет запрос при 401 и 429.
   Без интернета клиент проверяется так: `python tests/test_gigachat_fake.py` (локальный фейковый сервер).

## Как это устроено
```
app/
  config.py    настройки (.env)
  llm.py       клиенты LLM: mock | openai-совместимый | anthropic  (интерфейс LLM.complete)
  prompts.py   ВСЕ промпты
  sandbox.py   компиляция и запуск кода с лимитами времени/памяти/вывода
  checker.py   сравнение ответов (tokens | float | exact)
  agent.py     конвейер шагов (ядро)
  jobs.py      фоновые задачи, поток событий, отмена
  files.py     текст из txt/md/pdf/docx
  main.py      HTTP-маршруты
```
Конвейер: **разбор условия** (LLM -> валидатор входа + эталонное решение) -> **гипотезы об ошибке**
-> **проверка граничных случаев** -> **стресс-тест** (случайные малые тесты против эталона) -> **верификация**
(повторный прогон + объяснение). Каждый тест сначала проходит валидатор: невалидные тесты отбрасываются.

## API
| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/meta` | названия шагов и языки |
| POST | `/api/jobs` | `{language, statement, code}` -> `{id}` |
| POST | `/api/jobs/upload` | то же, multipart (`statement_file`/`statement_text`, `code_file`/`code_text`) |
| GET | `/api/jobs/{id}/events` | SSE: `step` / `log` / `result` / `error` / `cancelled` |
| GET | `/api/jobs/{id}` | статус и результат (если нет SSE) |
| GET | `/api/jobs/{id}/test` | полный текст контртеста (файлом) |
| POST | `/api/jobs/{id}/cancel` | отмена |
| POST | `/api/solve` | синхронно: условие + код -> результат (для автопроверки организаторов) |

Результат:
```json
{"status":"found|not_found","found":true,"verdict":"WA|RE|TLE|OK",
 "input":"превью до 3000 симв.","inputTruncated":false,"inputSize":37,
 "expected":"...","actual":"...","explanation":"HTML только с <code>/<sup>",
 "attempts":[{"name":"n = 1","kind":"hypothesis","status":"no_diff|wa|re|tle|invalid|no_ref|error"}],
 "checked":[{"name":"n = 1","ok":true}],"tests":12,"timeMs":4120}
```

## Что менять, когда придёт ТЗ
- **Формат входа/выхода** (API, файлы, один скрипт): `main.py`, при необходимости новый маршрут рядом с `/api/solve`.
- **Язык решений**: строка в `sandbox.LANGS`.
- **Несколько правильных ответов**: LLM ставит `multiple_answers`, WA тогда не ищется. Нужен свой чекер — в `checker.py`.
- **Какие модели разрешены / лимиты запросов**: `.env`, `llm.py`.
- **Новая стратегия**: класс `Step` в `agent.py` + строка в `default_pipeline()`
  (идеи: минимизация теста, несколько эталонов, разные температуры, мутации тестов).
- **Метрика лидерборда**: при необходимости добавьте в конвейер попытки до первого успеха, лимит токенов и т.п.

## Безопасность и ограничения
- Песочница лёгкая (подпроцесс + rlimit; на Windows лимит памяти не работает). Для финала запускайте в Docker
  без сети (`--network none --memory 1g --pids-limit 256 --read-only`), иначе чужой код — риск для машины.
- Нужна уверенность в эталоне: LLM может написать неверный брутфорс. Агент отбрасывает тест, если эталон падает,
  но неверный ответ эталона он не поймает — проверяйте на своём мини-полигоне.
- Состояние задач хранится в памяти процесса (перезапуск = история теряется).

## Подключение фронтенда (`app.js`)
Замените объект `API` на код ниже, в `runAnalysis` оберните вызов в `try/catch` (показать ошибку, вернуть форму)
и перед первым рендером вызовите `await API.init()`.
```js
const API = {
  STEPS: [],
  async init() { this.STEPS = (await (await fetch("/api/meta")).json()).steps; },

  async analyze(payload, onStep) {
    let res;
    if (payload.statement instanceof File || payload.code instanceof File) {
      const fd = new FormData();
      fd.append("language", payload.language);
      payload.statement instanceof File ? fd.append("statement_file", payload.statement) : fd.append("statement_text", payload.statement);
      payload.code instanceof File ? fd.append("code_file", payload.code) : fd.append("code_text", payload.code);
      res = await fetch("/api/jobs/upload", { method: "POST", body: fd });
    } else {
      res = await fetch("/api/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    }
    if (!res.ok) throw new Error((await res.json()).detail || "Ошибка запроса");
    const { id } = await res.json();

    return new Promise((resolve, reject) => {
      const es = new EventSource(`/api/jobs/${id}/events`);
      es.onmessage = e => {
        const ev = JSON.parse(e.data);
        if (ev.type === "step") onStep(ev.index);
        else if (ev.type === "result") { es.close(); resolve({ ...ev.result, jobId: id }); }
        else if (ev.type === "error" || ev.type === "cancelled") { es.close(); reject(new Error(ev.message || "Отменено")); }
      };
      es.onerror = () => { es.close(); reject(new Error("Потеряно соединение с сервером")); };
    });
  },
};
```
Кнопка «Скачать тест» -> `window.location = "/api/jobs/" + r.jobId + "/test"` (полный тест, а не превью).
Если фронтенд открыт с другого адреса — замените `/api/...` на полный URL сервера (CORS уже разрешён).
