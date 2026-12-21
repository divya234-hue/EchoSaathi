"""Native-speaker review of the translation references: who reviewed what, and what it means.

    uv run python -m harness.translation_review check
    uv run python -m harness.translation_review template --reviewer hi-native-01 --pair hi-en --out sheet.jsonl
    uv run python -m harness.translation_review import sheet.jsonl

The review status of the dataset is **computed** from review records, never taken
from a flag. A record only counts if its reviewer is in `reviewers.json`, which only
a maintainer edits, by hand, for a real person who agreed to review (see
`harness/data/translation/REVIEWING.md`). This module never adds a reviewer, and it
refuses names that describe a program ("ai", "gpt", "model", "auto" ...) so that a
machine-made review cannot be passed off as a person's.

Per item, with `required_reviewers_per_item` = N:
    unreviewed  no record
    partial     fewer than N reviewers
    accepted    N or more, all accept the draft reference
    revised     N or more, all revise it to the same text
    rejected    N or more, all reject the item: it is left out of evaluation
    conflict    reviewers disagree: they must settle it and edit their records
The dataset is `reviewed` only when every item is accepted, revised or rejected.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.languages import TRANSLATABLE
from harness import mt_metrics as mt

if TYPE_CHECKING:
    from harness.translation_eval import Item

DECISIONS = ("accept", "revise", "reject")
ISSUES = (
    "meaning",
    "fluency",
    "names",
    "numbers",
    "dates",
    "code_switching",
    "ambiguity",
    "grammar",
    "other",
)
ITEM_STATUSES = ("unreviewed", "partial", "accepted", "revised", "rejected", "conflict")
FINAL = {"accepted", "revised", "rejected"}
REVIEWER_ID = re.compile(r"^[a-z][a-z0-9-]{2,31}$")
# Words that describe a program, not a person. A reviewer id containing one is refused.
NOT_A_PERSON = frozenset(
    {
        "ai", "assistant", "claude", "anthropic", "gpt", "chatgpt", "openai", "gemini", "copilot",
        "llm", "model", "bot", "auto", "automatic", "automated", "machine", "system", "generated",
        "synthetic", "script", "harness",
    }
)  # fmt: skip
RECORD_KEYS = {
    "id", "reviewer", "reviewed_on", "item_sha256", "decision", "reference", "entities",
    "meaning", "fluency", "issues", "comment", "source", "draft_reference",
}  # fmt: skip
MAX_COMMENT = 500


class ReviewError(ValueError):
    """Review records or the reviewer list are not usable. Carries every problem found."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            "; ".join(problems[:20])
            + (f" (+{len(problems) - 20} more)" if len(problems) > 20 else "")
        )
        self.problems = problems


def item_sha256(source: str, reference: str) -> str:
    """Identifies the draft a reviewer saw; a changed draft makes old reviews stale."""
    return hashlib.sha256(f"{source}\n{reference}".encode()).hexdigest()


def _same(a: str, b: str) -> bool:
    fold = lambda s: " ".join(unicodedata.normalize("NFC", s).split())  # noqa: E731
    return fold(a) == fold(b)


def _date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


# --- reviewers ---------------------------------------------------------------------


@dataclass(frozen=True)
class Reviewer:
    id: str
    native: frozenset[str]
    fluent: frozenset[str]
    qualification: str

    def can_review(self, src: str, tgt: str) -> bool:
        """Native in the language written, and native or fluent in the one read."""
        return tgt in self.native and src in (self.native | self.fluent)


def _not_a_person(reviewer_id: str) -> bool:
    return any(part in NOT_A_PERSON for part in re.split(r"[^a-z0-9]+", reviewer_id.lower()))


def load_reviewers(path: Path, today: date | None = None) -> dict[str, Reviewer]:
    if not path.exists():
        return {}
    today = today or date.today()
    data = json.loads(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    reviewers: dict[str, Reviewer] = {}
    for n, row in enumerate(data.get("reviewers", []), 1):
        where = f"{path.name} reviewer {n}"
        rid = row.get("id")
        if not isinstance(rid, str) or not REVIEWER_ID.match(rid):
            problems.append(
                f"{where}: id must be a pseudonym of 3-32 lowercase letters, digits or '-'"
            )
            continue
        if _not_a_person(rid):
            problems.append(f"{where}: {rid!r} names a program, not a person")
        if rid in reviewers:
            problems.append(f"{where}: repeated id {rid}")
        languages = row.get("languages", {})
        native = set(languages.get("native", []))
        fluent = set(languages.get("fluent", []))
        if not native:
            problems.append(f"{where}: at least one native language is needed")
        if not (native | fluent) <= set(TRANSLATABLE):
            problems.append(f"{where}: languages must be among {sorted(TRANSLATABLE)}")
        qualification = row.get("qualification")
        if not isinstance(qualification, str) or not qualification.strip():
            problems.append(f"{where}: qualification is required")
        added = _date(row.get("added_on"))
        if added is None or added > today:
            problems.append(f"{where}: added_on must be a past or present date (YYYY-MM-DD)")
        if row.get("attested") is not True:
            problems.append(
                f"{where}: attested must be true (the person agreed to review, in their own words)"
            )
        reviewers[rid] = Reviewer(
            rid, frozenset(native), frozenset(fluent), str(qualification or "")
        )
    if problems:
        raise ReviewError(problems)
    return reviewers


# --- review records ----------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    id: str
    reviewer: str
    decision: str
    reference: str | None
    entities: tuple[tuple[str, ...], ...] | None
    meaning: int | None
    fluency: int | None
    where: str


def _check_record(
    row: Any, where: str, items: dict[str, Item], reviewers: dict[str, Reviewer], today: date
) -> tuple[Record | None, list[str]]:
    if not isinstance(row, dict):
        return None, [f"{where}: not a JSON object"]
    problems = [f"{where}: unknown field {key!r}" for key in sorted(set(row) - RECORD_KEYS)]
    item = items.get(row.get("id"))  # type: ignore[arg-type]
    if item is None:
        return None, [*problems, f"{where}: no dataset item {row.get('id')!r}"]
    reviewer = reviewers.get(row.get("reviewer"))  # type: ignore[arg-type]
    if reviewer is None:
        problems.append(f"{where}: reviewer {row.get('reviewer')!r} is not in reviewers.json")
    elif not reviewer.can_review(item.src_lang, item.tgt_lang):
        problems.append(
            f"{where}: {reviewer.id} is not native in {item.tgt_lang} and native or fluent in {item.src_lang}"
        )
    reviewed_on = _date(row.get("reviewed_on"))
    if reviewed_on is None or reviewed_on > today:
        problems.append(f"{where}: reviewed_on must be a past or present date (YYYY-MM-DD)")
    if row.get("item_sha256") != item_sha256(item.source, item.reference):
        problems.append(
            f"{where}: the item changed since this review (item_sha256 does not match); review it again"
        )
    for key, current in (("source", item.source), ("draft_reference", item.reference)):
        if key in row and not (isinstance(row[key], str) and _same(row[key], current)):
            problems.append(f"{where}: {key} does not match the dataset")
    decision = row.get("decision")
    if decision not in DECISIONS:
        problems.append(f"{where}: decision must be one of {', '.join(DECISIONS)}")
    reference = row.get("reference")
    entities = row.get("entities")
    if decision == "revise":
        if not isinstance(reference, str) or not reference.strip():
            problems.append(f"{where}: a revision needs the new reference")
        elif _same(reference, item.reference):
            problems.append(f"{where}: the revision is the same as the draft; use accept")
    elif reference is not None or entities is not None:
        problems.append(f"{where}: reference and entities are only given with decision revise")
    if entities is not None and not (
        isinstance(entities, list)
        and all(
            isinstance(g, list) and g and all(isinstance(e, str) and e for e in g) for g in entities
        )
    ):
        problems.append(f"{where}: entities must be non-empty lists of strings")
        entities = None
    ratings: dict[str, int | None] = {}
    for name in ("meaning", "fluency"):
        value = row.get(name)
        if value is None:
            if decision in ("accept", "revise"):
                problems.append(f"{where}: {name} (1-5) is required to accept or revise")
            ratings[name] = None
        elif isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
            problems.append(f"{where}: {name} must be a whole number from 1 to 5")
            ratings[name] = None
        else:
            ratings[name] = value
    issues = row.get("issues", [])
    if not isinstance(issues, list) or not set(issues) <= set(ISSUES):
        problems.append(f"{where}: issues must be a list drawn from {', '.join(ISSUES)}")
    comment = row.get("comment")
    if comment is not None and (not isinstance(comment, str) or len(comment) > MAX_COMMENT):
        problems.append(f"{where}: comment must be text of at most {MAX_COMMENT} characters")
    if decision == "reject" and not (isinstance(comment, str) and comment.strip()):
        problems.append(f"{where}: a rejection needs a comment saying why")
    if decision == "revise" and isinstance(reference, str) and reference.strip():
        groups = tuple(tuple(g) for g in entities) if entities is not None else item.entities
        found = mt.check(item.source, reference, reference, item.tgt_lang, groups)
        if found:
            problems.append(
                f"{where}: the revised reference fails the automatic checks ({', '.join(found)}); fix it or the entities"
            )
    record = Record(
        item.id,
        str(row.get("reviewer")),
        str(decision),
        reference if decision == "revise" else None,
        tuple(tuple(g) for g in entities)
        if decision == "revise" and entities is not None
        else None,
        ratings["meaning"],
        ratings["fluency"],
        where,
    )
    return record, problems


@dataclass
class ReviewState:
    required: int
    reviewers: dict[str, Reviewer]
    records: dict[str, list[Record]] = field(default_factory=dict)
    raw: list[bytes] = field(default_factory=list)

    def item_status(self, item_id: str) -> str:
        records = self.records.get(item_id, [])
        if not records:
            return "unreviewed"
        if len(records) < self.required:
            return "partial"
        decisions = {r.decision for r in records}
        if len(decisions) > 1:
            return "conflict"
        decision = decisions.pop()
        if decision == "accept":
            return "accepted"
        if decision == "reject":
            return "rejected"
        texts = {" ".join(unicodedata.normalize("NFC", r.reference or "").split()) for r in records}
        entity_sets = {r.entities for r in records}
        return "revised" if len(texts) == 1 and len(entity_sets) == 1 else "conflict"

    def status(self, items: list[Item]) -> str:
        if not any(self.records.get(i.id) for i in items):
            return "unreviewed"
        statuses = [self.item_status(i.id) for i in items]
        if all(s in FINAL for s in statuses) and any(s != "rejected" for s in statuses):
            return "reviewed"
        return "partial"

    def counts(self, items: list[Item]) -> dict[str, int]:
        counter = Counter(self.item_status(i.id) for i in items)
        return {s: counter.get(s, 0) for s in ITEM_STATUSES}

    def reviewers_of(self, items: list[Item]) -> tuple[str, ...]:
        return tuple(sorted({r.reviewer for i in items for r in self.records.get(i.id, [])}))

    def apply(self, items: list[Item]) -> list[Item]:
        """Agreed revisions replace drafts; rejected items are left out. Others unchanged."""
        out = []
        for i in items:
            status = self.item_status(i.id)
            if status == "rejected":
                continue
            if status == "revised":
                first = self.records[i.id][0]
                i = replace(
                    i,
                    reference=first.reference or i.reference,
                    entities=first.entities or i.entities,
                )
            out.append(i)
        return out

    def summary(self, items: list[Item]) -> dict[str, Any]:
        return {
            "status": self.status(items),
            "required_reviewers_per_item": self.required,
            "reviewers": len(self.reviewers_of(items)),
            "items": self.counts(items),
        }


def load_review(
    directory: Path, policy: dict[str, Any], items: list[Item], today: date | None = None
) -> ReviewState:
    """Read the reviewer list and every review file the manifest names. Raises with all problems."""
    today = today or date.today()
    problems: list[str] = []
    required = policy.get("required_reviewers_per_item", 2)
    if isinstance(required, bool) or not isinstance(required, int) or required < 1:
        raise ReviewError(
            ["review.required_reviewers_per_item must be a whole number of at least 1"]
        )
    if policy.get("reviewers"):
        problems.append(
            "review.reviewers in the manifest is not read; reviewers belong in the reviewers file"
        )
    reviewers_path = directory / policy.get("reviewers_file", "reviewers.json")
    try:
        reviewers = load_reviewers(reviewers_path, today)
    except ReviewError as exc:
        reviewers = {}
        problems.extend(exc.problems)
    state = ReviewState(required, reviewers)
    if reviewers_path.exists():
        state.raw.append(reviewers_path.read_bytes())
    by_id = {i.id: i for i in items}
    seen: dict[tuple[str, str], str] = {}
    for name in policy.get("files", []):
        path = directory / name
        if not path.exists():
            problems.append(f"{name}: listed in the manifest but missing")
            continue
        body = path.read_bytes()
        state.raw.append(body)
        for number, line in enumerate(body.decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            where = f"{name}:{number}"
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                problems.append(f"{where}: not valid JSON")
                continue
            record, found = _check_record(row, where, by_id, reviewers, today)
            problems.extend(found)
            if record is None:
                continue
            key = (record.id, record.reviewer)
            if key in seen:
                problems.append(
                    f"{where}: {record.reviewer} already reviewed {record.id} at {seen[key]}"
                )
                continue
            seen[key] = where
            if not found:
                state.records.setdefault(record.id, []).append(record)
    if problems:
        raise ReviewError(problems)
    return state


# --- command line ------------------------------------------------------------------


def _manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _all_items(manifest_path: Path) -> list[Item]:
    from harness.translation_eval import read_items

    return read_items(manifest_path)


def template(manifest_path: Path, reviewer: str, pair: str, out: Path) -> int:
    reviewers = load_reviewers(
        manifest_path.parent
        / _manifest(manifest_path)["review"].get("reviewers_file", "reviewers.json")
    )
    if reviewer not in reviewers:
        raise SystemExit(
            f"{reviewer!r} is not in reviewers.json; a maintainer adds reviewers by hand first"
        )
    items = [i for i in _all_items(manifest_path) if i.pair == pair]
    if not items:
        raise SystemExit(f"no items for {pair!r}")
    if not reviewers[reviewer].can_review(items[0].src_lang, items[0].tgt_lang):
        raise SystemExit(
            f"{reviewer} is not native in {items[0].tgt_lang} and native or fluent in {items[0].src_lang}"
        )
    with out.open("w", encoding="utf-8") as handle:
        for i in items:
            row: dict[str, Any] = {
                "id": i.id,
                "reviewer": reviewer,
                "reviewed_on": "",
                "item_sha256": item_sha256(i.source, i.reference),
                "source": i.source,
                "draft_reference": i.reference,
                "decision": "",
                "meaning": None,
                "fluency": None,
                "issues": [],
                "comment": "",
            }
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"wrote {len(items)} rows to {out}; see REVIEWING.md. Blank rows are refused on import.")
    return 0


def check(manifest_path: Path, extra: Path | None = None) -> tuple[ReviewState | None, list[str]]:
    manifest = _manifest(manifest_path)
    policy = dict(manifest.get("review", {}))
    directory = manifest_path.parent
    if extra is not None:
        policy["files"] = [*policy.get("files", []), str(extra.resolve())]
    items = _all_items(manifest_path)
    try:
        state = load_review(directory, policy, items)
    except ReviewError as exc:
        return None, exc.problems
    return state, []


def import_file(manifest_path: Path, path: Path) -> int:
    """Copy a review file into reviews/ and list it, only if everything still checks."""
    state, problems = check(manifest_path, path)
    if problems:
        print(f"refused: {len(problems)} problem(s)", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    assert state is not None
    manifest = _manifest(manifest_path)
    target_dir = manifest_path.parent / "reviews"
    target_dir.mkdir(exist_ok=True)
    target = target_dir / path.name
    relative = f"reviews/{path.name}"
    if relative in manifest["review"].get("files", []) or target.exists():
        print(f"refused: {relative} already exists; give the file a new name", file=sys.stderr)
        return 1
    shutil.copyfile(path, target)
    manifest["review"]["files"] = [*manifest["review"].get("files", []), relative]
    items = _all_items(manifest_path)
    manifest["review"]["status"] = state.status(items)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(state.summary(items), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    from harness.translation_eval import DATA

    parser = argparse.ArgumentParser(description="Native-speaker review of translation references.")
    parser.add_argument("--manifest", type=Path, default=DATA / "manifest.json")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    t = sub.add_parser("template")
    t.add_argument("--reviewer", required=True)
    t.add_argument("--pair", required=True, choices=["hi-en", "en-hi"])
    t.add_argument("--out", type=Path, required=True)
    i = sub.add_parser("import")
    i.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if args.command == "template":
        return template(args.manifest, args.reviewer, args.pair, args.out)
    if args.command == "import":
        return import_file(args.manifest, args.file)
    state, problems = check(args.manifest)
    if problems:
        print(f"{len(problems)} problem(s):")
        for p in problems:
            print(f"  {p}")
        return 1
    assert state is not None
    items = _all_items(args.manifest)
    claimed = _manifest(args.manifest)["review"].get("status")
    print(json.dumps({"manifest_says": claimed, **state.summary(items)}, indent=2))
    for pair in sorted({i.pair for i in items}):
        print(pair, json.dumps(state.counts([i for i in items if i.pair == pair])))
    return 0 if claimed == state.status(items) else 1


if __name__ == "__main__":
    raise SystemExit(main())
