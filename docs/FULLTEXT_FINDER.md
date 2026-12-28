# Full-text finder

Finds an open-access copy of a paper, downloads it with its supplementary files, and records what every source answered. The command line, bulk runs and the web UI ("Full text & datasets" in the sidebar) use the same code in `src/refchecker/retrieval`.

## Use

```bash
# one paper
academic-refchecker --find-full-text --paper "10.5555/example.2021.001" --fulltext-output found

# a list: one identifier per line, or a .csv/.tsv with an identifier column
academic-refchecker --find-full-text --paper-list papers.txt --fulltext-output found
```

Accepted input: DOI, PMID, PMCID, arXiv ID, OpenAlex ID, their web addresses, or a local PDF, XML, XLSX or CSV file. Several prefixed identifiers of one paper can stand on one line (`doi:... pmid:...`); if they belong to different works the paper is stopped and the conflict is shown.

A title is written as `title | first author | year`. It is matched only when one work has the same title and the same first author or year. A title alone gives candidates to choose from, not a download.

| Option | Meaning |
|---|---|
| `--fulltext-output DIR` | Folder for the results (default `./fulltext`) |
| `--no-supplements` | List supplementary files but do not fetch them |
| `--contact-email` | Contact address for Unpaywall, Crossref, OpenAlex and NCBI. Unpaywall is skipped without one |
| `--ncbi-api-key` | Higher rate limit at NCBI |
| `--cache DIR` | Keep answers for seven days. Failures are never kept |

In the web UI, "Use this paper" and "Try again" repeat one paper and leave the other results in place. After a choice the other candidates stay under "Choose another paper". Earlier searches can be opened again. Two files of the same name in one list are kept apart. A file or answer that cannot be read is reported for its paper, and the list goes on.

In the web UI the contact address is asked for each search and is not stored.

## Order of sources

1. A file you supply
2. An open-access link RefChecker already holds for the reference
3. arXiv
4. PubMed Central open-data set: XML, then PDF
5. Europe PMC
6. Unpaywall
7. OpenAlex open-access locations
8. bioRxiv and medRxiv
9. The publisher's PDF link, only when another source states that the article is open access

The first usable copy wins. Later sources are listed as skipped.

## What is written

```
found/manifest.json      every paper: status, steps, files, licence, version, SHA-256, limits
found/manifest.csv       one line per paper
found/papers/0001_.../   main file, supplements, fulltext.txt
```

Statuses:

| Status | Meaning |
|---|---|
| `found` | A copy was downloaded, read and checked against the request |
| `not_found` | Every source that was asked gave a real answer, and none had an open copy. The message says when no source knows the identifier at all |
| `could_not_check` | At least one source refused, timed out or was rate limited. An open copy may exist |
| `needs_confirmation` | Candidates for a title; nothing was downloaded |
| `identifier_conflict` | The identifiers given belong to different works |

Each file records whether it is the published version, an accepted manuscript or a preprint, when the source says so. A preprint fetched for a journal DOI is labelled, because its values may differ from the published article.

## Checks on every download

- Only `http` and `https` on web ports (80, 443, 8080, 8443), and only public addresses. The host is checked before the first request, after each redirect and, without a proxy, again on the address the connection opens. When an HTTP proxy is configured, the proxy opens the connection and that last check is not possible.
- Size limits: PDF 60 MB, XML 30 MB, one supplement 50 MB, one paper 200 MB. Time limit: 180 seconds of work per paper, without the pauses that rate limits require.
- The tool names itself in its requests. A login, payment, refusal or bot check is reported after one attempt. Only rate limits, server errors and timeouts are tried again.
- The type is read from the content, so a login page served as a PDF is not accepted.
- The title or an identifier must be in the document. A longer DOI that begins like the one asked for is another work. In article XML every identifier that can be compared must agree. When the first page prints another DOI too, the title decides and the paper gets a warning; a comment, reply, correction or retraction notice with the title in its heading is refused. When nothing can be compared, the file says `identity_check: not_possible`.

## Limits

- Open access only. Paywalls, logins and bot checks are not bypassed.
- "No open copy found" is about the sources tried. It does not mean that no open copy exists.
- No text recognition for scans. Pages without a text layer are named.
- Free to read is not an open licence. The licence is shown as the source reports it, or as not stated; it is never inferred.
- "No notice seen in the sources queried" does not mean that an article was not corrected or retracted.
- PDF page numbers count the pages of the file, not the printed numbers. XML has sections and no pages.
- Tables in PDFs are recognised only when they have ruled lines. Other tables stay plain text.
- Supplements are read when the article XML lists them. XLSX, CSV, TSV and PDF are read; other types are listed with the reason.
- Without PyMuPDF, PDFs are read as plain text, without tables or superscripts.
