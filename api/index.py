import json
import os
from http.server import BaseHTTPRequestHandler

from _haru_core import load_schedules, run_chat, ScheduleError, JournalError

MAX_MESSAGES = 40

def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    raw = handler.rfile.read(length) if length else b"{}"
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}

class handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _path(self) -> str:
        return (self.path or "/").split("?", 1)[0]

    def do_OPTIONS(self):
        self._send(200, {"ok": True})

    def do_GET(self):
        if self._path() in {"/api/health", "/api/index", "/api/index.py"}:
            self._send(200, {"ok": True, "service": "haru-vercel"})
            return
        self._send(404, {"error": "Not found"})

    def do_POST(self):
        if self._path() not in {"/api/chat", "/api/index", "/api/index.py"}:
            self._send(404, {"error": "Not found"})
            return
        data = _read_json(self)
        try:
            provider = str(data.get("provider") or "gemini").strip() or "gemini"
            api_key = str(data.get("apiKey") or data.get("api_key") or "").strip()
            model = str(data.get("model") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
            messages = data.get("messages") or []
            schedules_raw = data.get("schedules") or []
            if not api_key:
                env_names = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY"}
                api_key = os.getenv(env_names.get(provider, ""), "").strip()
            if not api_key:
                self._send(400, {"error": "API 키가 없습니다. 설정에서 API 키를 입력해 주세요."})
                return
            if not isinstance(messages, list):
                self._send(400, {"error": "messages 형식이 올바르지 않습니다."})
                return
            cleaned = []
            for m in messages[-MAX_MESSAGES:]:
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "").strip()
                content = str(m.get("content") or "")
                if role in {"user", "assistant"} and content.strip():
                    cleaned.append({"role": role, "content": content})
            if not cleaned:
                self._send(400, {"error": "메시지를 입력해 주세요."})
                return
            schedules = load_schedules(schedules_raw)
            result = run_chat(cleaned, schedules, api_key=api_key, model=model, provider=provider)
            self._send(200, {"ok": True, "answer": result["answer"], "schedules": result["schedules"]})
        except (ScheduleError, JournalError, ValueError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            msg = str(e); name = type(e).__name__
            if "401" in msg or "403" in msg or "Authentication" in name or "Permission" in name:
                friendly = "API 키 인증에 실패했습니다. 키를 확인해 주세요."
            elif "429" in msg or "RateLimit" in name:
                friendly = "요청 한도를 초과했습니다. 잠시 후 다시 시도하거나 다른 모델/제공자를 선택해 주세요."
            elif "404" in msg or "NotFound" in name:
                friendly = f"모델을 찾을 수 없습니다. 모델 이름을 확인해 주세요. (현재: {data.get('model','')})"
            elif "timeout" in msg.lower() or "connection" in msg.lower():
                friendly = "AI 서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요."
            else:
                friendly = "AI 응답 생성 중 오류가 발생했습니다."
            self._send(500, {"error": friendly, "detail": f"{name}: {msg[:500]}"})

app = handler
