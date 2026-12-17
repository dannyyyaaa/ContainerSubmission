import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any, Optional


class EventError(Exception):
    """Ошибка доменной логики события (переход, данные)."""


class LateEventError(EventError):
    """Время события раньше последнего записанного."""


class KeyConflictError(EventError):
    """request_key уже использован с другим телом."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )


@dataclass(frozen=True)
class ArrivedPayload:
    location: str
    load: str
    condition: str


@dataclass(frozen=True)
class LoadSetPayload:
    load: str


@dataclass(frozen=True)
class AssignedPayload:
    trip: str


@dataclass(frozen=True)
class UnassignedPayload:
    pass


@dataclass(frozen=True)
class IssuedPayload:
    tenant: str
    rate_kop: int
    free_days: int


@dataclass(frozen=True)
class ReturnedPayload:
    location: str
    load: str


@dataclass(frozen=True)
class InspectedPayload:
    description: str
    damaged: bool


@dataclass(frozen=True)
class RepairStartedPayload:
    contractor: str


@dataclass(frozen=True)
class RepairFinishedPayload:
    cost_kop: int


PAYLOAD_TYPES = {
    "ARRIVED": ArrivedPayload,
    "LOAD_SET": LoadSetPayload,
    "ASSIGNED": AssignedPayload,
    "UNASSIGNED": UnassignedPayload,
    "ISSUED": IssuedPayload,
    "RETURNED": ReturnedPayload,
    "INSPECTED": InspectedPayload,
    "REPAIR_STARTED": RepairStartedPayload,
    "REPAIR_FINISHED": RepairFinishedPayload,
}

LOADS = ("empty", "laden")
CONDITIONS = ("ok", "damaged")
MAX_MONEY_KOP = 1_000_000_000_000
MAX_FREE_DAYS = 3650
MAX_SQLITE_INT = 9_223_372_036_854_775_807


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EventError(f"поле {field}: нужна непустая строка")
    return value.strip()


def _require_int(
    value: Any, field: str, minimum: int = 0, maximum: int | None = None
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EventError(f"поле {field}: нужно целое число")
    if value < minimum:
        raise EventError(f"поле {field}: не меньше {minimum}")
    if maximum is not None and value > maximum:
        raise EventError(f"поле {field}: не больше {maximum}")
    return value


def build_payload(kind: str, data: dict) -> tuple:
    if kind not in PAYLOAD_TYPES:
        raise EventError(f"неизвестный вид события: {kind}")
    cls = PAYLOAD_TYPES[kind]
    data = dict(data)
    if kind in ("ARRIVED", "LOAD_SET", "RETURNED"):
        load = data.get("load")
        if load not in LOADS:
            raise EventError(f"load: допустимо {LOADS}")
    if kind == "ARRIVED":
        if data.get("condition") not in CONDITIONS:
            raise EventError(f"condition: допустимо {CONDITIONS}")
        data["location"] = _require_str(data.get("location"), "location")
    if kind == "RETURNED":
        data["location"] = _require_str(data.get("location"), "location")
    if kind == "ASSIGNED":
        data["trip"] = _require_str(data.get("trip"), "trip")
    if kind == "ISSUED":
        data["tenant"] = _require_str(data.get("tenant"), "tenant")
        data["rate_kop"] = _require_int(
            data.get("rate_kop"), "rate_kop", maximum=MAX_MONEY_KOP
        )
        data["free_days"] = _require_int(
            data.get("free_days"), "free_days", maximum=MAX_FREE_DAYS
        )
    if kind == "INSPECTED":
        if not isinstance(data.get("damaged"), bool):
            raise EventError("damaged: нужен булево значение")
        if data["damaged"]:
            data["description"] = _require_str(
                data.get("description"), "description"
            )
        else:
            desc = data.get("description")
            data["description"] = desc.strip() if isinstance(desc, str) else ""
    if kind == "REPAIR_STARTED":
        data["contractor"] = _require_str(data.get("contractor"), "contractor")
    if kind == "REPAIR_FINISHED":
        data["cost_kop"] = _require_int(
            data.get("cost_kop"), "cost_kop", maximum=MAX_MONEY_KOP
        )
    try:
        payload = cls(**data)
    except TypeError as exc:
        raise EventError(f"payload {kind}: {exc}") from exc
    return kind, payload


@dataclass(frozen=True)
class Event:
    id: int
    container_id: int
    kind: str
    occurred_at: str
    recorded_at: str
    actor_id: int
    reason: Optional[str]
    payload: dict

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Event":
        return cls(
            id=row["id"],
            container_id=row["container_id"],
            kind=row["kind"],
            occurred_at=row["occurred_at"],
            recorded_at=row["recorded_at"],
            actor_id=row["actor_id"],
            reason=row["reason"],
            payload=json.loads(row["payload_json"]),
        )


@dataclass
class State:
    location: Optional[str] = None
    load: Optional[str] = None
    condition: Optional[str] = None
    trip: Optional[str] = None
    tenant: Optional[str] = None
    rate_kop: Optional[int] = None
    free_days: Optional[int] = None
    rent_open: bool = False
    damaged: bool = False
    repair_open: bool = False
    repair_cost_kop: Optional[int] = None

    @property
    def status(self) -> str:
        if self.repair_open:
            return "repair"
        if self.trip is not None or self.rent_open:
            return "in_use"
        if self.damaged:
            return "damaged"
        if self.location is not None and not self.damaged:
            return "idle"
        return "unknown"


def check_transition(state: State, kind: str) -> None:
    if kind == "ASSIGNED" and state.trip is not None:
        raise EventError("двойное назначение запрещено")
    if kind == "UNASSIGNED" and state.trip is None:
        raise EventError("снятие без назначения")
    if kind == "ISSUED":
        if state.rent_open:
            raise EventError("вторая открытая аренда запрещена")
        if state.damaged:
            raise EventError("выдача повреждённого запрещена")
        if state.repair_open:
            raise EventError("выдача в ремонте запрещена")
    if kind == "RETURNED" and not state.rent_open:
        raise EventError("возврат без выдачи")
    if kind == "REPAIR_STARTED":
        if state.rent_open:
            raise EventError("ремонт в аренде запрещён")
        if state.repair_open:
            raise EventError("ремонт уже открыт")
        if not state.damaged:
            raise EventError("ремонт без повреждения запрещён")
    if kind == "REPAIR_FINISHED" and not state.repair_open:
        raise EventError("завершение без начала ремонта")


def _apply(state: State, kind: str, payload: dict) -> None:
    if kind == "ARRIVED":
        state.location = payload["location"]
        state.load = payload["load"]
        if payload["condition"] == "damaged":
            state.condition = "damaged"
            state.damaged = True
        elif state.condition is None:
            state.condition = payload["condition"]
    elif kind == "LOAD_SET":
        state.load = payload["load"]
    elif kind == "ASSIGNED":
        state.trip = payload["trip"]
    elif kind == "UNASSIGNED":
        state.trip = None
    elif kind == "ISSUED":
        state.rent_open = True
        state.tenant = payload["tenant"]
        state.rate_kop = payload["rate_kop"]
        state.free_days = payload["free_days"]
    elif kind == "RETURNED":
        state.rent_open = False
        state.trip = None
        state.location = payload["location"]
        state.load = payload["load"]
    elif kind == "INSPECTED":
        if payload["damaged"]:
            state.damaged = True
            state.condition = "damaged"
    elif kind == "REPAIR_STARTED":
        state.repair_open = True
    elif kind == "REPAIR_FINISHED":
        state.repair_open = False
        state.damaged = False
        state.condition = "ok"
        state.repair_cost_kop = payload["cost_kop"]


def reduce(events: list[Event], as_of: Optional[str] = None) -> State:
    """Чистая проекция: сортировка occurred_at,id, срез по occurred_at <= as_of."""
    state = State()
    ordered = sorted(events, key=lambda e: (e.occurred_at, e.id))
    for event in ordered:
        if as_of is not None and event.occurred_at > as_of:
            continue
        _apply(state, event.kind, event.payload)
    return state


def reduce_history(event_list: list[Event]) -> list[tuple[Event, State, State]]:
    """История с состоянием до и после каждого события."""
    ordered = sorted(event_list, key=lambda e: (e.occurred_at, e.id))
    result = []
    state = State()
    for event in ordered:
        before = replace(state)
        _apply(state, event.kind, event.payload)
        result.append((event, before, replace(state)))
    return result


def _replay(
    conn: sqlite3.Connection,
    container_id: int,
    kind: str,
    occurred_at: str,
    payload_json: str,
    request_key: Optional[str],
    reason: Optional[str],
) -> Optional[Event]:
    if request_key is None:
        return None
    prev = conn.execute(
        "SELECT * FROM events WHERE request_key = ?", (request_key,)
    ).fetchone()
    if prev is None:
        return None
    if (
        prev["container_id"] == container_id
        and prev["kind"] == kind
        and prev["occurred_at"] == occurred_at
        and prev["payload_json"] == payload_json
        and prev["reason"] == reason
    ):
        return Event.from_row(prev)
    raise KeyConflictError("ключ уже использован с другим телом события")


def replay(
    conn: sqlite3.Connection,
    container_id: int,
    kind: str,
    occurred_at: str,
    payload_data: dict,
    request_key: Optional[str],
    reason: Optional[str] = None,
) -> Optional[Event]:
    """Найти прежний результат до переходов, расчётов и побочных операций."""
    if request_key is None:
        return None
    exists = conn.execute(
        "SELECT 1 FROM events WHERE request_key = ?", (request_key,)
    ).fetchone()
    if exists is None:
        return None
    kind, payload = build_payload(kind, payload_data)
    payload_json = json.dumps(asdict(payload), ensure_ascii=False, sort_keys=True)
    return _replay(
        conn, container_id, kind, occurred_at, payload_json, request_key, reason
    )


def append(
    conn: sqlite3.Connection,
    container_id: int,
    kind: str,
    occurred_at: str,
    actor_id: int,
    payload_data: dict,
    reason: Optional[str] = None,
    request_key: Optional[str] = None,
    recorded_at: Optional[str] = None,
) -> Event:
    """Запись события: ключи, поздний ввод, переходы, общая транзакция снаружи."""
    kind, payload = build_payload(kind, payload_data)
    payload_json = json.dumps(asdict(payload), ensure_ascii=False, sort_keys=True)
    parse_utc(occurred_at)
    if recorded_at is None:
        recorded_at = utc_now()

    previous = _replay(
        conn, container_id, kind, occurred_at, payload_json, request_key, reason
    )
    if previous is not None:
        return previous

    last = conn.execute(
        "SELECT MAX(occurred_at) FROM events WHERE container_id = ?",
        (container_id,),
    ).fetchone()[0]
    if last is not None and occurred_at < last:
        raise LateEventError(
            f"время {occurred_at} раньше последнего события {last}: поздний ввод"
        )

    rows = conn.execute(
        "SELECT * FROM events WHERE container_id = ? ORDER BY occurred_at, id",
        (container_id,),
    ).fetchall()
    state = reduce([Event.from_row(r) for r in rows])
    check_transition(state, kind)

    cur = conn.execute(
        "INSERT INTO events (container_id, kind, occurred_at, recorded_at,"
        " actor_id, reason, payload_json, request_key)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            container_id,
            kind,
            occurred_at,
            recorded_at,
            actor_id,
            reason,
            payload_json,
            request_key,
        ),
    )
    row = conn.execute("SELECT * FROM events WHERE id = ?", (cur.lastrowid,)).fetchone()
    return Event.from_row(row)
