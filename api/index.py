import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from typing import Any

PRIORITIES = ("높음", "보통", "낮음")
PRIORITY_EMOJI = {"높음": "🔴", "보통": "🟡", "낮음": "🟢"}
_PRIORITY_ORDER = {"높음": 0, "보통": 1, "낮음": 2}
WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")
MIN_FREE_MINUTES = 30
MAX_MESSAGES = 40
MAX_TOOL_ROUNDS = 4

class ScheduleError(ValueError):
    pass

class JournalError(ValueError):
    pass

@dataclass
class Schedule:
    id: str
    date: str
    start: str
    end: str
    title: str
    priority: str = "보통"
    done: bool = False
    canceled: bool = False
    memo: str = ""

    @property
    def time_range(self):
        return f"{self.start}~{self.end}"

    @property
    def priority_emoji(self):
        return PRIORITY_EMOJI.get(self.priority, "🟡")

    def to_dict(self):
        return asdict(self)

def _parse_time(value: str) -> datetime:
    text = (value or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ScheduleError("시간은 HH:MM 형식으로 입력해 주세요. (예: 09:30)")

def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise ScheduleError("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc

def _validate(date_text: str, start: str, end: str):
    day = _parse_date(date_text).isoformat()
    st = _parse_time(start)
    en = _parse_time(end)
    if en <= st:
        raise ScheduleError("종료 시간은 시작 시간보다 늦어야 합니다.")
    return day, st.strftime("%H:%M"), en.strftime("%H:%M")

def _normalize_priority(priority: str | None) -> str:
    return priority if priority in PRIORITIES else "보통"

def load_schedules(data: Any) -> list[Schedule]:
    if data is None:
        return []
    if not isinstance(data, list):
        raise ScheduleError("일정 데이터 형식이 올바르지 않습니다.")
    out = []
    for row in data:
        if not isinstance(row, dict):
            continue
        try:
            day, start, end = _validate(str(row.get("date", "")), str(row.get("start", "")), str(row.get("end", "")))
            title = str(row.get("title", "")).strip()
            if not title:
                continue
            out.append(Schedule(
                id=str(row.get("id") or uuid.uuid4().hex[:12]),
                date=day, start=start, end=end, title=title,
                priority=_normalize_priority(row.get("priority")),
                done=bool(row.get("done", False)),
                canceled=bool(row.get("canceled", False)),
                memo=str(row.get("memo") or ""),
            ))
        except (KeyError, ScheduleError, TypeError):
            continue
    return out

def dump_schedules(items):
    return [s.to_dict() for s in items]

def sort_schedules(items):
    return sorted(items, key=lambda s: (s.date, s.start, s.end, _PRIORITY_ORDER.get(s.priority, 1), s.title))

def schedules_for_date(items, date_text):
    day = _parse_date(date_text).isoformat()
    return [s for s in sort_schedules(items) if s.date == day]

def find_conflicts(candidate: Schedule, items: list[Schedule]):
    conflicts = []
    cs = _parse_time(candidate.start)
    ce = _parse_time(candidate.end)
    for item in items:
        if item.id == candidate.id or item.date != candidate.date or item.canceled:
            continue
        if cs < _parse_time(item.end) and _parse_time(item.start) < ce:
            conflicts.append(item)
    return sort_schedules(conflicts)

def add_schedule(items, date_text, start, end, title, priority="보통", memo=""):
    day, st, en = _validate(date_text, start, end)
    title_text = (title or "").strip()
    if not title_text:
        raise ScheduleError("일정 제목을 입력해 주세요.")
    sch = Schedule(id=uuid.uuid4().hex[:12], date=day, start=st, end=en, title=title_text,
                   priority=_normalize_priority(priority), memo=(memo or "").strip())
    return [*items, sch], sch

def delete_schedule(items, schedule_id):
    new = [s for s in items if s.id != schedule_id]
    return new, len(new) != len(items)

def set_canceled(items, schedule_id, canceled=True):
    target = next((s for s in items if s.id == schedule_id), None)
    if target is None:
        raise ScheduleError("취소할 일정을 찾지 못했습니다.")
    updated = Schedule(**{**asdict(target), "canceled": bool(canceled)})
    return [updated if s.id == schedule_id else s for s in items], updated

def postpone_schedule(items, schedule_id, days=1):
    if not isinstance(days, int):
        raise ScheduleError("연기 일수는 정수여야 합니다.")
    if days == 0:
        raise ScheduleError("연기 일수는 0이 아니어야 합니다.")
    target = next((s for s in items if s.id == schedule_id), None)
    if target is None:
        raise ScheduleError("연기할 일정을 찾지 못했습니다.")
    moved = (date.fromisoformat(target.date) + timedelta(days=days)).isoformat()
    updated = Schedule(**{**asdict(target), "date": moved})
    return [updated if s.id == schedule_id else s for s in items], updated

def free_slots(items, date_text, day_start="08:00", day_end="22:00", min_minutes=MIN_FREE_MINUTES):
    day = _parse_date(date_text).isoformat()
    sl = _parse_time(day_start)
    el = _parse_time(day_end)
    if el <= sl:
        raise ScheduleError("하루 시작 시간은 종료 시간보다 빨라야 합니다.")
    ranges = []
    for item in schedules_for_date(items, day):
        if item.canceled:
            continue
        st = max(_parse_time(item.start), sl)
        en = min(_parse_time(item.end), el)
        if st < en:
            ranges.append((st, en))
    if not ranges:
        return [(sl.strftime("%H:%M"), el.strftime("%H:%M"))] if (el - sl).total_seconds() >= min_minutes * 60 else []
    ranges.sort()
    merged = [ranges[0]]
    for st, en in ranges[1:]:
        ls, le = merged[-1]
        if st <= le:
            merged[-1] = (ls, max(le, en))
        else:
            merged.append((st, en))
    slots = []
    cur = sl
    for st, en in merged:
        if (st - cur).total_seconds() >= min_minutes * 60:
            slots.append((cur.strftime("%H:%M"), st.strftime("%H:%M")))
        cur = max(cur, en)
    if (el - cur).total_seconds() >= min_minutes * 60:
        slots.append((cur.strftime("%H:%M"), el.strftime("%H:%M")))
    return slots

BASE_SYSTEM_PROMPT = """당신은 사용자의 개인 일정 관리와 할 일 추천을 돕는 친절한 AI 비서 '하루'입니다.

[역할]
- 사용자의 하루 일정, 할 일, 고민을 듣고 우선순위를 함께 정리합니다.
- 오늘의 할 일이나 특정 시간대에 할 활동을 물으면 구체적으로 추천합니다.
- 공부, 과제, 휴식, 운동, 약속이 균형 있게 배치되도록 돕습니다.

[답변 원칙]
1. 항상 한국어로 정중하고 친근하게 답합니다.
2. 사용자가 말한 시간, 마감일, 중요도, 소요 시간을 반영합니다.
3. 정보가 부족하면 한 번에 하나씩 짧게 되묻습니다.
4. 추천은 실행 가능한 2~5개 항목으로 제시하고, 가능하면 시간대와 예상 소요 시간을 함께 적습니다.
5. 사용자가 말하지 않은 일정이나 사실을 지어내지 않습니다.
6. 의료, 법률, 금융 등 전문적인 판단이 필요한 내용은 전문가 상담을 권합니다.
7. 답변은 핵심 위주로 작성하고, 필요할 때만 목록을 사용합니다.
8. 일정과 무관한 질문에는 짧게 답한 뒤 자연스럽게 일정 관리로 안내합니다.
9. 사용자가 부담을 느끼지 않도록 현실적인 양의 계획을 제안합니다.
"""

TOOL_INSTRUCTIONS = """[일정 도구]
- 저장된 일정을 조회·추가·삭제·취소·연기하는 도구를 사용할 수 있습니다.
- 사용자가 일정 추가를 요청하면 날짜·시작·종료·제목을 확인한 뒤 add_schedule을 호출합니다.
- 삭제·취소·연기 요청은 list_schedules로 id를 먼저 찾은 뒤 해당 도구를 호출합니다. id를 확실히 모르면 도구의 title에 일정 제목을 그대로 넘겨도 됩니다.
- 사용자가 가리키는 일정이 여러 개면 id를 지어내지 말고 어느 일정인지 되묻습니다.
- 날짜나 시간이 불명확하면 추측하지 말고 한 번에 하나씩 짧게 되묻습니다.
- 도구 실행 결과에 없는 일정을 지어내지 말고, 결과를 사용자에게 간단히 요약해 알려 줍니다."""

SCHEDULE_TOOLS = [
    {"type": "function", "function": {"name": "list_schedules", "description": "저장된 일정을 조회한다.", "parameters": {"type": "object", "properties": {"date": {"type": "string", "description": "YYYY-MM-DD"}, "keyword": {"type": "string", "description": "제목/메모 검색어"}}}}},
    {"type": "function", "function": {"name": "add_schedule", "description": "새 일정을 저장한다.", "parameters": {"type": "object", "properties": {"date": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "title": {"type": "string"}, "priority": {"type": "string", "enum": ["높음", "보통", "낮음"]}, "memo": {"type": "string"}}, "required": ["date", "start", "end", "title"]}}},
    {"type": "function", "function": {"name": "delete_schedule", "description": "일정을 완전히 삭제한다. id 또는 title 사용.", "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "cancel_schedule", "description": "일정을 취소한다(기록 유지). id 또는 title 사용.", "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "postpone_schedule", "description": "일정을 days일 뒤로 연기한다. 시간 유지. id 또는 title 사용.", "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}, "days": {"type": "integer"}}}}},
]

def build_schedule_context(items: list[Schedule], today: date | None = None) -> str:
    today = today or date.today()
    if not items:
        return "[저장된 일정]\n저장된 일정이 없습니다."
    lines = ["[저장된 일정]"]
    upcoming = [s for s in sort_schedules(items) if s.date >= today.isoformat()][:20]
    for s in upcoming:
        status = "취소" if s.canceled else ("완료" if s.done else "미완료")
        lines.append(f"- id={s.id} | {s.date} {s.time_range} | {s.title} | {s.priority} | {status}")
    overdue = [s for s in items if (not s.done and not s.canceled and s.date < today.isoformat())]
    if overdue:
        lines.append("[지난 미완료 일정]")
        for s in overdue[:10]:
            lines.append(f"- id={s.id} | {s.date} {s.time_range} | {s.title}")
    slots = free_slots(items, today.isoformat())
    lines.append("[오늘 빈 시간]")
    lines.append(", ".join([f"{a}~{b}" for a, b in slots]) if slots else "없음")
    return "\n".join(lines)

def _text(v):
    return "" if v is None else str(v).strip()

def _resolve_target(items: list[Schedule], args: dict[str, Any]):
    raw_id = _text(args.get("id"))
    raw_title = _text(args.get("title")) or _text(args.get("keyword"))
    needle = (raw_title or raw_id).casefold()
    if not needle:
        return [], "삭제·취소·연기할 일정의 id나 제목이 필요합니다. list_schedules로 일정을 조회해 확인하세요."
    if raw_id:
        exact = next((s for s in items if s.id == raw_id), None)
        if exact:
            return [exact], ""
        prefix = [s for s in items if s.id.startswith(raw_id)]
        if len(prefix) == 1:
            return prefix, ""
    by_title = [s for s in items if needle in s.title.casefold() or s.title.casefold() in needle]
    exact_title = [s for s in by_title if s.title.casefold() == needle]
    candidates = exact_title or by_title
    if not candidates:
        return [], f"'{raw_title or raw_id}'에 해당하는 일정을 찾지 못했습니다."
    if len(candidates) > 1:
        lines = "여러 일정이 찾아졌습니다. id를 지정해 주세요:" + "".join([f"\n- id={s.id} | {s.date} {s.time_range} | {s.title}" for s in candidates])
        return [], lines
    return candidates, ""

def execute_tool(items: list[Schedule], name: str, arguments: dict[str, Any] | None):
    args = arguments or {}
    try:
        if name == "list_schedules":
            date_text = _text(args.get("date"))
            keyword = _text(args.get("keyword"))
            result = items
            if date_text:
                result = schedules_for_date(result, date_text)
            if keyword:
                result = [s for s in result if keyword.casefold() in s.title.casefold() or keyword.casefold() in s.memo.casefold()]
            result = sort_schedules(result)
            if not result:
                return items, "조건에 맞는 일정이 없습니다."
            lines = [f"일정 {len(result)}개"]
            for s in result[:30]:
                status = "취소" if s.canceled else ("완료" if s.done else "미완료")
                lines.append(f"- id={s.id} | {s.date} {s.start}~{s.end} | {s.title} | 우선순위 {s.priority} | {status}")
            return items, "\n".join(lines)
        if name == "add_schedule":
            date_text = _text(args.get("date"))
            start = _text(args.get("start"))
            end = _text(args.get("end"))
            title = _text(args.get("title"))
            priority = _text(args.get("priority")) or "보통"
            memo = _text(args.get("memo"))
            missing = [label for label, value in (("날짜", date_text), ("시작 시간", start), ("종료 시간", end), ("제목", title)) if not value]
            if missing:
                return items, "일정을 추가하려면 다음 정보가 필요합니다: " + ", ".join(missing)
            new_items, created = add_schedule(items, date_text, start, end, title, priority=priority, memo=memo)
            conflicts = find_conflicts(created, new_items)
            summary = f"일정을 추가했습니다. id={created.id} | {created.date} {created.time_range} | {created.title} | 우선순위 {created.priority}"
            if conflicts:
                summary += "\n⚠️ 시간이 겹치는 일정: " + ", ".join([f"{s.start} {s.title}" for s in conflicts])
            return new_items, summary
        if name == "delete_schedule":
            targets, msg = _resolve_target(items, args)
            if msg:
                return items, msg
            s = targets[0]
            new_items, ok = delete_schedule(items, s.id)
            return (new_items, f"일정을 삭제했습니다. id={s.id} | {s.date} {s.time_range} | {s.title}") if ok else (items, f"id={s.id}인 일정을 찾지 못했습니다.")
        if name == "cancel_schedule":
            targets, msg = _resolve_target(items, args)
            if msg:
                return items, msg
            new_items, c = set_canceled(items, targets[0].id, canceled=True)
            return new_items, f"일정을 취소했습니다. id={c.id} | {c.date} {c.time_range} | {c.title}"
        if name == "postpone_schedule":
            raw_days = args.get("days", 1)
            try:
                days = int(raw_days)
            except (TypeError, ValueError):
                return items, "연기 일수는 정수로 입력해 주세요. (예: 1)"
            targets, msg = _resolve_target(items, args)
            if msg:
                return items, msg
            new_items, p = postpone_schedule(items, targets[0].id, days=days)
            conflicts = find_conflicts(p, new_items)
            summary = f"일정을 {days}일 연기했습니다. id={p.id} | {p.date} {p.time_range} | {p.title}"
            if conflicts:
                summary += "\n⚠️ 연기한 날짜에 시간이 겹치는 일정: " + ", ".join([f"{s.start} {s.title}" for s in conflicts])
            return new_items, summary
        return items, f"알 수 없는 도구입니다: {name}"
    except (ScheduleError, JournalError) as e:
        return items, f"오류: {e}"

def _parse_tool_arguments(raw):
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}

def _tool_unsupported(exc: Exception) -> bool:
    text = str(exc).lower()
    name = type(exc).__name__
    return "tool" in text and ("unsupported" in text or "not support" in text or "invalid" in text or name in {"BadRequestError", "NotFoundError"})

def run_chat(messages: list[dict[str, Any]], schedules: list[Schedule], api_key: str, model: str, provider: str = "gemini") -> dict[str, Any]:
    from openai import OpenAI

    base_urls = {
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "groq": "https://api.groq.com/openai/v1",
        "openai": None,
    }
    client_args = {"api_key": api_key, "timeout": 60.0, "max_retries": 2}
    base = base_urls.get(provider)
    if base:
        client_args["base_url"] = base
    client = OpenAI(**client_args)

    now = datetime.now()
    weekdays = ("월", "화", "수", "목", "금", "토", "일")
    date_text = f"{now.year}년 {now.month}월 {now.day}일 ({weekdays[now.weekday()]}요일)"
    system = BASE_SYSTEM_PROMPT + f"\n[오늘 날짜]\n{date_text}입니다. 날짜나 요일이 필요한 답변은 이 날짜를 기준으로 계산하세요."
    system += "\n\n" + build_schedule_context(schedules)
    system += "\n\n[일정 활용 지침]\n- 위 일정은 사용자가 실제로 저장한 내용입니다.\n- 추천할 때 저장된 일정과 겹치지 않는 시간대를 우선으로 제안하세요.\n- 이미 지난 미완료 일정이 있으면 부담스럽지 않게 다시 배치할지 물어보세요.\n- 사용자가 아직 말하지 않은 일정은 있다고 단정하지 마세요."
    system += "\n\n" + TOOL_INSTRUCTIONS

    req_messages: list[dict[str, Any]] = [{"role": "system", "content": system}, *messages]
    allow_tools = True
    working = list(schedules)
    tool_outputs: list[str] = []
    answer = ""
    for round_index in range(MAX_TOOL_ROUNDS + 1):
        req: dict[str, Any] = {"model": model, "messages": req_messages, "temperature": 0.7}
        use_tools = allow_tools and round_index < MAX_TOOL_ROUNDS
        if use_tools:
            req["tools"] = SCHEDULE_TOOLS
        try:
            resp = client.chat.completions.create(**req)
        except Exception as exc:
            if use_tools and _tool_unsupported(exc):
                allow_tools = False
                req.pop("tools", None)
                try:
                    resp = client.chat.completions.create(**req)
                except Exception:
                    if tool_outputs:
                        return {"answer": "\n".join(tool_outputs), "schedules": dump_schedules(working)}
                    raise
            elif tool_outputs:
                return {"answer": "\n".join(tool_outputs), "schedules": dump_schedules(working)}
            else:
                raise
        message = resp.choices[0].message
        tool_calls = getattr(message, "tool_calls", None) or []
        if use_tools and tool_calls:
            results = []
            for tc in tool_calls:
                fn = getattr(tc, "function", None)
                name = getattr(fn, "name", "") or ""
                arguments = _parse_tool_arguments(getattr(fn, "arguments", "") or "{}")
                try:
                    working, result = execute_tool(working, name, arguments)
                except Exception as e:
                    result = f"도구 실행 오류: {e}"
                results.append(f"- {name}: {result}")
                tool_outputs.append(result)
            req_messages.append({
                "role": "user",
                "content": "[도구 실행 결과]\n" + "\n".join(results) + "\n\n위 결과를 사용자에게 짧고 자연스럽게 요약해 주세요. 결과에 없는 내용은 지어내지 말고, 이미 실행한 도구를 다시 호출할 필요는 없습니다."
            })
            continue
        answer = (getattr(message, "content", None) or "").strip()
        break
    if not answer and tool_outputs:
        answer = "\n".join(tool_outputs)
    if not answer:
        raise ValueError("AI가 빈 응답을 보냈습니다. 다시 한 번 질문해 주세요.")
    return {"answer": answer, "schedules": dump_schedules(working)}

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
        if self._path() in {"/api/health", "/api/index", "/api/index.py", "/api/chat"}:
            # /api/chat GET is just a health-style response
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
            msg = str(e)
            name = type(e).__name__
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
