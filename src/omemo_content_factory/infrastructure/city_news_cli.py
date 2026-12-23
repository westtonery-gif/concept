"""Editor-facing phase-A workflow. Run: city-news --help."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import cast

from omemo_content_factory.application.city_news import (
    MARK,
    NewsScript,
    PlanError,
    RevokedSourceError,
    canonical_json,
    decode_news,
    local_time,
)
from omemo_content_factory.infrastructure.city_news_store import PilotRun, PilotStore

FILES = ("preview.mp4", "preview.srt", "verification.json")
DESTINATION = "local-synthetic-preview"


def read_plan(path: Path) -> NewsScript:
    with path.open("rb") as file:
        data = file.read(160_001)
    if len(data) > 160_000:
        raise PlanError("Входной JSON превышает 160 КБ.")
    return decode_news(json.loads(data))


def _dump(result: object) -> None:
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _descriptor(store: PilotStore, run: PilotRun) -> tuple[Path, dict[str, str]]:
    key = run.state.get("folder")
    if not isinstance(key, str) or not re.fullmatch(r"render-[a-z0-9_]{8}", key):
        raise PlanError("Технически проверенного ролика нет.")
    folder = store.root / "runs" / run.script.run_id / key
    expected = run.state.get("files")
    if not isinstance(expected, dict) or set(expected) != set(FILES):
        raise PlanError("Нет проверочного манифеста.")
    actual = {name: _sha(folder / name) for name in FILES if (folder / name).is_file()}
    if actual != expected:
        raise PlanError("Изменился отпечаток медиа, титров или отчёта. Нужен новый рендер.")
    return folder, actual


def _seal(script: NewsScript, files: dict[str, str]) -> str:
    payload = canonical_json([script.city.id, script.digest, DESTINATION, MARK, files]).encode()
    return hashlib.sha256(payload).hexdigest()


def _latest(store: PilotStore, args: argparse.Namespace) -> None:
    record = store.history(args.run)
    script = record.script
    if args.city != script.city.id:
        raise PlanError("Профиль города не совпадает с выпуском.")
    if args.current:
        try:
            current = read_plan(args.current)
        except RevokedSourceError as error:
            if (error.city, error.story) == (script.city.id, script.story_key):
                store.invalidate(args.run, "revoked")
            raise
        except PlanError:
            # An invalid current source pack cannot authorize export. Do not poison unrelated runs.
            raise PlanError("Текущая версия источников не прошла проверку.") from None
        if (current.city.id, current.story_key) != (script.city.id, script.story_key):
            raise PlanError("Передан пакет источников другой редакции или события.")
        if script.digest != current.digest:
            store.plan(current)
            raise PlanError("Источники или сценарий изменились; требуется новая редакция.")
    if args.at is not None:
        checked = local_time(args.at, script.city.tz, local_offset=False)
        if checked >= local_time(script.valid_until, script.city.tz):
            store.invalidate(args.run, "expired")
    script.check_time(args.at)


def _plan(store: PilotStore, args: argparse.Namespace) -> None:
    script = read_plan(args.fixture)
    script.check_time()
    created = store.plan(script)
    _dump(
        {
            "run_id": script.run_id,
            "plan_sha256": script.digest,
            "created": created,
            "duration_ms": script.planned_duration_ms,
            "city_id": script.city.id,
            "external_operations": 0,
            "paid_operations": 0,
            "next": "preview → approve-plan → render",
        }
    )


def _preview(store: PilotStore, args: argparse.Namespace) -> None:
    run = store.history(args.run)
    script = run.script
    payload = json.loads(script.canonical())
    payload.update(
        run_id=script.run_id,
        plan_sha256=script.digest,
        state=run.state,
        superseded_by=run.superseded_by,
    )
    _dump(payload)


def _approve(store: PilotStore, args: argparse.Namespace) -> None:
    _latest(store, args)
    with store.edit(args.run) as record:
        if args.sha256 != record.script.digest:
            raise PlanError("Для согласования нужен точный отпечаток плана из preview.")
        record.state["approval"] = {"plan": args.sha256, "by": args.reviewer, "budget": 0}
    _dump({"run_id": args.run, "approved_plan": args.sha256, "paid_budget": 0})


def _render(store: PilotStore, args: argparse.Namespace) -> None:
    from omemo_content_factory.infrastructure.city_news_render import profile, render

    _latest(store, args)
    with store.edit(args.run) as record:
        approval = record.state.get("approval")
        if not isinstance(approval, dict) or approval.get("plan") != record.script.digest:
            raise PlanError("Сначала согласуйте факты, схему и нулевой бюджет: approve-plan.")
        font, identity = profile(args.font)
        if "files" in record.state and record.state.get("render_profile") == identity:
            try:
                folder, actual = _descriptor(store, record)
            except PlanError:
                pass  # Keep the damaged edition for audit; build a fresh one separately.
            else:
                _dump({"preview": str(folder / "preview.mp4"), "files": actual, "reused": True})
                return
        versions = store.root / "runs" / args.run
        versions.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="staging-", dir=versions) as temp:
            stage = Path(temp)
            report = render(record.script, store.root, stage, font)
            folder = Path(tempfile.mkdtemp(prefix="render-", dir=versions))
            files = {f: _sha(stage / f) for f in FILES}
            for file in FILES:
                (stage / file).replace(folder / file)
        record.state.update(
            folder=folder.name, files=files, verification=report, render_profile=identity
        )
        record.state.pop("final_review", None)
    _dump({"preview": str(folder / "preview.mp4"), "files": files, "verification": report})


def _review(store: PilotStore, args: argparse.Namespace) -> None:
    _latest(store, args)
    with store.edit(args.run) as record:
        _, files = _descriptor(store, record)
        if args.sha256 != files["preview.mp4"]:
            raise PlanError("Отпечаток просмотренного MP4 отличается.")
        seal = _seal(record.script, files)
        record.state["final_review"] = {"by": args.reviewer, "seal": seal}
    _dump({"run_id": args.run, "approved_preview": args.sha256, "destination": DESTINATION})


def _export(store: PilotStore, args: argparse.Namespace) -> None:
    if args.publication:
        raise PlanError("Учебный выпуск нельзя выдавать для публикации даже после одобрения.")
    _latest(store, args)
    with store.edit(args.run) as record:
        folder, files = _descriptor(store, record)
        review = record.state.get("final_review")
        if not isinstance(review, dict) or review.get("seal") != _seal(record.script, files):
            raise PlanError("Требуется отдельное одобрение конкретного MP4, титров и отчёта.")
        dest = args.to.resolve()
        if dest.exists():
            raise PlanError("Папка экспорта уже существует; чужие файлы не перезаписываются.")
        dest.mkdir(parents=True, exist_ok=False)
        for file in FILES:
            with (dest / file).open("xb") as target, (folder / file).open("rb") as source:
                shutil.copyfileobj(source, target)
            if _sha(dest / file) != files[file]:
                raise PlanError("Экспорт не прошёл контрольную сумму.")
        (dest / "manifest.json").write_text(
            canonical_json(
                {
                    "city_id": record.script.city.id,
                    "run_id": args.run,
                    "synthetic": True,
                    "destination": DESTINATION,
                    "watermark": MARK,
                    "plan_sha256": record.script.digest,
                    "public_export_allowed": False,
                    "files": files,
                    "review": review,
                }
            )
            + "\n",
            encoding="utf-8",
        )
    _dump({"export": str(dest), "purpose": DESTINATION})


def _reviewer(value: str) -> str:
    result = value.strip()
    if not result or len(result) > 80 or any(ord(char) < 32 for char in result):
        raise argparse.ArgumentTypeError("Укажите имя проверяющего (1–80 знаков).")
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Городские новости: полностью локальный учебный пилот."
    )
    parser.add_argument("--workspace", type=Path, default=Path(".omemo/city-news"))
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="проверить и сохранить учебный сценарий")
    plan.add_argument("fixture", type=Path)
    plan.add_argument("--offline", action="store_true", required=True)
    preview = commands.add_parser("preview", help="показать источники, схему, состояние и SHA")
    preview.add_argument("run")
    for name in ("approve-plan", "render", "review", "export"):
        command = commands.add_parser(name)
        command.add_argument("run")
        command.add_argument("--city", required=True)
        command.add_argument("--at", help="время проверки ISO 8601 с часовым поясом")
        command.add_argument("--current", type=Path, required=name == "export")
        if name in {"approve-plan", "review"}:
            command.add_argument("--sha256", required=True)
            command.add_argument("--reviewer", required=True, type=_reviewer)
        elif name == "render":
            command.add_argument("--font", type=Path)
        else:
            command.add_argument("--to", required=True, type=Path)
            command.add_argument("--publication", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    commands = {
        "plan": _plan,
        "preview": _preview,
        "approve-plan": _approve,
        "render": _render,
        "review": _review,
        "export": _export,
    }
    try:
        commands[cast(str, args.command)](PilotStore(args.workspace), args)
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"Городские новости: {error}", file=sys.stderr)
        return 2
    except ImportError:
        print(
            "Установите локальные зависимости: python -m pip install -e '.[city-news]'.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
