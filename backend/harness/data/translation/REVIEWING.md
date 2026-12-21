# Reviewing the Hindi↔English references

Thank you for reviewing. EchoSaathi shows live translations of a phone or
face-to-face conversation to people who are deaf, hard of hearing or speech
impaired. To measure how good those translations are, we compare them with
**reference translations**: one good translation of each test sentence.

The 210 references in this folder were **drafted with an AI assistant**. Until
people who speak both languages have checked them, no quality score means anything.
Your review is what makes them usable.

## Who can review

- For **Hindi→English** (`hi-en.jsonl`): English is your native language, or you
  write it as well as a native speaker, **and** you read Hindi fluently.
- For **English→Hindi** (`en-hi.jsonl`): Hindi is your native language **and** you
  read English fluently.
- You review yourself, without machine translation or AI tools. You may use a
  dictionary.
- Each sentence needs **two** reviewers who work independently: don't look at the
  other person's answers before you finish.

A maintainer adds you to `reviewers.json` under a pseudonym (for example
`hi-native-01`). Your real name and contact details are not stored in the
repository. The maintainer sets `attested` to true only after you have confirmed
that you will review yourself, without machine translation.

## What you receive

A maintainer runs this command and sends you the file it writes:

```bash
uv run python -m harness.translation_review template --reviewer hi-native-01 --pair en-hi --out en-hi-hi-native-01.jsonl
```

Each line is one sentence:

```json
{"id": "en-hi-names-03", "reviewer": "hi-native-01", "reviewed_on": "", "item_sha256": "…",
 "source": "Take the bus to Connaught Place.", "draft_reference": "कनॉट प्लेस के लिए बस लीजिए।",
 "decision": "", "meaning": null, "fluency": null, "issues": [], "comment": ""}
```

Leave `id`, `reviewer`, `item_sha256`, `source` and `draft_reference` unchanged.
Fill in the rest. A spreadsheet is fine too: the maintainer can turn it into this
format, as long as every field is kept.

## What to decide for each sentence

Read the **source**, then the **draft reference**. Ask: would a careful, fluent
human translator, interpreting a real conversation, have written something like
this?

| `decision` | When | Also fill in |
|---|---|---|
| `accept` | The draft is a correct, natural translation. It doesn't have to be the one you would have written | `meaning`, `fluency` |
| `revise` | The draft has a mistake, or sounds unnatural. Write a better one in `reference` | `reference`, `meaning` and `fluency` **of your version**, `issues` |
| `reject` | The source itself is wrong, unnatural, offensive, or can't be translated sensibly | `comment` saying why |

Also fill in `reviewed_on` with the date, as `YYYY-MM-DD`.

### What to check

- **Meaning.** Is everything in the source there, with nothing added, dropped or
  changed? Check negation ("not"), who does what to whom, tense, and politeness
  (आप / तुम / तू, "please").
- **Fluency and grammar.** Does it read like something a native speaker would say
  in conversation? Spoken, everyday language is right here; formal or literary
  language is not. Check agreement and postpositions in Hindi, and articles and
  tense in English.
- **Names.** People, places, organisations and brands must be kept, in the usual
  spelling for the target script (for example `Lucknow` / `लखनऊ`). A name must not
  be translated as a word ("Priya" stays a name, not "dear").
- **Numbers, amounts, dates and times.** Every number must survive exactly. Digits
  stay digits (`10:30`, `1,250`, `110001`); morning, evening and night must match
  (शाम 6:45 = 6:45 in the evening / pm). Months and weekdays must not change.
- **Code-switching.** Hindi speakers often use English words (appointment, OTP,
  form), and English speakers use Hindi words (chai, aloo, bhaiya). The translation
  should read naturally in the target language. In Hindi, an English word that
  people really use in Devanagari or Latin script (OTP, UPI, फ़ॉर्म) is fine.
- **Ambiguity.** Some sentences are ambiguous on purpose (कल = yesterday or
  tomorrow; he / she / they). The `note` field in the dataset file says which
  reading the draft chose. Accept the draft if its reading is reasonable. Revise
  only if it is wrong or less likely, and say why in `comment`.
- **Gender.** Hindi verbs show the speaker's gender. Where the source doesn't say,
  the draft assumes one and the note says so. Accept that, unless the sentence makes
  the other reading clearly more likely.

### Ratings

Both on a scale of 1 to 5, for the final reference: the draft if you accept it,
your version if you revise it.

| Score | `meaning` | `fluency` |
|---|---|---|
| 5 | All of the meaning, nothing added | Fully natural, as a native speaker would say it |
| 4 | All of the important meaning; a small nuance lost | Natural, one small awkwardness |
| 3 | The main point survives; some detail lost or added | Understandable, clearly not native |
| 2 | Important meaning lost or changed | Hard to read |
| 1 | Wrong or unrelated | Not acceptable |

`issues` lists what you corrected or noticed, from: `meaning`, `fluency`, `names`,
`numbers`, `dates`, `code_switching`, `ambiguity`, `grammar`, `other`.

A revised reference must keep every number from the source and every name listed
for that sentence. If the name list in the dataset file is itself wrong, add an
`entities` field to your record with the corrected list (each name as a list of
accepted spellings, for example `[["लखनऊ"], ["प्रिया"]]`).

## What happens next

The maintainer imports your file:

```bash
uv run python -m harness.translation_review import en-hi-hi-native-01.jsonl
```

The import refuses the **whole file** and lists every problem if it finds:

- a blank or unknown decision;
- a missing rating;
- an unknown or unqualified reviewer;
- a sentence you reviewed twice;
- a sentence that changed after you received the file;
- a revision that drops a number or name.

Nothing is half-imported.

Once two reviewers have finished a sentence:

- if you both accepted, the draft stands;
- if you both revised to the **same** text, your text replaces the draft;
- if you both rejected, the sentence is left out;
- otherwise it is a **conflict**: the two of you agree on one answer, and each of
  you corrects your own record. Nobody else decides for you.

Quality scores count only when every sentence is accepted, revised or rejected. Run
`uv run python -m harness.translation_review check` to see how far the review has
got.

## Privacy

The sentences are made up and contain no real person's data. Don't add real names,
phone numbers or addresses in your revisions or comments.
