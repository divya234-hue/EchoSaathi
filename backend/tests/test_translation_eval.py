"""The translation evaluation harness: metrics, checks, dataset, runner, gates, benchmark.

No request leaves the machine. The provider path is driven with fakes, and the
command line refuses it without `--allow-live`.
"""

import asyncio
import csv
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from app.core.errors import ProviderError
from app.integrations.chat import Completion
from app.integrations.translation import ModelTranslator
from harness import mt_metrics as mt
from harness import translation_bench as bench
from harness import translation_eval as ev
from harness import translation_review as tr

DATA = ev.DATA
CONFIG = json.loads(ev.DEFAULT_CONFIG.read_text(encoding="utf-8"))


class FakeProvider:
    """Answers from a list, then fails. Counts calls; never touches the network."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.calls = 0

    def complete(self, messages, max_tokens, timeout_s):
        self.calls += 1
        item = (
            self.answers.pop(0)
            if self.answers
            else ProviderError("llm", "HTTP 500", retryable=False)
        )
        if isinstance(item, Exception):
            raise item
        return Completion(str(item))


def answer(text: str) -> str:
    return json.dumps({"translation": text}, ensure_ascii=False)


def item(**overrides: object) -> ev.Item:
    values: dict[str, object] = {
        "id": "hi-en-numbers_dates_times-01",
        "src_lang": "hi",
        "tgt_lang": "en",
        "category": "numbers_dates_times",
        "source": "कल 10 बजे आइए",
        "reference": "Come tomorrow at 10",
    }
    values.update(overrides)
    return ev.Item(**values)  # type: ignore[arg-type]


class TempDataset:
    """A small dataset in a temporary folder, for runner and gate tests."""

    ROWS = [
        {
            "id": "hi-en-everyday-01",
            "src_lang": "hi",
            "tgt_lang": "en",
            "category": "everyday",
            "source": "कल 10 बजे क्लिनिक आइए",
            "reference": "Come to the clinic tomorrow at 10",
        },
        {
            "id": "hi-en-names-01",
            "src_lang": "hi",
            "tgt_lang": "en",
            "category": "names",
            "source": "प्रिया जयपुर में रहती है",
            "reference": "Priya lives in Jaipur",
            "entities": [["Priya"], ["Jaipur"]],
        },
    ]

    def __init__(
        self,
        review: dict | None = None,
        rows: list[dict] | None = None,
        files: dict | None = None,
        reviewers: list[dict] | None = None,
        reviews: list[dict] | None = None,
        status: str = "unreviewed",
        required: int = 2,
    ):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name)
        self.rows = rows or self.ROWS
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in self.rows) + "\n"
        (self.path / "hi-en.jsonl").write_text(body, encoding="utf-8")
        (self.path / "reviewers.json").write_text(
            json.dumps({"reviewers": reviewers or []}), encoding="utf-8"
        )
        listed = []
        if reviews is not None:
            (self.path / "reviews").mkdir()
            (self.path / "reviews" / "a.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in reviews) + "\n",
                encoding="utf-8",
            )
            listed = ["reviews/a.jsonl"]
        self.manifest = self.path / "manifest.json"
        self.write_manifest(
            review
            or {
                "status": status,
                "required_reviewers_per_item": required,
                "reviewers_file": "reviewers.json",
                "files": listed,
            },
            files,
        )

    def write_manifest(self, review: dict, files: dict | None = None) -> None:
        manifest = {
            "name": "test",
            "version": "0.0.1",
            "categories": ["everyday", "names"],
            "review": review,
            "files": files or {"hi-en": "hi-en.jsonl"},
        }
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    def outputs(self, mapping: dict[str, str | None]) -> Path:
        path = self.path / "outputs.jsonl"
        path.write_text(
            "\n".join(
                json.dumps({"id": k, "output": v}, ensure_ascii=False) for k, v in mapping.items()
            ),
            encoding="utf-8",
        )
        return path

    def close(self) -> None:
        self._dir.cleanup()


GOOD = {
    "hi-en-everyday-01": "Come to the clinic tomorrow at 10",
    "hi-en-names-01": "Priya lives in Jaipur",
}


def person(rid: str, native: tuple = ("en",), fluent: tuple = ("hi",), **overrides) -> dict:
    """A reviewer entry as a maintainer would write it. Test pseudonyms only."""
    entry = {
        "id": rid,
        "languages": {"native": list(native), "fluent": list(fluent)},
        "qualification": "test fixture",
        "added_on": "2026-01-01",
        "attested": True,
    }
    entry.update(overrides)
    return entry


ROW = {r["id"]: r for r in TempDataset.ROWS}


def record(item_id: str, reviewer: str, decision: str = "accept", **overrides) -> dict:
    row = ROW[item_id]
    entry: dict = {
        "id": item_id,
        "reviewer": reviewer,
        "reviewed_on": "2026-02-01",
        "item_sha256": tr.item_sha256(row["source"], row["reference"]),
        "decision": decision,
    }
    if decision in ("accept", "revise"):
        entry.update(meaning=5, fluency=5)
    if decision == "reject":
        entry["comment"] = "unnatural source"
    entry.update(overrides)
    return {k: v for k, v in entry.items() if v is not None}


TWO = [person("rev-a"), person("rev-b")]
ALL_ACCEPTED = [record(i, r) for i in ROW for r in ("rev-a", "rev-b")]


# --- metrics ---------------------------------------------------------------------


class Metrics(unittest.TestCase):
    def test_chrf_identical_and_hand_computed(self) -> None:
        self.assertEqual(mt.chrf("the cat", "the cat"), 100.0)
        # thecat / thehat: character n-gram precision = recall, averaged over orders 1-6.
        self.assertAlmostEqual(mt.chrf("the cat", "the hat"), 28.06, places=2)

    def test_chrf_is_zero_for_nothing_shared(self) -> None:
        self.assertEqual(mt.chrf("xyz", "abc"), 0.0)

    def test_sentence_bleu_matches_hand_derivation(self) -> None:
        # (5/6 · 3/5 · 1/4 · 1/6) ^ (1/4) with no brevity penalty = 37.99
        self.assertAlmostEqual(
            mt.sentence_bleu("the cat is on the mat", "the cat sat on the mat"), 37.99, places=2
        )

    def test_corpus_bleu_has_no_smoothing(self) -> None:
        self.assertEqual(mt.corpus_bleu([("the cat is on the mat", "the cat sat on the mat")]), 0.0)
        self.assertEqual(mt.corpus_bleu([("a b c d e", "a b c d e")]), 100.0)

    def test_corpus_chrf_pools_statistics(self) -> None:
        self.assertEqual(mt.corpus_chrf([("abc", "abc"), ("दो", "दो")]), 100.0)

    def test_tokenizer_keeps_numbers_whole_and_splits_danda(self) -> None:
        self.assertEqual(
            mt.tokenize("10:30 पर ₹1,250 दीजिए।"), ["10:30", "पर", "₹", "1,250", "दीजिए", "।"]
        )

    def test_script_share(self) -> None:
        self.assertEqual(mt.script_share("नमस्ते", "hi"), 1.0)
        self.assertEqual(mt.script_share("hello", "hi"), 0.0)
        self.assertEqual(mt.script_share("123", "en"), 0.0)


# --- regression checks -------------------------------------------------------------


class Checks(unittest.TestCase):
    SRC = "कल 10 बजे क्लिनिक आइए"
    REF = "Come to the clinic tomorrow at 10"

    def test_a_good_translation_has_no_errors(self) -> None:
        self.assertEqual(
            mt.check(self.SRC, "Please come to the clinic tomorrow at 10", self.REF, "en"), []
        )

    def test_number_change(self) -> None:
        errors = mt.check(self.SRC, "Come to the clinic tomorrow at 11", self.REF, "en")
        self.assertEqual(errors, ["number_missing", "number_invented"])

    def test_devanagari_digits_are_the_same_number(self) -> None:
        self.assertEqual(
            mt.check("कल १० बजे आइए", "Come tomorrow at 10", "Come tomorrow at 10", "en"), []
        )

    def test_date_change_day(self) -> None:
        errors = mt.check(
            "15 मार्च को आइए", "Come on 16 March", "Come on 15 March", "en", [["March"]]
        )
        self.assertEqual(errors, ["number_missing", "number_invented"])

    def test_date_change_month(self) -> None:
        errors = mt.check(
            "15 मार्च को आइए", "Come on 15 April", "Come on 15 March", "en", [["March", "Mar"]]
        )
        self.assertEqual(errors, ["entity_missing"])

    def test_missing_meaning(self) -> None:
        errors = mt.check(
            "कल सुबह 10 बजे अपनी पुरानी रिपोर्ट लेकर क्लिनिक आइए",
            "Come at 10",
            "Come to the clinic tomorrow at 10 in the morning with your old reports",
            "en",
        )
        self.assertIn("possible_omission", errors)

    def test_invented_information(self) -> None:
        errors = mt.check(
            self.SRC,
            "Come to the clinic tomorrow at 10 and pay 500 rupees at the desk before seeing the doctor on floor 2",
            self.REF,
            "en",
        )
        self.assertIn("number_invented", errors)
        self.assertIn("possible_addition", errors)

    def test_name_corruption(self) -> None:
        errors = mt.check(
            "प्रिया जयपुर में रहती है",
            "Pria lives in Jaipur",
            "Priya lives in Jaipur",
            "en",
            [["Priya"], ["Jaipur"]],
        )
        self.assertEqual(errors, ["entity_missing"])

    def test_name_matching_ignores_case_and_nukta(self) -> None:
        self.assertEqual(mt.check("Zara is here", "ज़ारा यहाँ है", "ज़ारा यहाँ है", "hi", [["जारा"]]), [])
        self.assertEqual(
            mt.check("ज़ारा यहाँ है", "ZARA is here", "Zara is here", "en", [["Zara"]]), []
        )

    def test_empty_translation(self) -> None:
        self.assertEqual(mt.check(self.SRC, "", self.REF, "en"), ["empty"])
        self.assertEqual(mt.check(self.SRC, "   ", self.REF, "en"), ["empty"])

    def test_no_output(self) -> None:
        self.assertEqual(mt.check(self.SRC, None, self.REF, "en"), ["no_output"])

    def test_same_language_output(self) -> None:
        errors = mt.check(self.SRC, self.SRC, self.REF, "en")
        self.assertEqual(errors[:2], ["same_as_source", "wrong_script"])
        errors = mt.check("Come tomorrow at 10", "Come tomorrow at 10", "कल 10 बजे आइए", "hi")
        self.assertEqual(errors[:2], ["same_as_source", "wrong_script"])

    def test_wrong_script_without_copying(self) -> None:
        self.assertEqual(mt.check("Come tomorrow", "Kal aaiye", "कल आइए", "hi"), ["wrong_script"])

    def test_mixed_hindi_english_source_translates_cleanly(self) -> None:
        source = "कल मेरी meeting 3 बजे है"
        self.assertEqual(
            mt.check(source, "My meeting is at 3 tomorrow", "I have a meeting at 3 tomorrow", "en"),
            [],
        )

    def test_mixed_output_with_one_english_word_is_hindi(self) -> None:
        source = "My Aadhaar card is in the bag."
        self.assertEqual(
            mt.check(source, "मेरा आधार card बैग में है।", "मेरा आधार कार्ड बैग में है।", "hi", [["आधार"]]), []
        )

    def test_categories_are_reported_in_order(self) -> None:
        errors = mt.check("Come at 10", "Come at 10", "10 बजे आइए", "hi")
        self.assertEqual(errors, sorted(errors, key=mt.ERROR_CATEGORIES.index))


# --- dataset ---------------------------------------------------------------------


class DatasetLoading(unittest.TestCase):
    def test_the_shipped_dataset_loads_and_is_balanced(self) -> None:
        dataset = ev.load_dataset(DATA / "manifest.json")
        manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
        pairs = {i.pair for i in dataset.items}
        self.assertEqual(pairs, {"en-hi", "hi-en"})
        for pair in pairs:
            rows = [i for i in dataset.items if i.pair == pair]
            self.assertGreaterEqual(len(rows), 100, pair)
            for category in manifest["categories"]:
                self.assertGreaterEqual(
                    sum(1 for i in rows if i.category == category), 5, (pair, category)
                )

    def test_the_shipped_manifest_never_claims_review_it_has_not_had(self) -> None:
        # The references were drafted with an AI assistant. Until real people review
        # them, the shipped set must say so, list no reviewers and hold no records.
        manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
        registry = json.loads((DATA / "reviewers.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["review"]["status"], "unreviewed")
        self.assertEqual(manifest["review"]["files"], [])
        self.assertEqual(registry["reviewers"], [])
        dataset = ev.load_dataset(DATA / "manifest.json")
        self.assertFalse(dataset.reviewed)
        self.assertEqual(dataset.review["items"]["unreviewed"], len(dataset.items))

    def test_every_shipped_reference_passes_its_own_checks(self) -> None:
        dataset = ev.load_dataset(DATA / "manifest.json")
        for i in dataset.items:
            self.assertEqual(
                mt.check(i.source, i.reference, i.reference, i.tgt_lang, i.entities), [], i.id
            )

    def test_unsupported_language_pair_is_refused(self) -> None:
        data = TempDataset(files={"bn-en": "hi-en.jsonl"})
        self.addCleanup(data.close)
        with self.assertRaisesRegex(ev.DatasetError, "unsupported pair"):
            ev.load_dataset(data.manifest)

    def test_same_language_pair_is_refused(self) -> None:
        data = TempDataset(files={"hi-hi": "hi-en.jsonl"})
        self.addCleanup(data.close)
        with self.assertRaises(ev.DatasetError):
            ev.load_dataset(data.manifest)

    def test_row_languages_must_match_the_file(self) -> None:
        rows = [dict(TempDataset.ROWS[0], src_lang="en", tgt_lang="hi")]
        data = TempDataset(rows=rows)
        self.addCleanup(data.close)
        with self.assertRaisesRegex(ev.DatasetError, "do not match"):
            ev.load_dataset(data.manifest)

    def test_repeated_id_is_refused(self) -> None:
        data = TempDataset(rows=[TempDataset.ROWS[0], TempDataset.ROWS[0]])
        self.addCleanup(data.close)
        with self.assertRaisesRegex(ev.DatasetError, "repeated id"):
            ev.load_dataset(data.manifest)

    def test_missing_field_is_refused(self) -> None:
        row = dict(TempDataset.ROWS[0], reference=" ")
        data = TempDataset(rows=[row])
        self.addCleanup(data.close)
        with self.assertRaisesRegex(ev.DatasetError, "missing reference"):
            ev.load_dataset(data.manifest)

    def test_unknown_category_and_bad_entities_are_refused(self) -> None:
        for row, message in (
            (dict(TempDataset.ROWS[0], category="poetry"), "unknown category"),
            (dict(TempDataset.ROWS[0], entities=[[]]), "entities"),
            (dict(TempDataset.ROWS[0], entities=["Priya"]), "entities"),
        ):
            data = TempDataset(rows=[row])
            self.addCleanup(data.close)
            with self.assertRaisesRegex(ev.DatasetError, message):
                ev.load_dataset(data.manifest)

    def test_hash_changes_with_the_data(self) -> None:
        a, b = TempDataset(), TempDataset(rows=[TempDataset.ROWS[0]])
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.assertNotEqual(ev.load_dataset(a.manifest).sha256, ev.load_dataset(b.manifest).sha256)


# --- native-speaker review ----------------------------------------------------------


class Review(unittest.TestCase):
    def load(self, reviews: list[dict], reviewers: list[dict] | None = None, **kw) -> ev.Dataset:
        data = TempDataset(reviewers=TWO if reviewers is None else reviewers, reviews=reviews, **kw)
        self.addCleanup(data.close)
        return ev.load_dataset(data.manifest)

    def refused(
        self, reviews: list[dict], message: str, reviewers: list[dict] | None = None
    ) -> None:
        with self.assertRaisesRegex(ev.DatasetError, message):
            self.load(reviews, reviewers, status="partial")

    # statuses

    def test_two_acceptances_make_the_set_reviewed(self) -> None:
        dataset = self.load(ALL_ACCEPTED, status="reviewed")
        self.assertTrue(dataset.reviewed)
        self.assertEqual(dataset.reviewers, ("rev-a", "rev-b"))
        self.assertEqual(dataset.review["items"]["accepted"], 2)

    def test_one_reviewer_is_partial_when_two_are_required(self) -> None:
        dataset = self.load([record(i, "rev-a") for i in ROW], status="partial")
        self.assertFalse(dataset.reviewed)
        self.assertEqual(dataset.review["items"]["partial"], 2)

    def test_the_required_number_is_configurable(self) -> None:
        dataset = self.load([record(i, "rev-a") for i in ROW], status="reviewed", required=1)
        self.assertTrue(dataset.reviewed)

    def test_agreed_revision_replaces_the_draft(self) -> None:
        revised = "Please come to the clinic at 10 tomorrow"
        reviews = [
            record("hi-en-everyday-01", r, "revise", reference=revised, issues=["fluency"])
            for r in ("rev-a", "rev-b")
        ] + [record("hi-en-names-01", r) for r in ("rev-a", "rev-b")]
        dataset = self.load(reviews, status="reviewed")
        by_id = {i.id: i for i in dataset.items}
        self.assertEqual(by_id["hi-en-everyday-01"].reference, revised)
        self.assertEqual(dataset.review["items"]["revised"], 1)

    def test_rejected_item_is_left_out(self) -> None:
        reviews = [record("hi-en-everyday-01", r, "reject") for r in ("rev-a", "rev-b")]
        reviews += [record("hi-en-names-01", r) for r in ("rev-a", "rev-b")]
        dataset = self.load(reviews, status="reviewed")
        self.assertEqual([i.id for i in dataset.items], ["hi-en-names-01"])
        self.assertEqual(dataset.review["items"]["rejected"], 1)

    def test_everything_rejected_is_not_reviewed(self) -> None:
        reviews = [record(i, r, "reject") for i in ROW for r in ("rev-a", "rev-b")]
        with self.assertRaises(ev.DatasetError):
            self.load(reviews, status="reviewed")

    # inconsistent reviews

    def test_accept_against_revise_is_a_conflict(self) -> None:
        reviews = [
            record("hi-en-everyday-01", "rev-a"),
            record(
                "hi-en-everyday-01",
                "rev-b",
                "revise",
                reference="Come to the clinic at 10 tomorrow",
            ),
        ] + [record("hi-en-names-01", r) for r in ("rev-a", "rev-b")]
        dataset = self.load(reviews, status="partial")
        self.assertEqual(dataset.review["items"]["conflict"], 1)
        self.assertFalse(dataset.reviewed)
        self.assertEqual(
            {i.id: i.reference for i in dataset.items}["hi-en-everyday-01"],
            "Come to the clinic tomorrow at 10",
        )

    def test_different_revisions_are_a_conflict(self) -> None:
        reviews = [
            record(
                "hi-en-everyday-01",
                "rev-a",
                "revise",
                reference="Come to the clinic at 10 tomorrow",
            ),
            record(
                "hi-en-everyday-01",
                "rev-b",
                "revise",
                reference="Please visit the clinic tomorrow at 10",
            ),
        ]
        self.assertEqual(self.load(reviews, status="partial").review["items"]["conflict"], 1)

    def test_accept_against_reject_is_a_conflict(self) -> None:
        reviews = [
            record("hi-en-everyday-01", "rev-a"),
            record("hi-en-everyday-01", "rev-b", "reject"),
        ]
        self.assertEqual(self.load(reviews, status="partial").review["items"]["conflict"], 1)

    def test_manifest_status_must_match_the_records(self) -> None:
        with self.assertRaisesRegex(ev.DatasetError, "says review status 'reviewed'"):
            self.load([record(i, "rev-a") for i in ROW], status="reviewed")
        with self.assertRaisesRegex(ev.DatasetError, "says review status 'unreviewed'"):
            self.load(ALL_ACCEPTED, status="unreviewed")

    # duplicate and missing reviews

    def test_same_reviewer_twice_is_refused(self) -> None:
        self.refused(
            [record("hi-en-names-01", "rev-a"), record("hi-en-names-01", "rev-a")],
            "already reviewed",
        )

    def test_missing_fields_are_refused(self) -> None:
        for overrides, message in (
            ({"decision": ""}, "decision must be"),
            ({"meaning": None}, "meaning .1-5. is required"),
            ({"fluency": 0}, "fluency must be"),
            ({"meaning": True}, "meaning must be"),
            ({"reviewed_on": None}, "reviewed_on"),
            ({"reviewed_on": "2999-01-01"}, "reviewed_on"),
            ({"item_sha256": None}, "item changed"),
        ):
            self.refused([record("hi-en-names-01", "rev-a", **overrides)], message)

    def test_revision_without_text_is_refused(self) -> None:
        self.refused([record("hi-en-names-01", "rev-a", "revise")], "needs the new reference")

    def test_rejection_without_reason_is_refused(self) -> None:
        self.refused([record("hi-en-names-01", "rev-a", "reject", comment="")], "needs a comment")

    def test_reference_with_accept_is_refused(self) -> None:
        self.refused(
            [record("hi-en-names-01", "rev-a", reference="Priya stays in Jaipur")],
            "only given with",
        )

    def test_revision_equal_to_the_draft_is_refused(self) -> None:
        self.refused(
            [record("hi-en-names-01", "rev-a", "revise", reference="Priya lives in  Jaipur")],
            "use accept",
        )

    def test_revision_that_loses_a_name_or_number_is_refused(self) -> None:
        self.refused(
            [record("hi-en-names-01", "rev-a", "revise", reference="She lives in Jaipur")],
            "entity_missing",
        )
        self.refused(
            [
                record(
                    "hi-en-everyday-01",
                    "rev-a",
                    "revise",
                    reference="Come to the clinic tomorrow at 11",
                )
            ],
            "number_missing",
        )

    def test_revision_may_correct_the_name_list(self) -> None:
        reviews = [
            record(
                "hi-en-names-01",
                r,
                "revise",
                reference="Priya lives in Jaipur city",
                entities=[["Jaipur"]],
            )
            for r in ("rev-a", "rev-b")
        ]
        dataset = self.load(reviews, status="partial")
        self.assertEqual(
            {i.id: i.entities for i in dataset.items}["hi-en-names-01"], (("Jaipur",),)
        )

    def test_stale_review_is_refused(self) -> None:
        stale = record("hi-en-names-01", "rev-a", item_sha256=tr.item_sha256("x", "y"))
        self.refused([stale], "item changed since this review")

    def test_copied_text_must_match(self) -> None:
        self.refused(
            [record("hi-en-names-01", "rev-a", draft_reference="Priya is in Jaipur")],
            "does not match",
        )

    def test_unknown_field_and_item_are_refused(self) -> None:
        self.refused([record("hi-en-names-01", "rev-a", score=5)], "unknown field 'score'")
        bad = record("hi-en-names-01", "rev-a")
        bad["id"] = "hi-en-names-99"
        self.refused([bad], "no dataset item")

    def test_every_problem_is_reported_at_once(self) -> None:
        reviews = [
            record("hi-en-names-01", "nobody"),
            record("hi-en-everyday-01", "rev-a", decision="maybe"),
        ]
        data = TempDataset(reviewers=TWO, reviews=reviews, status="partial")
        self.addCleanup(data.close)
        with self.assertRaises(ev.DatasetError) as caught:
            ev.load_dataset(data.manifest)
        self.assertIn("nobody", str(caught.exception))
        self.assertIn("decision must be", str(caught.exception))

    # reviewers

    def test_unknown_reviewer_is_refused(self) -> None:
        self.refused([record("hi-en-names-01", "rev-c")], "not in reviewers.json")

    def test_reviewer_must_know_both_languages(self) -> None:
        hindi_only = [person("hi-native-01", native=("hi",), fluent=())]
        self.refused([record("hi-en-names-01", "hi-native-01")], "is not native in en", hindi_only)

    def test_program_names_are_not_people(self) -> None:
        for rid in ("claude", "gpt-4o", "auto-review", "ai-01", "model-reviewer", "review-bot"):
            self.refused([], "names a program", [person(rid)])

    def test_reviewer_entries_are_checked(self) -> None:
        for entry, message in (
            (person("Rev A"), "pseudonym"),
            (person("someone@example.com"), "pseudonym"),
            (person("rev-a", attested=False), "attested"),
            (person("rev-a", qualification=" "), "qualification"),
            (person("rev-a", native=()), "native language"),
            (person("rev-a", native=("bn",)), "languages must be"),
            (person("rev-a", added_on="tomorrow"), "added_on"),
        ):
            self.refused([], message, [entry])
        self.refused([], "repeated id", [person("rev-a"), person("rev-a")])

    def test_reviewers_in_the_manifest_are_refused(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        data.write_manifest({"status": "unreviewed", "reviewers": ["rev-a"], "files": []})
        with self.assertRaisesRegex(ev.DatasetError, "reviewers belong in the reviewers file"):
            ev.load_dataset(data.manifest)

    def test_listed_file_must_exist(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        data.write_manifest({"status": "unreviewed", "files": ["reviews/gone.jsonl"]})
        with self.assertRaisesRegex(ev.DatasetError, "missing"):
            ev.load_dataset(data.manifest)

    def test_review_records_change_the_dataset_hash(self) -> None:
        a = self.load([], status="unreviewed")
        b = self.load([record("hi-en-names-01", "rev-a")], status="partial")
        self.assertNotEqual(a.sha256, b.sha256)

    # command line

    def test_import_refuses_a_bad_file_and_changes_nothing(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        before = data.manifest.read_bytes()
        sheet = data.path / "sheet.jsonl"
        sheet.write_text(
            json.dumps(record("hi-en-names-01", "rev-a", decision="")) + "\n", encoding="utf-8"
        )
        with patch("sys.stderr"):
            self.assertEqual(tr.main(["--manifest", str(data.manifest), "import", str(sheet)]), 1)
        self.assertEqual(data.manifest.read_bytes(), before)
        self.assertFalse((data.path / "reviews").exists())

    def test_import_adds_a_good_file_and_updates_the_status(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        for n, reviewer in enumerate(("rev-a", "rev-b")):
            sheet = data.path / f"sheet-{n}.jsonl"
            body = "\n".join(json.dumps(record(i, reviewer)) for i in ROW)
            sheet.write_text(body + "\n", encoding="utf-8")
            with patch("sys.stdout"):
                self.assertEqual(
                    tr.main(["--manifest", str(data.manifest), "import", str(sheet)]), 0
                )
        manifest = json.loads(data.manifest.read_text(encoding="utf-8"))
        self.assertEqual(
            manifest["review"]["files"], ["reviews/sheet-0.jsonl", "reviews/sheet-1.jsonl"]
        )
        self.assertEqual(manifest["review"]["status"], "reviewed")
        self.assertTrue(ev.load_dataset(data.manifest).reviewed)
        with patch("sys.stderr"):
            self.assertEqual(tr.main(["--manifest", str(data.manifest), "import", str(sheet)]), 1)

    def test_template_needs_a_registered_reviewer_and_blank_sheets_are_refused(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        sheet = data.path / "sheet.jsonl"
        with self.assertRaisesRegex(SystemExit, "not in reviewers.json"):
            tr.main(
                [
                    "--manifest",
                    str(data.manifest),
                    "template",
                    "--reviewer",
                    "rev-z",
                    "--pair",
                    "hi-en",
                    "--out",
                    str(sheet),
                ]
            )
        with patch("sys.stdout"):
            tr.main(
                [
                    "--manifest",
                    str(data.manifest),
                    "template",
                    "--reviewer",
                    "rev-a",
                    "--pair",
                    "hi-en",
                    "--out",
                    str(sheet),
                ]
            )
        rows = [json.loads(line) for line in sheet.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["id"] for r in rows], list(ROW))
        self.assertEqual(
            rows[0]["item_sha256"], record("hi-en-everyday-01", "rev-a")["item_sha256"]
        )
        with patch("sys.stderr"):
            self.assertEqual(tr.main(["--manifest", str(data.manifest), "import", str(sheet)]), 1)

    def test_check_on_the_shipped_set(self) -> None:
        with patch("sys.stdout"):
            self.assertEqual(tr.main(["check"]), 0)


# --- the provider path, with fakes -----------------------------------------------------


class ProviderSystem(unittest.TestCase):
    def system(self, *answers: object) -> tuple[ev.ModelSystem, FakeProvider]:
        provider = FakeProvider(*answers)
        return ev.ModelSystem(lambda: provider, live=False, timeout_s=2), provider

    def test_good_answer_is_shown_and_scored(self) -> None:
        system, _ = self.system(answer("Come tomorrow at 10"))
        out = system.translate(item())
        self.assertEqual((out.status, out.text, out.shown), ("ok", "Come tomorrow at 10", True))
        self.assertIsNotNone(out.latency_ms)

    def test_malformed_provider_response(self) -> None:
        for raw in (
            "Sure! Here it is: Come tomorrow",
            '{"text": "Come tomorrow"}',
            '{"translation": 5}',
            "[]",
        ):
            system, _ = self.system(raw)
            out = system.translate(item())
            self.assertEqual((out.status, out.text, out.shown), ("invalid", None, False), raw)

    def test_output_the_server_would_hide_is_still_scored(self) -> None:
        system, _ = self.system(answer("Come tomorrow at 11"))
        out = system.translate(item())
        self.assertEqual((out.status, out.shown), ("ok", False))
        system, _ = self.system(answer("Come tomorrow at 11"))
        report = ev.evaluate(
            ev.Dataset("t", "0", "unreviewed", (), (item(),), "x"),
            CONFIG,
            system,
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )
        example = report["examples"][0]
        self.assertEqual(example["errors"], ["number_missing", "number_invented"])
        self.assertEqual(report["aggregate"]["hi-en"]["rates"]["hidden_by_server_checks"], 1.0)

    def test_provider_failure_and_timeout(self) -> None:
        system, _ = self.system(ProviderError("llm", "HTTP 500", retryable=False))
        self.assertEqual(system.translate(item()).status, "failed")
        system, _ = self.system(ProviderError("llm", "ReadTimeout", retryable=False, timeout=True))
        self.assertEqual(system.translate(item()).status, "timeout")

    def test_no_provider_is_a_failure_not_a_crash(self) -> None:
        system = ev.ModelSystem(lambda: None, live=False)
        self.assertEqual(system.translate(item()), ev.Output(None, "failed"))

    def test_its_breaker_is_not_the_servers(self) -> None:
        system, provider = self.system()
        statuses = [system.translate(item()).status for _ in range(7)]
        self.assertEqual(statuses[-1], "breaker_open")
        self.assertLess(provider.calls, 7)
        server = ModelTranslator(lambda: FakeProvider(answer("Come tomorrow at 10")))
        self.assertFalse(server.breaker.is_open)
        self.assertEqual(server.translate("कल 10 बजे आइए", "hi", "en", 2).status, "ok")

    def test_command_line_refuses_provider_without_allow_live(self) -> None:
        with (
            patch("app.core.env.load_env") as load_env,
            self.assertRaisesRegex(SystemExit, "allow-live"),
        ):
            ev.build_system("provider", allow_live=False, timeout_s=1)
        load_env.assert_not_called()

    def test_command_line_refuses_provider_without_a_key(self) -> None:
        with (
            patch("app.core.env.load_env"),
            patch.object(ev, "live_provider", return_value=None),
            self.assertRaisesRegex(SystemExit, "LLM_API_KEY"),
        ):
            ev.build_system("provider", allow_live=True, timeout_s=1)

    def test_unknown_system_is_refused(self) -> None:
        with self.assertRaises(SystemExit):
            ev.build_system("gpt", allow_live=False, timeout_s=1)


# --- runner, reports, gates ------------------------------------------------------------


class Runner(unittest.TestCase):
    def setUp(self) -> None:
        self.data = TempDataset()
        self.addCleanup(self.data.close)

    def run_file(self, outputs: dict[str, str | None], data: TempDataset | None = None) -> dict:
        data = data or self.data
        system = ev.FileSystem(data.outputs(outputs))
        return ev.evaluate(
            ev.load_dataset(data.manifest), CONFIG, system, now=datetime(2026, 1, 1, tzinfo=UTC)
        )

    def test_references_score_perfectly_and_echo_is_caught(self) -> None:
        dataset = ev.load_dataset(self.data.manifest)
        report = ev.evaluate(dataset, CONFIG, ev.ReferenceSystem())
        self.assertEqual(report["aggregate"]["hi-en"]["corpus_chrf"], 100.0)
        self.assertEqual(report["gates"]["status"], "not_applicable")
        echo = ev.evaluate(dataset, CONFIG, ev.EchoSystem())
        self.assertTrue(all(e["errors"] for e in echo["examples"]))
        self.assertEqual(echo["aggregate"]["hi-en"]["rates"]["empty_or_same"], 1.0)

    def test_results_are_deterministic(self) -> None:
        dataset = ev.load_dataset(self.data.manifest)
        a = ev.evaluate(dataset, CONFIG, ev.EchoSystem(), now=datetime(2026, 1, 1, tzinfo=UTC))
        b = ev.evaluate(dataset, CONFIG, ev.EchoSystem(), now=datetime(2026, 6, 1, tzinfo=UTC))
        self.assertNotEqual(a["generated_at"], b["generated_at"])
        self.assertEqual(a["results_sha256"], b["results_sha256"])

    def test_missing_output_counts_as_failure(self) -> None:
        report = self.run_file({"hi-en-everyday-01": GOOD["hi-en-everyday-01"]})
        names = report["examples"][1]
        self.assertEqual((names["status"], names["errors"]), ("missing", ["no_output"]))
        self.assertEqual(report["aggregate"]["hi-en"]["rates"]["failure"], 0.5)

    def test_unavailable_metrics_are_listed_not_faked(self) -> None:
        report = self.run_file(GOOD)
        self.assertEqual(set(report["metrics"]["unavailable"]), {"comet", "adequacy", "fluency"})
        self.assertNotIn("mean_adequacy", report["aggregate"]["hi-en"])

    def test_unreviewed_references_never_pass(self) -> None:
        report = self.run_file(GOOD)
        self.assertEqual(report["gates"]["status"], "not_applicable")
        self.assertIn("not been reviewed", report["gates"]["reason"])
        self.assertIn("UNREVIEWED", report["kind_of_result"])

    def test_a_manifest_flag_alone_cannot_claim_review(self) -> None:
        data = TempDataset(status="reviewed")
        self.addCleanup(data.close)
        with self.assertRaisesRegex(ev.DatasetError, "review records give 'unreviewed'"):
            ev.load_dataset(data.manifest)

    def test_partial_review_is_not_applicable(self) -> None:
        reviews = [record(i, "rev-a") for i in ROW]
        data = TempDataset(reviewers=TWO, reviews=reviews, status="partial")
        self.addCleanup(data.close)
        gates = self.run_file(GOOD, data)["gates"]
        self.assertEqual(gates["status"], "not_applicable")
        self.assertIn("partial", gates["reason"])

    def test_gates_pass_and_fail_on_reviewed_references(self) -> None:
        data = TempDataset(reviewers=TWO, reviews=ALL_ACCEPTED, status="reviewed")
        self.addCleanup(data.close)
        report = self.run_file(GOOD, data)
        self.assertEqual(report["dataset"]["review"]["items"]["accepted"], 2)
        self.assertIn("human-reviewed", report["kind_of_result"])
        self.assertEqual(self.run_file(GOOD, data)["gates"]["status"], "pass")
        bad = dict(GOOD, **{"hi-en-everyday-01": "Come to the clinic tomorrow at 11"})
        gates = self.run_file(bad, data)["gates"]
        self.assertEqual(gates["status"], "fail")
        failed = {c["gate"] for c in gates["checks"] if not c["met"]}
        self.assertEqual(failed, {"max_number_error_rate"})

    def test_reports_are_written_as_json_and_csv(self) -> None:
        report = self.run_file(GOOD)
        json_path, csv_path = ev.write_reports(report, self.data.path / "out")
        self.assertEqual(
            json.loads(json_path.read_text(encoding="utf-8"))["results_sha256"],
            report["results_sha256"],
        )
        with csv_path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([r["id"] for r in rows], list(GOOD))
        self.assertNotIn(":", json_path.name)

    def test_ratings_are_loaded_and_checked(self) -> None:
        data = TempDataset(reviewers=[*TWO, person("hi-only", native=("hi",), fluent=())])
        self.addCleanup(data.close)
        dataset = ev.load_dataset(data.manifest)
        path = data.path / "ratings.csv"
        header = "id,reviewer,adequacy,fluency,system\n"
        path.write_text(
            header + "hi-en-names-01,rev-a,5,4,\nhi-en-names-01,rev-b,3,,\n", encoding="utf-8"
        )
        ratings = ev.Ratings.load(path, dataset)
        self.assertEqual(ratings.adequacy["hi-en-names-01"], [5, 3])
        system = ev.FileSystem(data.outputs(GOOD))
        report = ev.evaluate(dataset, CONFIG, system, ratings)
        self.assertEqual(report["aggregate"]["hi-en"]["mean_adequacy"], 4.0)
        self.assertNotIn("adequacy", report["metrics"]["unavailable"])
        for body, message in (
            ("hi-en-names-01,,5,5,", "needs a reviewer"),
            ("hi-en-names-01,rev-a,6,5,", "1 to 5"),
            ("hi-en-names-01,rev-a,five,5,", "1 to 5"),
            ("nope,rev-a,5,5,", "no dataset item"),
            ("hi-en-names-01,someone,5,5,", "not in reviewers.json"),
            ("hi-en-names-01,hi-only,5,5,", "not qualified"),
            ("hi-en-names-01,rev-a,5,5,\nhi-en-names-01,rev-a,4,4,", "twice"),
            ("hi-en-names-01,rev-a,5,5,other", "rates system 'other'"),
        ):
            path.write_text(header + body + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ev.DatasetError, message):
                ev.Ratings.load(path, dataset, system="echo")

    def test_ratings_of_a_different_output_are_refused(self) -> None:
        data = TempDataset(reviewers=TWO)
        self.addCleanup(data.close)
        dataset = ev.load_dataset(data.manifest)
        path = data.path / "ratings.csv"
        stale = ev.output_sha256("an older output")
        path.write_text(
            f"id,reviewer,adequacy,fluency,output_sha256\nhi-en-names-01,rev-a,5,5,{stale}\n",
            encoding="utf-8",
        )
        ratings = ev.Ratings.load(path, dataset)
        with self.assertRaisesRegex(ev.DatasetError, "different output"):
            ev.evaluate(dataset, CONFIG, ev.FileSystem(data.outputs(GOOD)), ratings)

    def test_limit_per_pair(self) -> None:
        dataset = ev.load_dataset(self.data.manifest)
        report = ev.evaluate(dataset, CONFIG, ev.ReferenceSystem(), limit=1)
        self.assertEqual(report["dataset"]["size"], {"hi-en": 1})

    def test_main_writes_control_reports(self) -> None:
        out = self.data.path / "main"
        config = dict(CONFIG, dataset=str(self.data.manifest), pairs=["hi-en"])
        config_path = self.data.path / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        with patch("sys.stdout"):
            self.assertEqual(
                ev.main(["--system", "echo", "--config", str(config_path), "--out", str(out)]), 0
            )
        self.assertTrue((out / "translation-echo-0.0.1.json").exists())


# --- synthetic benchmark ---------------------------------------------------------------


class Benchmark(unittest.TestCase):
    def test_overload_is_refused_at_once_not_queued(self) -> None:
        scenario = bench.Scenario("t", 16, 400, 150, 200, 0.0, 0.0, timeout_s=1, max_concurrent=2)
        result = asyncio.run(bench.run_load(scenario))
        self.assertGreater(result["outcomes"].get("skipped:busy", 0), 0)
        self.assertLessEqual(result["max_threads_busy_seen"], 2)
        self.assertLess(result["latency_ms"]["skipped:busy"]["p95"], 50)

    def test_slow_requests_time_out(self) -> None:
        scenario = bench.Scenario("t", 2, 100, 1, 2, 0.0, 1.0, timeout_s=0.1, max_concurrent=2)
        result = asyncio.run(bench.run_load(scenario))
        self.assertEqual(result["outcomes"], {"failed:timeout": 2})

    def test_breaker_opens_and_recovers(self) -> None:
        result = bench.run_breaker(cooldown_s=0.05)
        self.assertEqual(result["requests_sent_while_failing"], 5)
        self.assertEqual(result["while_failing"][5:], ["breaker_open"] * 3)
        self.assertEqual(result["after_cooldown_and_recovery"], ["ok", "ok"])


if __name__ == "__main__":
    unittest.main()
