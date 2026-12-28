"""Deterministic helpers for daily CFD fundamental screening.

Subcommands (stdlib-only):
  - ``universe``: Parse and deduplicate ``data/cfd_instruments.csv`` across brokers,
    normalize categories, and emit compact batch query groups as JSON.
  - ``render-report``: Validate signal JSON against the generated universe,
    enrich metadata from CSV (never trusting external broker/name fields),
    and render the final Japanese Markdown report.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast
from urllib.parse import urlparse

VALID_SIGNALS: Final = frozenset({"strong_buy", "strong_sell"})
VALID_URL_SCHEMES: Final = frozenset({"http", "https"})

CATEGORY_MAP: Final[dict[str, str]] = {
    "株価指数CFD": "index",
    "指数CFD": "index",
    "商品CFD": "commodity",
    "株式CFD": "equity",
    "バラエティCFD": "variety",
}

CATEGORY_LABELS_JA: Final[dict[str, str]] = {
    "index": "株価指数・ETF指数",
    "commodity": "商品 (コモディティ)",
    "equity": "個別株",
    "variety": "バラエティ (REIT・レバETF等)",
    "other": "その他",
}

CATEGORY_ORDER: Final[dict[str, int]] = {
    "index": 0,
    "commodity": 1,
    "equity": 2,
    "variety": 3,
    "other": 4,
}


@dataclass(frozen=True, slots=True)
class InstrumentRecord:
    canonical_id: str
    primary_ticker: str
    tickers: list[str]
    names: list[str]
    brokers: list[str]
    category: str
    raw_categories: list[str]
    sectors: list[str]
    currencies: list[str]


def _parse_tickers(raw: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for part in raw.split(";"):
        token = part.strip().upper()
        if token and token not in seen:
            seen.add(token)
            result.append(token)
    return result


def _normalize_category(raw: str) -> str:
    return CATEGORY_MAP.get(raw.strip(), "other")


def _ordered_unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _detect_git_commit(csv_path: Path) -> str:
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(csv_path.resolve().parent),
                "rev-parse",
                "--short",
                "HEAD",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return ""
    return proc.stdout.strip()


def _merge_groups(rows: list[dict[str, str]]) -> list[list[dict[str, str]]]:
    parent = list(range(len(rows)))

    def find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    token_owner: dict[str, int] = {}
    for idx, row in enumerate(rows):
        for ticker in _parse_tickers(row.get("ticker_symbol", "")):
            if ticker in token_owner:
                union(idx, token_owner[ticker])
            else:
                token_owner[ticker] = idx

    grouped: dict[int, list[dict[str, str]]] = defaultdict(list)
    for idx, row in enumerate(rows):
        grouped[find(idx)].append(row)
    return list(grouped.values())


def _build_query_groups(instruments: list[InstrumentRecord]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for item in instruments:
        if item.category == "equity":
            sector = item.sectors[0] if item.sectors else "未分類"
            key = f"equity:{sector}"
        else:
            key = item.category
        groups[key].append(item.primary_ticker)
    return {k: sorted(v) for k, v in sorted(groups.items())}


def build_universe(csv_path: Path, commit: str = "") -> dict[str, Any]:
    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    if not rows:
        msg = f"CSV has no data rows: {csv_path}"
        raise ValueError(msg)

    resolved_commit = commit.strip() or _detect_git_commit(csv_path)
    broker_counts = Counter(
        row.get("broker", "").strip() for row in rows if row.get("broker", "").strip()
    )
    grouped_rows = _merge_groups(rows)

    instruments: list[InstrumentRecord] = []
    for group in grouped_rows:
        tickers = _ordered_unique([
            t for row in group for t in _parse_tickers(row.get("ticker_symbol", ""))
        ])
        names = _ordered_unique([row.get("instrument_name", "") for row in group])
        brokers = sorted(_ordered_unique([row.get("broker", "") for row in group]))
        raw_categories = _ordered_unique([row.get("category", "") for row in group])
        norm_cats = sorted(
            {_normalize_category(c) for c in raw_categories},
            key=lambda c: CATEGORY_ORDER.get(c, 99),
        )
        category = norm_cats[0] if norm_cats else "other"
        sectors = _ordered_unique([row.get("sector", "") for row in group])
        currencies = _ordered_unique([row.get("currency", "") for row in group])
        primary_ticker = tickers[0] if tickers else (names[0] if names else "UNKNOWN")
        canonical_id = f"{category}:{primary_ticker}"
        instruments.append(
            InstrumentRecord(
                canonical_id=canonical_id,
                primary_ticker=primary_ticker,
                tickers=tickers,
                names=names,
                brokers=brokers,
                category=category,
                raw_categories=raw_categories,
                sectors=sectors,
                currencies=currencies,
            )
        )

    instruments.sort(
        key=lambda item: (CATEGORY_ORDER.get(item.category, 99), item.primary_ticker)
    )
    category_counts = Counter(item.category for item in instruments)

    return {
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "source_csv": str(csv_path),
        "commit": resolved_commit,
        "total_rows": len(rows),
        "unique_instruments": len(instruments),
        "broker_counts": dict(sorted(broker_counts.items())),
        "category_counts": {
            k: category_counts[k]
            for k in sorted(category_counts, key=lambda c: CATEGORY_ORDER.get(c, 99))
        },
        "query_groups": _build_query_groups(instruments),
        "instruments": [asdict(item) for item in instruments],
    }


def _validate_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme in VALID_URL_SCHEMES and bool(parsed.netloc)


def _index_universe(universe: dict[str, Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    raw_items = cast("list[dict[str, Any]]", universe.get("instruments", []))
    for item in raw_items:
        for ticker in cast("list[str]", item.get("tickers", [])):
            index[ticker.strip().upper()] = item
        primary = str(item.get("primary_ticker", "")).strip().upper()
        if primary:
            index[primary] = item
    return index


def _validate_signal_entry(
    entry: object,
    idx: int,
    ticker_index: dict[str, dict[str, Any]],
    seen_canonical: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(entry, dict):
        msg = f"signals[{idx}] must be an object"
        raise TypeError(msg)
    data = cast("dict[str, Any]", entry)

    ticker = str(data.get("ticker", "")).strip().upper()
    if not ticker or ticker not in ticker_index:
        msg = f"signals[{idx}].ticker '{ticker}' is not in the aims CSV universe"
        raise ValueError(msg)

    inst = ticker_index[ticker]
    canonical_id = str(inst["canonical_id"])
    if canonical_id in seen_canonical:
        msg = f"Duplicate signal for instrument '{canonical_id}' (ticker '{ticker}')"
        raise ValueError(msg)
    seen_canonical.add(canonical_id)

    signal = str(data.get("signal", "")).strip().lower()
    if signal not in VALID_SIGNALS:
        msg = f"signals[{idx}].signal '{signal}' must be one of {sorted(VALID_SIGNALS)}"
        raise ValueError(msg)

    for field in ("catalyst", "rationale", "risk"):
        val = str(data.get(field, "")).strip()
        if not val:
            msg = f"signals[{idx}].{field} must be non-empty"
            raise ValueError(msg)

    raw_sources = data.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        msg = f"signals[{idx}].sources must be a non-empty list"
        raise ValueError(msg)

    cleaned_sources: list[dict[str, str]] = []
    for s_idx, src in enumerate(cast("list[object]", raw_sources)):
        if not isinstance(src, dict):
            msg = f"signals[{idx}].sources[{s_idx}] must be an object"
            raise TypeError(msg)
        src_dict = cast("dict[str, Any]", src)
        url = str(src_dict.get("url", "")).strip()
        if not _validate_url(url):
            msg = f"signals[{idx}].sources[{s_idx}].url is invalid: '{url}'"
            raise ValueError(msg)
        title = str(src_dict.get("title", "")).strip() or url
        cleaned_sources.append({"title": title, "url": url})

    normalized = {
        "ticker": ticker,
        "signal": signal,
        "catalyst": str(data["catalyst"]).strip(),
        "rationale": str(data["rationale"]).strip(),
        "risk": str(data["risk"]).strip(),
        "sources": cleaned_sources,
    }
    return normalized, inst


def _format_signal_item(entry: dict[str, Any], inst: dict[str, Any]) -> list[str]:
    names = " / ".join(cast("list[str]", inst.get("names", [])))
    primary = str(inst.get("primary_ticker", entry["ticker"]))
    brokers = "・".join(cast("list[str]", inst.get("brokers", [])))
    cat_key = str(inst.get("category", "other"))
    cat_label = CATEGORY_LABELS_JA.get(cat_key, cat_key)
    links = "、".join(
        f"[{src['title']}]({src['url']})"
        for src in cast("list[dict[str, str]]", entry["sources"])
    )
    return [
        f"- **{names} ({primary})** | {brokers} | {cat_label}",
        f"  - 主要カタリスト: {entry['catalyst']}",
        f"  - 判断根拠: {entry['rationale']}",
        f"  - リスク・無効化要因: {entry['risk']}",
        f"  - 出典: {links}",
    ]


def render_report(
    universe: dict[str, Any],
    payload: dict[str, Any],
    target_date: str,
) -> str:
    raw_signals = payload.get("signals")
    if not isinstance(raw_signals, list):
        msg = "payload.signals must be a list"
        raise TypeError(msg)

    ticker_index = _index_universe(universe)
    seen_canonical: set[str] = set()
    buys: list[tuple[dict[str, Any], dict[str, Any]]] = []
    sells: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for idx, entry in enumerate(cast("list[object]", raw_signals)):
        normalized, inst = _validate_signal_entry(
            entry, idx, ticker_index, seen_canonical
        )
        if normalized["signal"] == "strong_buy":
            buys.append((normalized, inst))
        else:
            sells.append((normalized, inst))

    commit = str(universe.get("commit", "")).strip() or "unknown"
    total_rows = universe.get("total_rows", 0)
    unique_count = universe.get("unique_instruments", 0)
    macro_overview = str(payload.get("macro_overview", "")).strip()

    header = (
        f"対象日: {target_date} | 参照コミット: `{commit}` | "
        f"ユニバース: {unique_count} 銘柄 (元データ {total_rows} 行統合)"
    )
    lines: list[str] = [header]
    if macro_overview:
        lines.extend(["", "## 当日の主要マクロ概況", macro_overview])

    if not buys and not sells:
        no_signal_msg = (
            "該当なし (直近24時間以内の新規ファンダメンタル材料で"
            "強い買い・売りシグナルに該当する銘柄は確認されませんでした)。"
        )
        lines.extend(["", "## 強いシグナル抽出結果", no_signal_msg])
        return "\n".join(lines) + "\n"

    lines.extend(["", "## 強い買いシグナル"])
    if buys:
        for normalized, inst in buys:
            lines.extend(_format_signal_item(normalized, inst))
    else:
        lines.append("- 該当なし")

    lines.extend(["", "## 強い売りシグナル"])
    if sells:
        for normalized, inst in sells:
            lines.extend(_format_signal_item(normalized, inst))
    else:
        lines.append("- 該当なし")

    return "\n".join(lines) + "\n"


def _cmd_universe(args: argparse.Namespace) -> int:
    universe = build_universe(Path(args.csv), commit=args.commit)
    output = json.dumps(universe, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_path = Path(args.out)
        # The output path is the invoking user's own command-line argument.
        # bearer:disable python_lang_path_traversal
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # bearer:disable python_lang_path_traversal
        out_path.write_text(output, encoding="utf-8")
        summary = {
            "out": str(out_path),
            "commit": universe["commit"],
            "total_rows": universe["total_rows"],
            "unique_instruments": universe["unique_instruments"],
            "category_counts": universe["category_counts"],
            "query_group_count": len(universe["query_groups"]),
            "query_groups": universe["query_groups"],
        }
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(output)
    return 0


def _cmd_render_report(args: argparse.Namespace) -> int:
    # Input and output paths are the invoking user's own command-line arguments.
    # bearer:disable python_lang_path_traversal
    universe = cast(
        "dict[str, Any]", json.loads(Path(args.universe).read_text(encoding="utf-8"))
    )
    # bearer:disable python_lang_path_traversal
    payload = cast(
        "dict[str, Any]", json.loads(Path(args.signals).read_text(encoding="utf-8"))
    )
    report = render_report(universe, payload, target_date=args.date)
    if args.out:
        out_path = Path(args.out)
        # bearer:disable python_lang_path_traversal
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # bearer:disable python_lang_path_traversal
        out_path.write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic helpers for CFD fundamental screening."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_uni = sub.add_parser("universe", help="Parse and deduplicate CSV universe.")
    p_uni.add_argument("--csv", required=True)
    p_uni.add_argument("--commit", default="")
    p_uni.add_argument("--out", default="")
    p_uni.set_defaults(func=_cmd_universe)

    p_rep = sub.add_parser(
        "render-report",
        help="Validate signal JSON against universe and render Markdown.",
    )
    p_rep.add_argument("--universe", required=True)
    p_rep.add_argument("--signals", required=True)
    p_rep.add_argument("--date", required=True)
    p_rep.add_argument("--out", default="")
    p_rep.set_defaults(func=_cmd_render_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, TypeError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
