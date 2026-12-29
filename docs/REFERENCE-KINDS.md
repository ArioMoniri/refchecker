# Kinds of references, title repair and optional sources

What RefChecker does with a citation it cannot match by title. The rules are
in the shared core, so the command line, bulk runs, the web UI and the desktop
app give the same results and the same sentences.

## Citation strings

A deterministic parser splits a citation string into fields when no LLM or
GROBID does. For Vancouver strings (`Alder B, Birch C. Title. J Example.
2015;10(2):100-5.`), also with the punctuation lost, it follows these rules:

- Quotes mark the title only when they hold all of it.
- An author list or a journal is never the title. A group name before a further
  title is an author; directly before the journal, after an author list, it is
  the title (`Guidelines of the FABLE Study Group`).
- An entry that gives only a journal, year, volume and pages has no title. In a
  PubMed list its PMID is used when the record agrees with the text: the
  journal, year, volume and first page, or the first author and year.
  Otherwise the reference is `not_checked`.
- `Guidelines: 7. Rating the evidence` is one title.
- A numbered list is split at `1.` or `1)`, also when it starts at another
  number. Two entries are split only when each has a year, the second opens with
  authors, or the list starts at 1 and its first entry ends as a sentence does.
- When no title can be read, the title stays empty. The authors, year and DOI
  are kept, and the DOI is still looked up. Without an identifier the
  reference is `not_checked` with the code `unparsed_reference`. The same code
  is given to an unmatched citation in a non-Latin script that could not be
  split into authors, title and journal.
- A group author ("ARDSNet", "EXAMPLE Investigators") cannot be compared with a
  record that lists persons, nor the reverse. The result has a note that says so,
  and no author error.

Fields read this way have `extraction_confidence` `low`.

## Title read from the DOI record

When the cited DOI resolves but the parsed title does not match its record,
the title is taken from the record only if the citation text agrees with it:

- the record's title has at least 3 words and 20 characters, and stands in the
  citation text on word boundaries, or a stretch of equal length is at least
  0.92 similar and differs in no number, Roman numeral, negation or opposite;
- the surname of an author in the record stands before it;
- the years differ by at most 1;
- the title was in fact misread. When the parsed title is the matching stretch
  itself, a difference is the citation's own and the title error stands.

It is not used for text assembled from structured fields, after "Erratum to",
"Comment on", "Author reply" and the like, or when the cited title is longer
than the record's. Only the title finding is dropped: authors, year, venue and
DOI are still compared. After a match that is only similar, every word that
differs is reported as a title warning, a plural included; British or American
spelling (`tumour`, `tumor`) and `&` for `and` are not. `title_similarity` is
that of the cited words. The result carries the
note `title_repaired_from_doi`. Title and year without an author, and year,
volume and page with any surname, are deliberately not enough.

Limit: a title that was read correctly goes through the general title
comparison, which is less strict. It does not report some real differences:
`female rats` for `male rats`, `part 2` for `part 1`, or a prefix or subtitle
such as `Authors' reply:` or `: erratum`.

## Not a public work

A citation that says "personal communication", "unpublished data" (or results,
observations, manuscript), "data on file" or is an approval or clearance
letter has no public record. No source is asked and it is not flagged. The
words must be the source and not the topic. A citation that also has a DOI,
PMID, arXiv id, URL, journal volume and page, or a title in a journal is checked
normally: "(unpublished data)" on a journal citation does not take it out of the
check. If it is not found it stays flagged, and `outcome_reason` records the words.

Limit: a citation with an invented title, no journal and the words "unpublished
data" is not searched for. The result says so. For BibTeX, `note` and
`howpublished` are read; other fields are not.

## Not found, but often not indexed

When every source answered and none had the work, the citation is described as
`not_indexed_expected` if it has a language marker (`Japanese.`, `[in
German]`, or a BibTeX `note = {in German}`), a publisher and city, or a report number. This is a hint about where
to look. It is no evidence that the work exists, and an invented citation can
carry the same features, so the reference stays flagged under its own
`flag_basis`. It is not applied when a source failed (`indeterminate`), when the
citation has a DOI, PMID or arXiv id, or when another article stands at the
cited journal, volume and page. In that case the result names the article that
stands there.

An article by the cited first author at that place can be the cited work with
its title translated differently, or the citation can be wrong. The description
is then kept and the article is named with it, so that the two can be compared.
When no authors can be compared, the description is not given and the result
says so.

## Translated titles

A citation whose title is marked as a translation or is not in English is
looked up in PubMed by its place. It matches only when the first author, the
journal, the year, the volume and the first page all agree and exactly one
record has them. A record with a title in the same language that names another
work is refused. The result says that the titles were not what matched.

## Possible merge in a deposited list

In a list deposited by a publisher, one entry can hold the DOI of one reference
and the title of the next. `possible_deposit_merge` is raised when the DOI's
record has the cited authors and year but another title, and the cited title
belongs to a work with another DOI and none of these authors. If a cited author
also wrote the titled work, the DOI is simply wrong and the title error stays. It is a warning, both
works are named, and only the printed article can settle it.

## Optional sources

Off by default. Turn them on with `--extra-sources europe_pmc,open_library`, in
the research form, or in Settings > General.

| Source | Holds | Terms and limits |
|---|---|---|
| Europe PMC | Life-science articles, preprints, some books | No key. EMBL-EBI terms of use: attribution, no overloading. RefChecker sends at most 2 requests a second. |
| Open Library | Books | No key. 1 request a second without contact details, not for bulk use. RefChecker asks about books only, at most 100 times an hour; after that the answer is `skipped(hourly_budget)`. |

Not included:

- **CiNii Research**: its API requires a registered application id
  (https://support.nii.ac.jp/en/cir/r_opensearch).
- **J-STAGE**: its API terms require an approved application for commercial use
  and do not allow keeping its data on a server for 24 hours or more, which an
  export does (https://www.jstage.jst.go.jp/static/pages/WebAPI/-char/ja).

An answer without a result list, such as an error message sent with HTTP 200,
counts as a failed source, never as "not found". Open Library matches on the
title and a whole surname, and compares all authors.

## Results from Seen References

A stored result is reused only for a citation with the same title, authors,
venue and year. The same DOI cited with another title is checked again.

## DOI lookups

Many cited DOIs are fetched from Crossref 20 at a time before a list is
checked. A DOI missing from the answer is looked up alone, so results do not
depend on this. When a service rejects a batch, the batch is halved until the
malformed DOI stands alone; on a rate limit it is not split. A DOI is cut at a
space or an unbalanced bracket (`10.5555/abc[published`), and brackets in pairs
are kept. A DOI with a comma or a vertical bar, which separate the values of a
batch, is looked up alone. Without a contact e-mail, one Crossref request runs at a time.
