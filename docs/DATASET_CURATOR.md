# Dataset curator

Extracts a table from a list of papers. You define the fields; a language model points at the text that holds each value; code then looks the quoted text up in the file, reads the value from it and converts the unit. Every cell keeps its source.

The command line, bulk runs and the web UI ("Full text & datasets", tab "Datasets") use the same engine in `src/refchecker/curation`.

## What "Found in source" means

The quoted text is in the file, and the value follows from it by a stated rule. A model chose the row and the field, so each value still needs human review, and rows can be missed. No figures about how often the model is right are given here, because none were measured. This feature was tested with a stand-in for the model, not with a real one.

## Define the fields

Write a JSON file, or let the model draft one from a description:

```bash
academic-refchecker --propose-schema "One row per treatment arm with the number of animals and the daily dose" \
    --schema-output schema.json --llm-provider openai
```

The draft has `"confirmed": false`. Check and edit it, then set it to `true`. In the web UI you edit the proposal and confirm it by continuing.

```json
{
  "title": "Doses",
  "row_definition": "treatment arm",
  "confirmed": true,
  "fields": [
    {"name": "arm", "type": "text", "is_key": true},
    {"name": "n", "type": "integer", "description": "Animals in the arm"},
    {"name": "dose", "type": "number", "unit": "mg", "description": "Daily dose"},
    {"name": "design", "type": "category", "allowed_values": [
      {"value": "randomised", "synonyms": ["randomized"]}, {"value": "observational"}]}
  ]
}
```

Types: `text`, `number`, `integer`, `category`, `boolean`, `date`. Fields with `is_key` identify a row; they can be left out when there is one row per paper.

## Run

```bash
academic-refchecker --curate schema.json --paper-list papers.csv --curate-output doses --llm-provider openai
```

`--paper` takes one paper. In a `.csv` list, a `files` column attaches local files to a paper, separated by `;`. Papers without a file are searched with the [full-text finder](FULLTEXT_FINDER.md).

| Option | Meaning |
|---|---|
| `--curate-output DIR` | Run folder. The same command resumes it; a run with other fields, papers, files or model is refused. The part size and the choice about supplements stay as they were at the start |
| `--curate-retry-failed` | On resume, also repeat papers that failed, had no text or were partly read. A file of yours that cannot be read is not repeated; start a new run with another file (in the web UI: "Duplicate and edit"), which reads all papers again |
| `--curate-include-unverified` | Export unverified values too, each with its status |
| `--curate-export-only` | Write the exports again without calling a model |
| `--curate-max-calls N` | Model calls per paper (default 20) |
| `--curate-max-tokens N`, `--curate-max-usd X` | Stop the run at a limit. No new call is sent after the limit is reached, but calls already under way finish: the run can go over by up to two calls, and a call can be large. To resume, run the command again with a higher limit, or with 0 for none; the change is recorded in the manifest. A limit the run has already passed is refused and not recorded. The token limit needs a provider that reports token counts, the cost limit a model with a known price; without them the run stops and says so |
| `--curate-part-chars N` | Characters sent at once (default 120,000). Longer papers are split at paragraphs and table rows, with an overlap |
| `--no-supplements` | Leave supplementary files out |

The web UI has the same options; it takes up to 200 papers per run (`MAX_CURATION_PAPERS`).

Text of the papers is sent to the provider you choose. Stopping keeps finished papers, and stored answers are used again on resume, so they are not paid for twice. Only one process or request can work on a run at a time.

When a title gives only candidates, the web UI lets you choose one and reads that paper; the rest of the run is kept. The other candidates stay, so you can choose again; the rows of the first choice are then removed. On the command line the candidates are printed; put the right identifier in the list and use another `--curate-output`.

A run ends as "finished", "finished with gaps" (a paper was not found, failed or was not read in full, or a sheet was only sampled), "no rows", "limit reached" or "stopped".

## How a cell is checked

1. The quoted text must be in the named place. Only whitespace, line-end hyphens, ligatures and variants of dashes, quotes and the micro sign are treated as equal. Letter case, digits, signs, decimal marks and superscripts must match. A longer quote found in one other place gets the right location; one found in several places is not verified.
2. The number must be a whole number in that text, not part of `15`, `0.5`, `3–5` or `p53`, and with its sign and exponent.
3. It must stand in a sentence, or in a table cell with a row label and a column header.
   A bound in words keeps its direction ("not more than 5" is `≤5`, "18 years or older" is `≥18`). A comparison that no rule reads leaves the cell unverified, and so does a word of negation in the same clause ("no animal received more than 5 mg"), because it can turn the bound round, and a word that excludes or forbids anywhere in the sentence ("patients older than 65 years were ineligible"). These word rules are lists and can miss a wording. A multiplier does the same: "1.5 million", or `×10³`, `10*3/uL`, `1e6`, `K/µL`, "thousands" or "log" in a column header, row label, caption or footnote, or in the sentence apart from the number ("the count (×10⁹/L) was 5"), is not applied, unless the field itself names that unit or scale. `103/mL`, `109 L-1` or `(109)` in a label can be 10³ or 10⁹ with a lost superscript and is refused too; a label such as "Placebo (105)" is refused for the same reason.
4. The unit must be printed with the number, in its table labels, or in the caption or footnotes. The unit of the field is never assumed. A longer unit, such as `mg kg-1` or "mg ... per kg", does not count as `mg`; "per kg" is also looked for elsewhere in the same clause and in the table labels, unless it belongs to another amount. A field without a unit does not take a number that is printed with one.
5. Code converts the unit from a fixed table and records the factor or formula. Powers of ten and whole-number factors are exact. Other results are rounded to the digits printed in the source, and the unrounded value is kept in the provenance.
6. A category, or one of the other wordings you listed, must be in the quoted text, with no word of negation or doubt (not, whether, unclear) in the same clause. A plain yes or no counts only as a whole table cell or after a label with a colon.
7. Cells from different rows of one table are not joined into one row. A row whose key is not verified is held back.

Kept as printed: `<`, `>`, `±` with SD, SEM or CI only when the text says which, and markers such as ND or NR, which are never turned into 0.

Not verified on purpose:

- one end of a range ("3–5", "between 3 and 5", "doses from 3 to 5", "3 mg up to 5 mg", "3 mg–5 mg", "3 tablets–5 tablets"). After a verb of change ("increased from 3 to 5") both numbers are read
- the number after `±` when the source does not say what it is
- `1,234`, because the comma can be a decimal or a thousands mark
- `10-3`, where a superscript may have been lost
- mass to molar concentration, which needs a molar mass
- temperature differences, which are not converted
- values that are calculated and not printed
- quotes from the reference list, and sentences written as instructions to a program

## Exports

XLSX with the sheets `values`, `provenance` and `run_manifest`, or CSV as `values.csv`, `provenance.csv` and `manifest.json`. They are joined by `row_id` and `field`.

The default export has only values found in the source. All other cells are blank, counted in `excluded_cells`, and listed with their reason in the provenance. The manifest holds the fields, model, limits and changes to them, the versions of the prompt and checks the rows were made with (and, apart from these, those of the app that wrote the export), tokens, cost or "unknown", and for each paper the files with SHA-256, the sources tried and the parts that were or were not read. Keys, contact addresses and local paths are not written.

A bound is exported as text (`<0.001`), so it cannot be read as `0.001`. Text that begins with `=`, `+`, `-` or `@` is stored as text in XLSX and gets a leading `'` in CSV.

Sheets with more than 200 rows are read by code: the model only names the columns, and up to 2,000 rows are taken. A longer sheet makes the paper "partly read". When the model finds no matching columns in the first 20 rows, the rest of the sheet is not read; the paper then carries a note that says so.

Long papers are read in overlapping parts. A row that two parts give in the same words from the same places is stored once; the manifest counts the rows left out. All other rows are kept, unverified ones too.

## Limits

- A quote proves that the text is there, not that it answers the field. A control-arm value can end up in the treatment row.
- The wording rules are for English and are a list, not an understanding of the sentence. A wording that is not on the list can still be misread, so read the quoted sentence. A number in a sentence with a negation ("did not enrol 45 patients") can be verified; the cell then has a note.
- A phrase planted in a paper can be quoted like any other. The quote shows where a value came from.
- Rows can be missed, and running again can give other rows with the same settings.
- Values in figures and images are not read. Scans have no text and are not read.
- "Not reported by the model" is the model's answer, not proof that the paper has no value.
- Tables without ruled lines in PDFs are plain text. Their numbers often lack labels and then stay unverified.
- Merged spreadsheet cells keep their text only in the first cell. Formulas are read as the stored result.
- `.xls`, `.xlsb` and encrypted workbooks are not read.
- Cost is shown only for a price the provider library reports or this app lists for that exact model. Otherwise it is "not known".
- Cells cannot be edited in the app. Export the table to change it.
- You are responsible for the licence terms of the papers when you share quotes or tables.
