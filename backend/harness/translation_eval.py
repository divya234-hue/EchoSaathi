"""Offline translation evaluation: a dataset, a system, a report.

    uv run python -m harness.translation_eval --system references   # sanity: 100
    uv run python -m harness.translation_eval --system echo         # negative control
    uv run python -m harness.translation_eval --system file:outputs.jsonl
    uv run python -m harness.translation_eval --system provider --allow-live --limit 10

`references` and `echo` are controls: they show the scoring and the checks work,
and say nothing about any translator. `file:` scores outputs produced elsewhere
(one JSON object per line: {"id": ..., "output": ...}). `provider` asks the
configured chat model, through the same prompt, parser and output checks the
server uses, and **spends API credits**: it refuses to run without
`--allow-live`, and is never run by the tests.

Reports (JSON and CSV) go to `harness/reports/` unless `--out` says otherwise.
They hold the dataset's own sentences and the outputs, never user data. With
unreviewed references, the quality gates are reported as not applicable.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from app.core.config import LLMConfig
from app.core.languages import TRANSLATABLE
from app.core.resilience import CircuitBreaker
from app.integrations.chat import ChatClient, ChatProvider, OpenAICompatible
from app.integrations.translation import acceptable, parse, prompt

from . import mt_metrics as mt

HERE = Path(__file__).resolve().parent
DATA = HERE / "data" / "translation"
DEFAULT_CONFIG = DATA / "eval_config.json"
DEFAULT_OUT = HERE / "reports"
REPORT_VERSION = 1
PROVIDER_TIMEOUT_S = 10.0


class DatasetError(ValueError):
    """The dataset or configuration is not usable as it stands."""


# --- dataset -------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: str
    src_lang: str
    tgt_lang: str
    category: str
    source: str
    reference: str
    entities: tuple[tuple[str, ...], ...] = ()
    note: str | None = None

    @property
    def pair(self) -> str:
        return f"{self.src_lang}-{self.tgt_lang}"


@dataclass(frozen=True)
class Dataset:
    name: str
    version: str
    review_status: str
    reviewers: tuple[str, ...]
    items: tuple[Item, ...]
    sha256: str
    review: dict[str, Any] = field(default_factory=dict)
    review_state: Any = None

    @property
    def reviewed(self) -> bool:
        return self.review_status == "reviewed" and bool(self.reviewers)


def _sha256(*parts: bytes) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.hexdigest()


def read_items(manifest_path: Path) -> list[Item]:
    """Every item of every pair the manifest lists, checked. Refuses anything doubtful."""
    return _read(manifest_path)[0]


def _read(manifest_path: Path) -> tuple[list[Item], list[bytes]]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    categories = set(manifest.get("categories", []))
    raw = [manifest_path.read_bytes()]
    items: list[Item] = []
    seen: set[str] = set()
    for pair, name in sorted(manifest["files"].items()):
        src, _, tgt = pair.partition("-")
        if src not in TRANSLATABLE or tgt not in TRANSLATABLE or src == tgt:
            raise DatasetError(f"unsupported pair {pair!r}: only en and hi, between each other")
        body = (manifest_path.parent / name).read_bytes()
        raw.append(body)
        for number, line in enumerate(body.decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            where = f"{name}:{number}"
            for key in ("id", "src_lang", "tgt_lang", "category", "source", "reference"):
                if not isinstance(row.get(key), str) or not row[key].strip():
                    raise DatasetError(f"{where}: missing {key}")
            if (row["src_lang"], row["tgt_lang"]) != (src, tgt):
                raise DatasetError(f"{where}: languages do not match {pair}")
            if row["id"] in seen:
                raise DatasetError(f"{where}: repeated id {row['id']}")
            if categories and row["category"] not in categories:
                raise DatasetError(f"{where}: unknown category {row['category']}")
            entities = row.get("entities", [])
            if not all(
                isinstance(group, list) and group and all(isinstance(e, str) and e for e in group)
                for group in entities
            ):
                raise DatasetError(f"{where}: entities must be non-empty lists of strings")
            seen.add(row["id"])
            items.append(
                Item(
                    row["id"],
                    src,
                    tgt,
                    row["category"],
                    row["source"],
                    row["reference"],
                    tuple(tuple(group) for group in entities),
                    row.get("note"),
                )
            )
    return items, raw


def load_dataset(manifest_path: Path, pairs: Sequence[str] | None = None) -> Dataset:
    """Items with their review applied. The review status is computed, never trusted.

    A manifest whose `review.status` differs from what the review records support is
    refused, so a hand-edited "reviewed" cannot slip through.
    """
    from harness import translation_review as tr

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items, raw = _read(manifest_path)
    policy = manifest.get("review", {})
    try:
        review = tr.load_review(manifest_path.parent, policy, items)
    except tr.ReviewError as exc:
        raise DatasetError(f"review records refused: {exc}") from exc
    claimed = policy.get("status", "unreviewed")
    actual = review.status(items)
    if claimed != actual:
        raise DatasetError(f"the manifest says review status {claimed!r}; the review records give {actual!r}")
    chosen = [i for i in items if not pairs or i.pair in pairs]
    if not chosen:
        raise DatasetError("no items for the pairs asked for")
    return Dataset(
        manifest["name"],
        manifest["version"],
        review.status(chosen),
        review.reviewers_of(chosen),
        tuple(review.apply(chosen)),
        _sha256(*raw, *review.raw),
        review.summary(chosen),
        review,
    )


# --- systems -------------------------------------------------------------------


@dataclass(frozen=True)
class Output:
    text: str | None
    # "ok", or why there is no text: "failed", "timeout", "breaker_open", "missing".
    status: str = "ok"
    latency_ms: float | None = None
    # Whether the server would show it (its own output checks); None if not applicable.
    shown: bool | None = None


class System(Protocol):
    name: str
    kind: str  # "control", "file" or "provider"
    live: bool

    def translate(self, item: Item) -> Output: ...


class ReferenceSystem:
    """Returns the reference: every score is perfect. Proves the scoring, nothing else."""

    name, kind, live = "references", "control", False

    def translate(self, item: Item) -> Output:
        return Output(item.reference)


class EchoSystem:
    """Returns the source untranslated: the checks must catch every line."""

    name, kind, live = "echo", "control", False

    def translate(self, item: Item) -> Output:
        return Output(item.source)


class FileSystem:
    """Outputs made elsewhere, one {"id": ..., "output": ...} per line."""

    kind, live = "file", False

    def __init__(self, path: Path) -> None:
        self.name = f"file:{path.name}"
        self.outputs: dict[str, str | None] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                self.outputs[str(row["id"])] = row.get("output")

    def translate(self, item: Item) -> Output:
        if item.id not in self.outputs:
            return Output(None, "missing")
        return Output(self.outputs[item.id])


class ModelSystem:
    """The server's translator, step by step, keeping the raw output for scoring.

    Same prompt, parser and output checks as `ModelTranslator`; the difference is
    that a translation the server would hide is still scored, with `shown=False`.
    Its circuit breaker is its own, as in the server.
    """

    kind = "provider"

    def __init__(
        self,
        provider: Callable[[], ChatProvider | None],
        live: bool,
        timeout_s: float = PROVIDER_TIMEOUT_S,
        name: str = "provider",
    ) -> None:
        self.name = name
        self.live = live
        self._provider = provider
        self._timeout_s = timeout_s
        self.breaker = CircuitBreaker("translate-eval")
        self._client = ChatClient(self.breaker)

    def translate(self, item: Item) -> Output:
        provider = self._provider()
        if provider is None:
            return Output(None, "failed")
        src, dst = TRANSLATABLE[item.src_lang], TRANSLATABLE[item.tgt_lang]
        started = time.monotonic()
        answer, outcome = self._client.ask_outcome(
            provider,
            prompt(item.source, src, dst),
            max_tokens=min(800, 64 + 4 * len(item.source)),
            timeout_s=self._timeout_s,
            purpose="translate",
        )
        latency = (time.monotonic() - started) * 1000
        if outcome != "ok":
            return Output(None, outcome, latency)
        text = parse(answer or "")
        if text is None:
            return Output(None, "invalid", latency, shown=False)
        return Output(text, "ok", latency, shown=acceptable(item.source, text, dst))


def live_provider() -> ChatProvider | None:
    config = LLMConfig.from_env()
    return OpenAICompatible(config) if config.api_key else None


# --- evaluation ----------------------------------------------------------------


@dataclass
class Ratings:
    """Human ratings of one system's outputs, 1-5, by example id.

    Only loaded from a CSV that reviewers wrote: id, reviewer, adequacy, fluency, and
    optionally system and output_sha256 (the hash of the output they rated, from the
    report's CSV). Every reviewer must be in reviewers.json and qualified for the pair.
    """

    adequacy: dict[str, list[int]] = field(default_factory=dict)
    fluency: dict[str, list[int]] = field(default_factory=dict)
    reviewers: set[str] = field(default_factory=set)
    output_sha256: dict[tuple[str, str], str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, dataset: Dataset, system: str | None = None) -> Ratings:
        registry = dataset.review_state.reviewers if dataset.review_state is not None else {}
        items = {i.id: i for i in dataset.items}
        ratings = cls()
        problems: list[str] = []
        seen: set[tuple[str, str]] = set()
        with path.open(encoding="utf-8", newline="") as handle:
            for n, row in enumerate(csv.DictReader(handle), 2):
                where = f"{path.name}:{n}"
                item_id = (row.get("id") or "").strip()
                reviewer = (row.get("reviewer") or "").strip()
                if not reviewer:
                    problems.append(f"{where}: every rating needs a reviewer")
                    continue
                item = items.get(item_id)
                if item is None:
                    problems.append(f"{where}: no dataset item {item_id!r}")
                    continue
                person = registry.get(reviewer)
                if person is None:
                    problems.append(f"{where}: reviewer {reviewer!r} is not in reviewers.json")
                elif not person.can_review(item.src_lang, item.tgt_lang):
                    problems.append(f"{where}: {reviewer} is not qualified for {item.pair}")
                if (item_id, reviewer) in seen:
                    problems.append(f"{where}: {reviewer} rated {item_id} twice")
                seen.add((item_id, reviewer))
                rated = (row.get("system") or "").strip()
                if rated and system is not None and rated != system:
                    problems.append(f"{where}: rates system {rated!r}, not {system!r}")
                sha = (row.get("output_sha256") or "").strip()
                if sha:
                    ratings.output_sha256[(item_id, reviewer)] = sha
                for name in ("adequacy", "fluency"):
                    value = (row.get(name) or "").strip()
                    if not value:
                        continue
                    if not value.isdigit() or not 1 <= int(value) <= 5:
                        problems.append(f"{where}: {name} must be 1 to 5")
                        continue
                    getattr(ratings, name).setdefault(item_id, []).append(int(value))
                ratings.reviewers.add(reviewer)
        if problems:
            raise DatasetError("ratings refused: " + "; ".join(problems))
        return ratings


def output_sha256(text: str | None) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest() if text else None


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[index], 1)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _settings(config: dict[str, Any]) -> mt.CheckSettings:
    checks = config.get("checks", {})
    return mt.CheckSettings(
        checks.get("min_script_share", 0.6),
        checks.get("omission_ratio", 0.5),
        checks.get("addition_ratio", 2.0),
    )


def evaluate(
    dataset: Dataset,
    config: dict[str, Any],
    system: System,
    ratings: Ratings | None = None,
    limit: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    settings = _settings(config)
    examples: list[dict[str, Any]] = []
    by_pair: dict[str, list[int]] = {}
    for item in dataset.items:
        if limit is not None and len(by_pair.get(item.pair, [])) >= limit:
            continue
        out = system.translate(item)
        text = out.text if out.status == "ok" else None
        errors = mt.check(item.source, text, item.reference, item.tgt_lang, item.entities, settings)
        example = {
            "id": item.id,
            "pair": item.pair,
            "category": item.category,
            "source": item.source,
            "reference": item.reference,
            "output": text,
            "status": out.status,
            "shown": out.shown,
            "chrf": _round(mt.chrf(text, item.reference)) if text else 0.0,
            "bleu": _round(mt.sentence_bleu(text, item.reference)) if text else 0.0,
            "errors": errors,
            "latency_ms": _round(out.latency_ms),
        }
        example["output_sha256"] = output_sha256(text)
        if ratings:
            for (rated_id, reviewer), sha in ratings.output_sha256.items():
                if rated_id == item.id and sha != example["output_sha256"]:
                    raise DatasetError(f"{reviewer} rated a different output for {item.id} than this run produced")
            for name in ("adequacy", "fluency"):
                scores = getattr(ratings, name).get(item.id)
                example[name] = round(sum(scores) / len(scores), 2) if scores else None
        by_pair.setdefault(item.pair, []).append(len(examples))
        examples.append(example)

    aggregate = {pair: _aggregate(dataset, examples, indices, ratings) for pair, indices in sorted(by_pair.items())}
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "generated_at": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "sha256": dataset.sha256,
            "review_status": dataset.review_status,
            "reviewers": len(dataset.reviewers),
            "review": dataset.review,
            "size": {pair: len(indices) for pair, indices in sorted(by_pair.items())},
        },
        "config": {
            "version": config.get("version"),
            "sha256": _sha256(json.dumps(config, sort_keys=True).encode()),
        },
        "system": {"name": system.name, "kind": system.kind, "live": system.live},
        "kind_of_result": _kind_of_result(dataset, system),
        "metrics": {
            "available": ["chrf", "bleu", "checks"],
            "unavailable": _unavailable(config, ratings),
        },
        "aggregate": aggregate,
        "gates": _gates(dataset, config, system, aggregate),
        "examples": examples,
    }
    stable = {k: v for k, v in report.items() if k != "generated_at"}
    report["results_sha256"] = _sha256(json.dumps(stable, sort_keys=True, ensure_ascii=False).encode())
    return report


def _kind_of_result(dataset: Dataset, system: System) -> str:
    if system.kind == "control":
        return "control: shows the harness works; says nothing about any translator"
    review = "human-reviewed references" if dataset.reviewed else "UNREVIEWED references"
    source = "live provider" if system.live else "offline outputs"
    return f"automated scores of {source} against {review}"


def _unavailable(config: dict[str, Any], ratings: Ratings | None) -> dict[str, str]:
    metrics = config.get("metrics", {})
    missing = {}
    comet = metrics.get("comet", {})
    if not comet.get("enabled"):
        missing["comet"] = comet.get("reason", "not configured")
    if ratings is None or not (ratings.adequacy or ratings.fluency):
        missing["adequacy"] = missing["fluency"] = metrics.get("human", {}).get(
            "reason", "no human ratings"
        )
    return missing


def _aggregate(
    dataset: Dataset, examples: list[dict[str, Any]], indices: list[int], ratings: Ratings | None
) -> dict[str, Any]:
    rows = [examples[i] for i in indices]
    items = {item.id: item for item in dataset.items}
    produced = [r for r in rows if r["output"]]
    pairs = [(r["output"], r["reference"]) for r in produced]
    n = len(rows)
    counts = {category: 0 for category in mt.ERROR_CATEGORIES}
    for r in rows:
        for error in r["errors"]:
            counts[error] += 1
    statuses: dict[str, int] = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    with_numbers = [r for r in rows if mt.numbers(items[r["id"]].source)]
    with_entities = [r for r in rows if items[r["id"]].entities]
    categories: dict[str, Any] = {}
    for r in rows:
        categories.setdefault(r["category"], []).append(r)
    latencies = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
    summary: dict[str, Any] = {
        "examples": n,
        "outputs": len(produced),
        "statuses": dict(sorted(statuses.items())),
        # Only produced outputs can be scored; failures count as 0 in the sentence mean.
        "corpus_chrf": _round(mt.corpus_chrf(pairs)) if pairs else None,
        "corpus_bleu": _round(mt.corpus_bleu(pairs)) if pairs else None,
        "mean_sentence_chrf": _round(sum(r["chrf"] for r in rows) / n) if n else None,
        "error_counts": counts,
        "rates": {
            "failure": _round(sum(1 for r in rows if r["status"] != "ok") / n) if n else None,
            "number_error": _round(
                sum(1 for r in with_numbers if {"number_missing", "number_invented"} & set(r["errors"]))
                / len(with_numbers)
            )
            if with_numbers
            else None,
            "entity_error": _round(
                sum(1 for r in with_entities if "entity_missing" in r["errors"]) / len(with_entities)
            )
            if with_entities
            else None,
            "empty_or_same": _round(
                sum(1 for r in rows if {"empty", "same_as_source"} & set(r["errors"])) / n
            )
            if n
            else None,
            "hidden_by_server_checks": _round(
                sum(1 for r in rows if r["shown"] is False) / n
            )
            if any(r["shown"] is not None for r in rows)
            else None,
        },
        "by_category": {
            category: {
                "examples": len(group),
                "corpus_chrf": _round(
                    mt.corpus_chrf([(r["output"], r["reference"]) for r in group if r["output"]])
                )
                if any(r["output"] for r in group)
                else None,
                "with_errors": sum(1 for r in group if r["errors"]),
            }
            for category, group in sorted(categories.items())
        },
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95)}
        if latencies
        else None,
    }
    if ratings:
        for name in ("adequacy", "fluency"):
            values = [r[name] for r in rows if r.get(name) is not None]
            summary[f"mean_{name}"] = _round(sum(values) / len(values)) if values else None
    return summary


def _gates(
    dataset: Dataset, config: dict[str, Any], system: System, aggregate: dict[str, Any]
) -> dict[str, Any]:
    gates = config.get("gates", {})
    checks = []
    limits = (
        ("number_error", "max_number_error_rate", "max"),
        ("entity_error", "max_entity_error_rate", "max"),
        ("empty_or_same", "max_empty_or_same_rate", "max"),
        ("failure", "max_failure_rate", "max"),
    )
    for pair, summary in aggregate.items():
        for rate, key, _ in limits:
            limit = gates.get(key)
            value = summary["rates"].get(rate)
            if limit is None or value is None:
                continue
            checks.append({"pair": pair, "gate": key, "value": value, "limit": limit, "met": value <= limit})
        chrf_limit = gates.get("min_corpus_chrf")
        if chrf_limit is not None and summary["corpus_chrf"] is not None:
            met = summary["corpus_chrf"] >= chrf_limit
            checks.append({"pair": pair, "gate": "min_corpus_chrf", "value": summary["corpus_chrf"], "limit": chrf_limit, "met": met})
    if system.kind == "control":
        return {"status": "not_applicable", "reason": "a control system is not a translator", "checks": checks}
    if gates.get("require_reviewed_references", True) and not dataset.reviewed:
        return {
            "status": "not_applicable",
            "reason": f"the references have not been reviewed by native speakers (status: {dataset.review_status}); no quality claim can be made",
            "checks": checks,
        }
    return {"status": "pass" if all(c["met"] for c in checks) else "fail", "reason": None, "checks": checks}


# --- output --------------------------------------------------------------------

CSV_FIELDS = ("id", "pair", "category", "status", "shown", "chrf", "bleu", "errors", "latency_ms", "source", "reference", "output", "output_sha256")


def write_reports(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"translation-{report['system']['name'].replace(':', '-').replace('/', '-')}-{report['dataset']['version']}"
    json_path, csv_path = out_dir / f"{stem}.json", out_dir / f"{stem}.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for example in report["examples"]:
            writer.writerow({**example, "errors": ";".join(example["errors"])})
    return json_path, csv_path


def build_system(spec: str, allow_live: bool, timeout_s: float) -> System:
    if spec == "references":
        return ReferenceSystem()
    if spec == "echo":
        return EchoSystem()
    if spec.startswith("file:"):
        return FileSystem(Path(spec.removeprefix("file:")))
    if spec == "provider":
        if not allow_live:
            raise SystemExit(
                "--system provider sends every sentence to the model provider and spends "
                "credits. Run it only with the owner's approval, adding --allow-live."
            )
        from app.core.env import load_env  # reads backend/.env, as the server does; never printed

        load_env()
        if live_provider() is None:
            raise SystemExit("LLM_API_KEY is not set: there is no provider to evaluate.")
        return ModelSystem(live_provider, live=True, timeout_s=timeout_s)
    raise SystemExit(f"unknown system {spec!r}: references, echo, file:<path> or provider")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--system", required=True)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--pairs", nargs="*", default=None)
    parser.add_argument("--limit", type=int, default=None, help="at most this many per pair")
    parser.add_argument("--ratings", type=Path, default=None, help="CSV: id, reviewer, adequacy, fluency")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--timeout", type=float, default=PROVIDER_TIMEOUT_S)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    config = json.loads(args.config.read_text(encoding="utf-8"))
    dataset = load_dataset(args.config.parent / config["dataset"], args.pairs or config.get("pairs"))
    system = build_system(args.system, args.allow_live, args.timeout)
    if system.live:
        count = len(dataset.items) if args.limit is None else args.limit * len({i.pair for i in dataset.items})
        print(f"Sending up to {count} sentences to the model provider.", file=sys.stderr)
    ratings = Ratings.load(args.ratings, dataset, system.name) if args.ratings else None
    report = evaluate(dataset, config, system, ratings, args.limit)
    json_path, csv_path = write_reports(report, args.out)
    print(json.dumps({pair: {k: s[k] for k in ("examples", "corpus_chrf", "corpus_bleu", "rates")} for pair, s in report["aggregate"].items()}, ensure_ascii=False, indent=2))
    print(f"gates: {report['gates']['status']} ({report['gates']['reason'] or 'all checks evaluated'})")
    print(f"wrote {json_path} and {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
