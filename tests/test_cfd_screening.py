from __future__ import annotations

import csv
import json
from typing import TYPE_CHECKING

import pytest

from aims import cfd_screening

if TYPE_CHECKING:
    from pathlib import Path


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
        "broker",
        "category",
        "section",
        "sector",
        "instrument_name",
        "ticker_symbol",
        "currency",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _sample_rows() -> list[dict[str, str]]:
    return [
        {
            "broker": "GMOクリック証券",
            "category": "株価指数CFD",
            "section": "先物",
            "sector": "",
            "instrument_name": "日本225",
            "ticker_symbol": "NK; NKD; NIY; NK",
            "currency": "JPY",
        },
        {
            "broker": "楽天証券",
            "category": "指数CFD",
            "section": "指数CFD",
            "sector": "",
            "instrument_name": "日本225",
            "ticker_symbol": "NKD; NIY",
            "currency": "JPY",
        },
        {
            "broker": "楽天証券",
            "category": "指数CFD",
            "section": "指数CFD",
            "sector": "",
            "instrument_name": "日本225ミニ",
            "ticker_symbol": "NIY; NK225M",
            "currency": "JPY",
        },
        {
            "broker": "GMOクリック証券",
            "category": "商品CFD",
            "section": "スポット取引",
            "sector": "",
            "instrument_name": "金スポット",
            "ticker_symbol": "XAU",
            "currency": "USD",
        },
        {
            "broker": "GMOクリック証券",
            "category": "株式CFD",
            "section": "株式CFD",
            "sector": "半導体",
            "instrument_name": "NVIDIA",
            "ticker_symbol": "NVDA",
            "currency": "USD",
        },
        {
            "broker": "GMOクリック証券",
            "category": "株式CFD",
            "section": "株式CFD",
            "sector": "",
            "instrument_name": "TestCorp",
            "ticker_symbol": "TEST",
            "currency": "USD",
        },
    ]


def test_build_universe_merges_overlapping_tickers(tmp_path: Path) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())

    universe = cfd_screening.build_universe(csv_path, commit="abc1234")
    assert universe["total_rows"] == 6
    assert universe["unique_instruments"] == 4
    assert universe["commit"] == "abc1234"
    assert universe["category_counts"] == {"index": 1, "commodity": 1, "equity": 2}

    nk = universe["instruments"][0]
    assert nk["primary_ticker"] == "NK"
    assert nk["tickers"] == ["NK", "NKD", "NIY", "NK225M"]
    assert nk["brokers"] == ["GMOクリック証券", "楽天証券"]
    assert universe["query_groups"]["equity:半導体"] == ["NVDA"]
    assert universe["query_groups"]["equity:未分類"] == ["TEST"]


def test_build_universe_empty_csv_and_missing_fields(tmp_path: Path) -> None:
    empty_csv = tmp_path / "empty.csv"
    _write_csv(empty_csv, [])
    with pytest.raises(ValueError, match="CSV has no data rows"):
        cfd_screening.build_universe(empty_csv)

    minimal_csv = tmp_path / "minimal.csv"
    _write_csv(
        minimal_csv,
        [
            {
                "broker": "",
                "category": "",
                "section": "",
                "sector": "",
                "instrument_name": "",
                "ticker_symbol": " ; ",
                "currency": "",
            }
        ],
    )
    universe = cfd_screening.build_universe(minimal_csv)
    assert universe["unique_instruments"] == 1
    assert universe["instruments"][0]["primary_ticker"] == "UNKNOWN"
    assert universe["instruments"][0]["category"] == "other"


def test_render_report_validates_and_enriches(tmp_path: Path) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())
    universe = cfd_screening.build_universe(csv_path, commit="deadbee")

    payload = {
        "macro_overview": "米長期金利が低下しリスク選好が後退。",
        "signals": [
            {
                "ticker": "XAU",
                "signal": "strong_buy",
                "catalyst": "米実質金利が前日比-15bps低下。",
                "rationale": "金価格の機会費用が大幅に低下。",
                "risk": "強い米雇用指標による金利反発。",
                "sources": [{"title": "Reuters", "url": "https://example.com/gold"}],
            },
            {
                "ticker": "NIY",
                "signal": "strong_sell",
                "catalyst": "日銀がタカ派発言で急激な円高進行。",
                "rationale": "輸出株比率の高い日経平均に強い逆風。",
                "risk": "当局の円安方向への牽制発言。",
                "sources": [{"title": "", "url": "https://example.com/nikkei"}],
            },
        ],
    }

    report = cfd_screening.render_report(universe, payload, target_date="2026-12-18")
    assert "対象日: 2026-12-18" in report
    assert "`deadbee`" in report
    assert "**金スポット (XAU)** | GMOクリック証券 | 商品 (コモディティ)" in report
    expected_nk = (
        "**日本225 / 日本225ミニ (NK)** | GMOクリック証券・楽天証券 | 株価指数・ETF指数"
    )
    assert expected_nk in report
    assert "[Reuters](https://example.com/gold)" in report
    assert "[https://example.com/nikkei](https://example.com/nikkei)" in report


def test_render_report_single_side_and_empty(tmp_path: Path) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())
    universe = cfd_screening.build_universe(csv_path)

    empty_report = cfd_screening.render_report(
        universe, {"signals": []}, target_date="2026-12-18"
    )
    assert "該当なし" in empty_report
    assert "## 当日の主要マクロ概況" not in empty_report

    buy_only = cfd_screening.render_report(
        universe,
        {
            "signals": [
                {
                    "ticker": "XAU",
                    "signal": "strong_buy",
                    "catalyst": "a",
                    "rationale": "b",
                    "risk": "c",
                    "sources": [{"title": "S", "url": "https://example.com"}],
                }
            ]
        },
        target_date="2026-12-18",
    )
    assert "## 強い売りシグナル\n- 該当なし" in buy_only

    sell_only = cfd_screening.render_report(
        universe,
        {
            "signals": [
                {
                    "ticker": "XAU",
                    "signal": "strong_sell",
                    "catalyst": "a",
                    "rationale": "b",
                    "risk": "c",
                    "sources": [{"title": "S", "url": "https://example.com"}],
                }
            ]
        },
        target_date="2026-12-18",
    )
    assert "## 強い買いシグナル\n- 該当なし" in sell_only


def test_render_report_validation_errors(tmp_path: Path) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())
    universe = cfd_screening.build_universe(csv_path, commit="1111111")
    universe["instruments"].append({
        "canonical_id": "other:",
        "primary_ticker": "",
        "tickers": [],
    })

    with pytest.raises(TypeError, match=r"payload\.signals must be a list"):
        cfd_screening.render_report(universe, {"signals": "bad"}, "2026-12-18")

    with pytest.raises(TypeError, match=r"signals\[0\] must be an object"):
        cfd_screening.render_report(universe, {"signals": ["bad"]}, "2026-12-18")

    with pytest.raises(ValueError, match="not in the aims CSV universe"):
        cfd_screening.render_report(
            universe, {"signals": [{"ticker": "ZZZZ"}]}, "2026-12-18"
        )

    with pytest.raises(ValueError, match="Duplicate signal"):
        cfd_screening.render_report(
            universe,
            {
                "signals": [
                    {
                        "ticker": "NK",
                        "signal": "strong_buy",
                        "catalyst": "a",
                        "rationale": "b",
                        "risk": "c",
                        "sources": [{"title": "S", "url": "https://example.com"}],
                    },
                    {
                        "ticker": "NKD",
                        "signal": "strong_sell",
                        "catalyst": "a",
                        "rationale": "b",
                        "risk": "c",
                        "sources": [{"title": "S", "url": "https://example.com"}],
                    },
                ]
            },
            "2026-12-18",
        )

    with pytest.raises(ValueError, match=r"signals\[0\]\.signal"):
        cfd_screening.render_report(
            universe,
            {"signals": [{"ticker": "XAU", "signal": "hold"}]},
            "2026-12-18",
        )

    with pytest.raises(ValueError, match=r"signals\[0\]\.catalyst"):
        cfd_screening.render_report(
            universe,
            {"signals": [{"ticker": "XAU", "signal": "strong_buy", "catalyst": ""}]},
            "2026-12-18",
        )

    with pytest.raises(ValueError, match=r"signals\[0\]\.sources must be a non-empty"):
        cfd_screening.render_report(
            universe,
            {
                "signals": [
                    {
                        "ticker": "XAU",
                        "signal": "strong_buy",
                        "catalyst": "a",
                        "rationale": "b",
                        "risk": "c",
                        "sources": [],
                    }
                ]
            },
            "2026-12-18",
        )

    with pytest.raises(
        TypeError, match=r"signals\[0\]\.sources\[0\] must be an object"
    ):
        cfd_screening.render_report(
            universe,
            {
                "signals": [
                    {
                        "ticker": "XAU",
                        "signal": "strong_buy",
                        "catalyst": "a",
                        "rationale": "b",
                        "risk": "c",
                        "sources": ["not-a-dict"],
                    }
                ]
            },
            "2026-12-18",
        )

    with pytest.raises(ValueError, match="invalid"):
        cfd_screening.render_report(
            universe,
            {
                "signals": [
                    {
                        "ticker": "XAU",
                        "signal": "strong_buy",
                        "catalyst": "a",
                        "rationale": "b",
                        "risk": "c",
                        "sources": [{"title": "S", "url": "javascript:alert(1)"}],
                    }
                ]
            },
            "2026-12-18",
        )


def test_cli_universe_and_render_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())
    universe_path = tmp_path / "out" / "universe.json"
    signals_path = tmp_path / "signals.json"
    report_path = tmp_path / "out" / "report.md"

    # universe to stdout
    assert cfd_screening.main(["universe", "--csv", str(csv_path)]) == 0
    stdout_uni = json.loads(capsys.readouterr().out)
    assert stdout_uni["unique_instruments"] == 4

    # universe to file
    assert (
        cfd_screening.main([
            "universe",
            "--csv",
            str(csv_path),
            "--commit",
            "abc1234",
            "--out",
            str(universe_path),
        ])
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["unique_instruments"] == 4
    assert universe_path.is_file()

    # render-report to stdout and to file
    signals_path.write_text(
        json.dumps({"macro_overview": "概況", "signals": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert (
        cfd_screening.main([
            "render-report",
            "--universe",
            str(universe_path),
            "--signals",
            str(signals_path),
            "--date",
            "2026-12-18",
        ])
        == 0
    )
    assert "対象日: 2026-12-18" in capsys.readouterr().out

    assert (
        cfd_screening.main([
            "render-report",
            "--universe",
            str(universe_path),
            "--signals",
            str(signals_path),
            "--date",
            "2026-12-18",
            "--out",
            str(report_path),
        ])
        == 0
    )
    capsys.readouterr()
    assert report_path.is_file()

    # error handling returns exit code 1
    assert cfd_screening.main(["universe", "--csv", str(tmp_path / "missing.csv")]) == 1
    assert "ERROR:" in capsys.readouterr().err


def test_detect_git_commit_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "cfd_instruments.csv"
    _write_csv(csv_path, _sample_rows())

    class _FakeProc:
        stdout = "abc9999\n"

    monkeypatch.setattr(
        cfd_screening.subprocess,
        "run",
        lambda *_a, **_kw: _FakeProc(),
    )
    assert cfd_screening._detect_git_commit(csv_path) == "abc9999"

    def _raise(*_a: object, **_kw: object) -> object:
        raise FileNotFoundError

    monkeypatch.setattr(cfd_screening.subprocess, "run", _raise)
    assert cfd_screening._detect_git_commit(csv_path) == ""
