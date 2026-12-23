"""Read-only-network acceptance for the isolated Phase A editorial path."""

from __future__ import annotations

import json
import shutil
import socket
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from omemo_content_factory.application.city_news import MARK, PlanError, decode_news
from omemo_content_factory.infrastructure import city_news_cli
from omemo_content_factory.infrastructure.city_news_cli import read_plan
from omemo_content_factory.infrastructure.city_news_store import PilotStore

FIXTURE = Path(__file__).resolve().parents[1] / "docs/examples/city-news/pilot.synthetic.json"


def _input() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return payload


def test_reposts_dedup_without_conflating_story_and_revision(tmp_path: Path) -> None:
    store = PilotStore(tmp_path)
    original = read_plan(FIXTURE)
    assert store.plan(original)
    raw = _input()
    raw["sources"][0]["aliases"] = ["fixture://training-city/republished"]
    alias = decode_news(raw)
    assert alias.run_id == original.run_id
    assert not store.plan(alias)
    raw["story_key"] = "fixture:second-story"
    distinct = decode_news(raw)
    assert distinct.beats[0].overlay == original.beats[0].overlay
    assert distinct.run_id != original.run_id
    assert store.plan(distinct)
    raw["story_key"] = original.story_key
    raw["sources"][0]["excerpt"] += " Уточнение редактора."
    revised = decode_news(raw)
    assert store.plan(revised)
    assert store.history(original.run_id).superseded_by == revised.run_id
    assert store.history(distinct.run_id).superseded_by is None
    assert not store.plan(original)
    assert store.history(original.run_id).script.digest == original.digest


def test_numeric_provenance_and_unverified_geometry_rejected() -> None:
    raw = _input()
    raw["beats"][1]["claims"] = []
    with pytest.raises(PlanError, match=r"число.*без опоры"):
        decode_news(raw)
    raw = _input()
    raw["beats"][1]["overlay"] = "2 февраля · 09:00–17:00"
    with pytest.raises(PlanError, match=r"число.*без опоры"):
        decode_news(raw)
    raw["claims"][0]["evidence"] = "09:00–17:00"
    with pytest.raises(PlanError, match="отсутствует в источнике"):
        decode_news(raw)
    raw = _input()
    raw["schematic"]["path"] = [[0.5, 0.28], [0.5, 0.72]]
    with pytest.raises(PlanError, match="маршрут"):
        decode_news(raw)
    raw = _input()
    raw["sources"][1]["uri"] = "fixture://another-city/library/site-plan"
    with pytest.raises(PlanError, match="источник этого города"):
        decode_news(raw)


def test_local_day_boundary_and_expiry() -> None:
    raw = _input()
    raw["clock"] = "2030-02-01T22:00:00+09:00"
    script = decode_news(raw)
    before = script.check_time("2030-02-01T14:59:59+00:00")
    after = script.check_time("2030-02-01T15:00:00+00:00")
    assert before.day == 1 and after.day == 2
    assert after.hour == 0
    with pytest.raises(PlanError, match="истёк"):
        script.check_time(script.valid_until)


def _require_media() -> None:
    pytest.importorskip("PIL")
    pytest.importorskip("espeakng_loader")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("local FFmpeg/ffprobe are not installed")


def test_schematic_north_and_south_are_not_mirrored(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageColor

    from omemo_content_factory.infrastructure.city_news_cards import TEAL, Studio, frame
    from omemo_content_factory.infrastructure.city_news_render import find_font

    script = read_plan(FIXTURE)
    usual, yard = script.schematic.anchors
    assert (usual.label, yard.label) == ("Главный вход", "Вход со двора")
    bottom, top = Studio.project(usual.xy), Studio.project(yard.xy)
    assert bottom[0] == top[0] and bottom[1] > top[1]
    out = tmp_path / "schematic.png"
    frame(script, script.beats[3], find_font(None), out)
    with Image.open(out) as rendered:
        assert rendered.getpixel(top) == ImageColor.getrgb(TEAL)
        assert rendered.getpixel(bottom) != rendered.getpixel(top)


def test_cli_resume_review_and_safe_local_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _require_media()
    from omemo_content_factory.infrastructure import city_news_render as media

    def no_socket(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Pilot must not open Python network connections")

    def stopped(_folder: Path, _duration: float) -> None:
        raise PlanError("test cutoff after media checkpoints")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-read")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "do-not-read")
    workspace = tmp_path / "pilot"
    script = read_plan(FIXTURE)
    run = script.run_id
    current = ["--city", script.city.id, "--current", str(FIXTURE)]
    dest = ["--to", str(tmp_path / "export")]

    def _cli(args: list[str], failure: str = "") -> dict[str, Any]:
        status = city_news_cli.main(["--workspace", str(workspace), *args])
        output = capsys.readouterr()
        if failure:
            assert status == 2, output
            assert failure in output.err
            return {}
        assert status == 0, output
        result: dict[str, Any] = json.loads(output.out)
        return result

    first = _cli(["plan", str(FIXTURE), "--offline"])
    assert first["created"] and first["external_operations"] == 0
    preview = _cli(["preview", run, "--diagrams"])
    assert preview["watermark"] == MARK
    assert set(preview["diagram_previews"]) == {"b3", "b4"}
    assert all(
        Path(path).read_bytes().startswith(b"\x89PNG")
        for path in preview["diagram_previews"].values()
    )
    assert preview["state"] == {}
    assert not list((workspace / "assets").glob("*.pcm"))
    assert not _cli(["plan", str(FIXTURE), "--offline"])["created"]
    _cli(["render", run, *current], "Сначала согласуйте")
    _cli(["approve-plan", run, *current, "--sha256", script.digest, "--reviewer", "QA"])
    with monkeypatch.context() as broken:
        broken.setattr(media, "_join", stopped)
        _cli(["render", run, *current], "test cutoff")
    assert _cli(["preview", run])["state"].get("files") is None
    result = _cli(["render", run, *current])
    report = result["verification"]
    assert report["new_assets"] == 0 and report["reused_assets"] >= 12
    assert report["external_operations"] == report["paid_operations"] == 0
    assert report["duration_s"] == 43 and report["av_delta_s"] <= 0.1
    assert (report["width"], report["height"], report["fps"]) == (720, 1280, 30)
    assert report["decode"] == "ok" and report["voice"].startswith("espeakng-loader")
    assert -18 <= report["loudness_lufs"] <= -14 and report["true_peak_dbtp"] <= -1
    video = Path(result["preview"])
    captions = video.with_suffix(".srt")
    cues = captions.read_text(encoding="utf-8").strip().split("\n\n")
    starts_ends = [
        tuple(
            datetime.strptime(timestamp, "%H:%M:%S,%f").time()
            for timestamp in cue.splitlines()[1].split(" --> ")
        )
        for cue in cues
    ]
    assert len(cues) == report["cue_count"] >= 10
    assert all(
        start < end < datetime.strptime("00:00:43", "%H:%M:%S").time() for start, end in starts_ends
    )
    assert all(left[1] <= right[0] for left, right in pairwise(starts_ends))
    assert "Второго февраля" in cues[2]
    assert _cli(["render", run, *current])["reused"]
    _cli(["export", run, *current, *dest], "Требуется отдельное")
    _cli(["review", run, *current, "--sha256", script.digest, "--reviewer", "QA"], "отличается")
    _cli(["review", run, *current, "--sha256", result["files"]["preview.mp4"], "--reviewer", "QA"])
    _cli(["export", run, *current, *dest, "--publication"], "нельзя")
    _cli(["export", run, *current, *dest, "--city", "wrong-city"], "не совпадает")
    original_copy = shutil.copyfileobj
    copied = 0

    def _fail_second(source: BinaryIO, target: BinaryIO) -> None:
        nonlocal copied
        copied += 1
        if copied == 2:
            raise OSError("test cutoff after first exported file")
        original_copy(source, target)

    with monkeypatch.context() as broken:
        broken.setattr(shutil, "copyfileobj", _fail_second)
        _cli(["export", run, *current, *dest], "test cutoff")
    assert copied == 2
    assert not (tmp_path / "export").exists()
    assert not list(tmp_path.glob(".city-news-export-*"))
    exported = Path(_cli(["export", run, *current, *dest])["export"])
    manifest = json.loads((exported / "manifest.json").read_text())
    assert manifest["watermark"] == MARK and not manifest["public_export_allowed"]
    assert (exported / "preview.mp4").read_bytes() == video.read_bytes()
    _cli(["export", run, *current, *dest], "уже существует")
    captions.write_text("changed")
    _cli(["export", run, *current, *dest], "Изменился отпечаток")


@pytest.mark.parametrize("reason", ["changed", "revoked", "expired"])
def test_source_revisions_disable_old_run(
    reason: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "pilot"
    script = read_plan(FIXTURE)
    base = ["--workspace", str(workspace)]
    assert city_news_cli.main([*base, "plan", str(FIXTURE), "--offline"]) == 0
    approval = [
        "approve-plan",
        script.run_id,
        "--city",
        script.city.id,
        "--sha256",
        script.digest,
        "--reviewer",
        "QA",
    ]
    assert city_news_cli.main([*base, *approval]) == 0
    current = tmp_path / "input.json"
    raw = _input()
    extra: list[str] = []
    if reason == "changed":
        raw["sources"][0]["excerpt"] += " Уточнение."
    elif reason == "revoked":
        raw["sources"][0]["revoked"] = True
    else:
        extra = ["--at", script.valid_until]
    current.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert city_news_cli.main([*base, *approval, "--current", str(current), *extra]) == 2
    assert city_news_cli.main([*base, *approval, "--current", str(FIXTURE)]) == 2
    stored = PilotStore(workspace).history(script.run_id)
    assert stored.script.digest == script.digest
    assert stored.superseded_by if reason == "changed" else stored.state["invalidated"] == reason
    assert capsys.readouterr().err


def test_plan_imports_exact_revocation_but_ignores_counterfeit_sources(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "pilot"
    script = read_plan(FIXTURE)
    base = ["--workspace", str(workspace)]
    plan = ["plan", str(FIXTURE), "--offline"]
    approval = [
        "approve-plan",
        script.run_id,
        "--city",
        script.city.id,
        "--sha256",
        script.digest,
        "--reviewer",
        "QA",
    ]
    assert city_news_cli.main([*base, *plan]) == 0
    assert city_news_cli.main([*base, *approval]) == 0
    current = tmp_path / "revocation.json"
    revoke = [*base, "plan", str(current), "--offline"]
    raw = _input()
    raw["sources"][0]["revoked"] = True

    def _save() -> None:
        current.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    original_uri, original_story = raw["sources"][0]["uri"], raw["story_key"]
    original_text = raw["sources"][0]["excerpt"]
    for change in ("other-source", "other-story", "other-version", "invalid-diagram"):
        if change == "other-source":
            raw["sources"][0]["uri"] = "fixture://training-city/unknown-notice"
        elif change == "other-story":
            raw["story_key"] = "fixture:unrelated"
        elif change == "other-version":
            raw["sources"][0]["excerpt"] += " Другая версия текста."
        else:
            raw["schematic"]["path"] = [[0.5, 0.28], [0.5, 0.72]]
        _save()
        assert city_news_cli.main(revoke) == 2
        assert city_news_cli.main([*base, *approval]) == 0
        raw["sources"][0]["uri"], raw["story_key"] = original_uri, original_story
        raw["schematic"]["path"] = None
        raw["sources"][0]["excerpt"] = original_text

    _save()
    assert city_news_cli.main(revoke) == 2
    stored = PilotStore(workspace).history(script.run_id)
    assert stored.script.digest == script.digest
    assert stored.state["revoked_sources"] == ["s1"]
    assert stored.state["invalidated"] == "revoked"
    assert city_news_cli.main([*base, *approval, "--current", str(FIXTURE)]) == 2
    assert "просрочен или отозван" in capsys.readouterr().err


def test_atomic_export_does_not_replace_empty_race_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    content = source / "preview.srt"
    content.write_text("test", encoding="utf-8")
    target = tmp_path / "export"
    move = city_news_cli._move_without_replacing

    def _new_directory(staged: Path, destination: Path) -> None:
        # Simulate another writer claiming the final name after all files have been copied.
        destination.mkdir()
        move(staged, destination)

    monkeypatch.setattr(city_news_cli, "_move_without_replacing", _new_directory)
    with pytest.raises(PlanError, match="уже существует"):
        city_news_cli._publish_bundle(
            source, {content.name: city_news_cli._sha(content)}, {}, target
        )
    assert target.is_dir() and not list(target.iterdir())
    assert not list(tmp_path.glob(".city-news-export-*"))
