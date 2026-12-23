"""Typed, offline-only city-news plan. Structure checks do not replace an editor."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA = "city-news-fixture@1"
MARK = "Учебный пример · не городская новость"
SPACE = "normalized_local; origin:top_left; north:up; not a navigation map"
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_STORY = re.compile(r"[a-z0-9][a-z0-9:_-]{0,119}")
_NUMERIC = re.compile(r"(?<![\d:])\d+(?::\d{2})?(?![\d:])")
_VIEWS = {"host_intro", "date_card", "host_and_inset", "host_outro_source_card"}


class PlanError(ValueError):
    """The input, review, or delivery is not safe to advance."""


@dataclass(frozen=True)
class CityProfile:
    id: str
    display_name: str
    tz: str
    language: str


@dataclass(frozen=True)
class Source:
    id: str
    uri: str
    as_of: str
    excerpt: str
    kind: str


@dataclass(frozen=True)
class Claim:
    id: str
    source: str
    evidence: str


@dataclass(frozen=True)
class Anchor:
    id: str
    xy: tuple[float, float]
    label: str
    source: str


@dataclass(frozen=True)
class Diagram:
    building_rect: tuple[float, float, float, float]
    anchors: tuple[Anchor, ...]


@dataclass(frozen=True)
class Beat:
    id: str
    range_ms: tuple[int, int]
    visual: str
    claims: tuple[str, ...]
    spoken: str
    overlay: str


@dataclass(frozen=True)
class NewsScript:
    story_key: str
    city: CityProfile
    clock: str
    valid_until: str
    brand_version: str
    sources: tuple[Source, ...]
    claims: tuple[Claim, ...]
    schematic: Diagram
    planned_duration_ms: int
    beats: tuple[Beat, ...]

    def canonical(self) -> str:
        # Non-semantic repost aliases are intentionally not part of the revision.
        data = asdict(self)
        source_rows = cast(list[dict[str, object]], list(data["sources"]))
        for row in source_rows:
            row["type"] = row.pop("kind")
        data["sources"] = source_rows
        data["schematic"].update(space=SPACE, path=None)
        data.update(
            schema_version=SCHEMA, synthetic=True, public_export_allowed=False, watermark=MARK
        )
        return canonical_json(data)

    @property
    def digest(self) -> str:
        return fingerprint(self.canonical().encode())

    @property
    def run_id(self) -> str:
        return f"{self.city.id}-{self.digest[:24]}"

    def check_time(self, at: str | None = None) -> datetime:
        current = local_time(at or self.clock, self.city.tz, local_offset=at is None)
        if current < local_time(self.clock, self.city.tz):
            raise PlanError("Время проверки раньше снимка источников.")
        if current >= local_time(self.valid_until, self.city.tz):
            raise PlanError("Срок выпуска истёк; старый рендер нельзя выдавать.")
        return current


class RevokedSourceError(PlanError):
    """A fully validated synthetic pack containing explicit revocation markers."""

    def __init__(self, script: NewsScript, sources: tuple[Source, ...]) -> None:
        self.script = script
        self.sources = sources
        super().__init__("Источник отозван: " + ", ".join(source.id for source in sources) + ".")


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _mapping(value: object, title: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise PlanError(f"{title}: ожидается объект.")
    return cast(dict[str, object], value)


def _rows(value: object, title: str, limit: int = 20) -> list[object]:
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise PlanError(f"{title}: нужен список из 1–{limit} элементов.")
    return cast(list[object], value)


def _str(value: object, title: str, maximum: int = 600) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= maximum
        or any(ord(char) < 32 for char in value)
    ):
        raise PlanError(f"{title}: нужна непустая строка до {maximum} знаков без переносов.")
    return value.strip()


def _id(value: object, title: str, pattern: re.Pattern[str] = _ID) -> str:
    key = _str(value, title, 120)
    if not pattern.fullmatch(key):
        raise PlanError(f"{title}: недопустимый идентификатор.")
    return key


def _integer(value: object, title: str) -> int:
    if type(value) is not int:
        raise PlanError(f"{title}: ожидается целое число.")
    return value


def local_time(value: str, zone: str, *, local_offset: bool = True) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
        target = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise PlanError("Неверная дата, время или часовой пояс IANA.") from error
    if dt.tzinfo is None:
        raise PlanError("Время должно содержать часовой пояс.")
    normalized = dt.astimezone(target)
    if local_offset and normalized.utcoffset() != dt.utcoffset():
        raise PlanError("Время должно содержать смещение, действующее в этом городе.")
    return normalized


def _profile(raw: object) -> CityProfile:
    row = _mapping(raw, "city")
    language = _str(row.get("language"), "language", 2)
    if language != "ru":
        raise PlanError("Офлайн-пилот поддерживает только русский.")
    return CityProfile(
        _id(row.get("id"), "city.id"),
        _str(row.get("display_name"), "city.display_name", 52),
        _str(row.get("tz"), "city.tz", 80),
        language,
    )


def _sources(
    raw: object, city: CityProfile, clock: datetime
) -> tuple[tuple[Source, ...], tuple[Source, ...]]:
    sources: list[Source] = []
    revoked: list[Source] = []
    for data in _rows(raw, "sources"):
        row = _mapping(data, "source")
        key = _id(row.get("id"), "source.id")
        kind = _str(row.get("type"), "source.type", 48)
        uri = _str(row.get("uri"), "source.uri", 300)
        if kind not in {"synthetic_notice", "synthetic_diagram"} or (
            not re.fullmatch(rf"fixture://{re.escape(city.id)}/[a-zA-Z0-9_./-]+", uri)
        ):
            raise PlanError(f"{key}: допустим только учебный источник этого города.")
        is_revoked = row.get("revoked", False)
        if not isinstance(is_revoked, bool):
            raise PlanError(f"{key}: revoked должен быть true или false.")
        as_of = _str(row.get("as_of"), "source.as_of", 40)
        if local_time(as_of, city.tz) > clock:
            raise PlanError(f"{key}: источник датирован будущим.")
        source = Source(key, uri, as_of, _str(row.get("excerpt"), "excerpt", 1500), kind)
        sources.append(source)
        if is_revoked:
            revoked.append(source)
    if len({s.id for s in sources}) != len(sources) or len({s.uri for s in sources}) != len(
        sources
    ):
        raise PlanError("Повтор источника: оставьте один первоисточник, репосты — в aliases.")
    return tuple(sources), tuple(revoked)


def _claims(raw: object, sources: dict[str, Source]) -> tuple[Claim, ...]:
    claims = []
    for data in _rows(raw, "claims"):
        row = _mapping(data, "claim")
        key = _id(row.get("id"), "claim.id")
        source = _id(row.get("source"), "claim.source")
        if source not in sources:
            raise PlanError(f"{key}: не найден источник {source}.")
        evidence = _str(row.get("evidence"), "claim.evidence", 400)
        if not set(_NUMERIC.findall(evidence)) <= set(_NUMERIC.findall(sources[source].excerpt)):
            raise PlanError(f"{key}: число в утверждении отсутствует в источнике {source}.")
        claims.append(Claim(key, source, evidence))
    if len({c.id for c in claims}) != len(claims):
        raise PlanError("Идентификаторы утверждений повторяются.")
    return tuple(claims)


def _coords(raw: object, length: int, title: str) -> tuple[float, ...]:
    values = _rows(raw, title, length)
    if len(values) != length or not all(
        type(n) in (float, int)
        and math.isfinite(float(cast(float, n)))
        and 0 <= cast(float, n) <= 1
        for n in values
    ):
        raise PlanError(f"{title}: нужны {length} координаты в диапазоне [0, 1].")
    return tuple(float(cast(float, n)) for n in values)


def _diagram(raw: object, facts: dict[str, Claim], sources: dict[str, Source]) -> Diagram:
    row = _mapping(raw, "schematic")
    if row.get("space") != SPACE or "path" not in row or row["path"] is not None:
        raise PlanError("Пилот разрешает подтверждённые точки схемы, но не рисует маршрут.")
    x0, y0, x1, y1 = _coords(row.get("building_rect"), 4, "building_rect")
    if not (0.05 <= x0 < x1 <= 0.95 and 0.05 <= y0 < y1 <= 0.95):
        raise PlanError("Контур здания перевёрнут либо выходит из безопасной области.")
    anchors = []
    for data in _rows(row.get("anchors"), "anchors", 6):
        item = _mapping(data, "anchor")
        key = _id(item.get("id"), "anchor.id")
        claim_id = _id(item.get("source"), "anchor.source")
        x, y = _coords(item.get("xy"), 2, "anchor.xy")
        if claim_id not in facts or sources[facts[claim_id].source].kind != "synthetic_diagram":
            raise PlanError(f"{key}: точка не связана с подтверждённой схемой.")
        on_edge = (x0 <= x <= x1 and y in (y0, y1)) or (y0 <= y <= y1 and x in (x0, x1))
        if not on_edge:
            raise PlanError(f"{key}: точка должна находиться на контуре здания.")
        anchors.append(Anchor(key, (x, y), _str(item.get("label"), "anchor.label", 36), claim_id))
    if len({a.id for a in anchors}) != len(anchors) or len({a.xy for a in anchors}) != len(anchors):
        raise PlanError("Повтор названия или координат точки.")
    return Diagram((x0, y0, x1, y1), tuple(anchors))


def _beat(row: dict[str, object], facts: dict[str, Claim], anchors: dict[str, Anchor]) -> Beat:
    key = _id(row.get("id"), "beat.id")
    visual = _str(row.get("visual"), "beat.visual", 90)
    ids = row.get("claims")
    if not isinstance(ids, list):
        raise PlanError(f"{key}: ожидается список ссылок на утверждения.")
    refs = tuple(_id(x, "beat.claim") for x in ids)
    if any(x not in facts for x in refs) or len(set(refs)) != len(refs):
        raise PlanError(f"{key}: есть потерянные или повторные ссылки на утверждения.")
    if visual not in _VIEWS:
        prefix, _, anchor_id = visual.partition(":")
        if (
            prefix != "schematic"
            or anchor_id not in anchors
            or anchors[anchor_id].source not in refs
        ):
            raise PlanError(f"{key}: неподтверждённая схема или неизвестный вид сцены.")
    spoken = _str(row.get("spoken"), "beat.spoken", 350)
    overlay = _str(row.get("overlay"), "beat.overlay", 70)
    nums = set(_NUMERIC.findall(f"{spoken} {overlay}"))
    if not nums <= {n for c in refs for n in _NUMERIC.findall(facts[c].evidence)}:
        raise PlanError(f"{key}: число в озвучке или титре без опоры на утверждение.")
    if not refs and visual != "host_outro_source_card":
        raise PlanError(f"{key}: нужен факт; без ссылок допустим только нейтральный финал.")
    bounds = _rows(row.get("range_ms"), "range_ms", 2)
    if len(bounds) != 2:
        raise PlanError(f"{key}: нужны начало и конец сцены.")
    start, end = (_integer(n, "range_ms") for n in bounds)
    if end - start < 1700:
        raise PlanError(f"{key}: сцена слишком короткая.")
    return Beat(key, (start, end), visual, refs, spoken, overlay)


def _beats(
    raw: object, facts: dict[str, Claim], diagram: Diagram, duration: int
) -> tuple[Beat, ...]:
    anchors = {a.id: a for a in diagram.anchors}
    beats = tuple(_beat(_mapping(b, "beat"), facts, anchors) for b in _rows(raw, "beats", 16))
    if len({b.id for b in beats}) != len(beats):
        raise PlanError("Идентификаторы сцен повторяются.")
    start = 0
    for b in beats:
        if b.range_ms[0] != start:
            raise PlanError(f"{b.id}: пауза или наложение сцен.")
        start = b.range_ms[1]
    if start != duration:
        raise PlanError("Сцены должны покрывать весь запланированный хронометраж.")
    return beats


def decode_news(raw: object) -> NewsScript:
    row = _mapping(raw, "fixture")
    if (
        row.get("schema_version") != SCHEMA
        or row.get("synthetic") is not True
        or row.get("public_export_allowed") is not False
        or row.get("watermark") != MARK
    ):
        raise PlanError("Доступна только учебная фикстура с обязательной маркировкой.")
    city = _profile(row.get("city"))
    as_of = _str(row.get("clock"), "clock", 40)
    valid = _str(row.get("valid_until"), "valid_until", 40)
    clock = local_time(as_of, city.tz)
    if local_time(valid, city.tz) <= clock:
        raise PlanError("Срок выпуска уже истёк на момент снимка источников.")
    story = _id(row.get("story_key"), "story_key", _STORY)
    sources, revoked = _sources(row.get("sources"), city, clock)
    by_source = {s.id: s for s in sources}
    claims = _claims(row.get("claims"), by_source)
    by_claim = {c.id: c for c in claims}
    diagram = _diagram(row.get("schematic"), by_claim, by_source)
    duration = _integer(row.get("planned_duration_ms"), "planned_duration_ms")
    if not 35000 <= duration <= 50000 or duration % 100:
        raise PlanError("План: 35–50 секунд с шагом 100 мс (точный кадр при 30 fps).")
    script = NewsScript(
        story,
        city,
        as_of,
        valid,
        _str(row.get("brand_version"), "brand_version", 64),
        sources,
        claims,
        diagram,
        duration,
        _beats(row.get("beats"), by_claim, diagram, duration),
    )
    if revoked:
        raise RevokedSourceError(script, revoked)
    return script
