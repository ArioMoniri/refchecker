"""Version stamp for the reference-checking logic.

The WebUI caches whole verification results in the ``verified_reference_identity``
table and replays them for any reference it has seen before. That cache is keyed
purely on the reference's *identity* (DOI / arXiv ID / title+year), so it has no
way to notice that the code which produced the stored verdict has since been
fixed. The practical effect is that a bug fix never reaches a reference anyone
has already checked — the stale verdict is replayed forever, and even the
"Re-verify" button replays it.

Bumping this constant invalidates every cached verdict produced by older logic.
Entries are not deleted (the Seen References library keeps showing them); they
simply stop being used to short-circuit verification, so the next check
re-verifies the reference and overwrites the row with a current result.

**Bump this whenever a change alters the verdict, errors, warnings or severity
that checking can produce for an unchanged reference.** Do not bump it for
presentation-only changes, performance work, or new fields that don't affect
existing verdicts — the cache saves a great deal of network and LLM traffic, so
invalidate it deliberately rather than routinely.

History:
    1 - implicit; every result written before the stamp existed.
    2 - missing venue downgraded from error to warning; author lists that
        differ only in order accepted; citation tail no longer stored as the
        venue; a blocked URL no longer reported as a content mismatch.
    3 - post-parse field fixups now run on the WebUI path too. They were only
        ever applied by the CLI/bulk wrapper, so WebUI verdicts were produced
        against uncorrected venue/title/author fields.
    4 - the cached-verification (fuzzy Seen-Refs hit) path now compares titles
        with the shared scorer and the shared acceptance threshold instead of a
        private token-Jaccard with its own cut-offs, so a reference is judged
        the same whether it was verified fresh or replayed from cache.
    5 - USENIX Security references can be verified against official proceedings,
        including when bibliographic APIs return incomplete metadata.
    6 - DOI citations prefer publication metadata over merged preprint records;
        explicit ArXiv citations retain their preprint venue and DOI.
    7 - Cached verdicts cannot replace a newly cited year; preprints and
        publications are not treated as inconsistent versions in Seen Refs.
    8 - Publication DOIs retain their metadata when an arXiv URL supplies
        an accessible copy, including during ArXiv post-verification checks.
    9 - Bare numeric BibTeX years are preserved so incorrect cited years
        cannot disappear or be replaced by an inferred preprint year.
   10 - Severity policy and matching fixes: a future cited year and a
        different journal or conference of the same kind are errors; a +/-1
        year difference is accepted from every source; untitled structured
        references are verified by their DOI alone (no title error, no
        metadata search); surnames with particles ('von Rossum') match.
        Also: journal abbreviations match their full names regardless of
        word order, place qualifiers, trademark symbols and run-together
        words, while a name that adds a word ('Ann Surg Oncol', 'JAMA
        Surg') is a different venue; a bare multi-word, accented or
        hyphenated surname ('Ruiz Santiago', 'Luscher', 'Makuuchi')
        matches the full name; a candidate whose title is below the
        similarity threshold and whose first author and venue both differ
        is rejected as another work; spelling-only title errors are marked
        minor.
   11 - PubMed (NCBI E-utilities) is a verification source, so references
        that no other index holds (MEDLINE-only articles, works without a
        DOI) can now verify; failed DataCite, DBLP, ACL Anthology, report
        index and proceedings lookups are reported as failures rather than
        as "no match", so they no longer count as negative evidence.
   12 - Semantic Scholar calls share one process-wide pace and are retried
        on 429, 5xx and timeouts (Retry-After or exponential back-off), so
        a lookup that used to fail under rate limiting now gets a real
        answer; only exhausted retries are failed(...). DBLP answers that
        are not JSON (e.g. a bot-check page) are failed(non_json_response),
        and clearly non-computing references are not_applicable for DBLP.
   13 - A Semantic Scholar 429 pause holds back Semantic Scholar only. While
        it lasts (and right after a 429), a lookup asks Crossref, OpenAlex,
        arXiv and the other sources first and records Semantic Scholar as
        skipped(rate_limit_pause) when one of them verifies the reference;
        otherwise Semantic Scholar is asked again and waited for as before.
        So during a pause a reference that Semantic Scholar and another
        source both hold can be decided by the other source's record, whose
        metadata (venue, year, authors) may give different warnings or
        errors than Semantic Scholar's would have.
   14 - Venue names are also compared through NLM's journal catalogue
        (J_Medline, about 38,000 journals): a cited title, MEDLINE or ISO
        abbreviation that names the same catalogue journal as the record's
        venue is no longer a venue mismatch ('BMJ' / 'BMJ (Clinical research
        ed.)', 'Lancet' / 'The Lancet'), and the same check keeps such a
        candidate from being rejected as another work.
   15 - Citation strings: Vancouver author lists, quoted words and journals
        are no longer taken as the title, and a string without a title gives
        none (such a reference without an identifier is not searched for).
        A title the parse got wrong is read from the record of the cited DOI
        when the citation text contains it with a listed author and the year
        (no title error, a note instead; words that differ are a title
        warning). A title that was read correctly is never replaced. Personal
        communications, unpublished data, data on file and approval letters
        are not searched for, unless a title in a journal is cited. An
        unmatched citation with a translated title can match by first author,
        journal, year, volume and first page. In a deposited reference list, a
        DOI and a title that belong to two works by different authors give the
        warning possible_deposit_merge instead of a title error. A DOI is cut
        at an unbalanced bracket or a space before it is looked up.
   16 - Hallucination check: a model without web search no longer calls a
        reference LIKELY fabricated only because no database holds it, the
        last VERDICT line counts, a sentence that merely contains "likely" is
        not a verdict, and Azure OpenAI searches the web. The same holds for a
        model that has a search but did not use it.
   17 - A group author ("ARDSNet") against a list of persons gives a note, no
        author error. A non-Latin citation left in one piece is unverified
        with that reason. An unanswered page or DOI lookup is named. Words in
        a model's explanation never raise its verdict to LIKELY.
   18 - A record by the cited authors under another title is no longer the cited
        work (it used to be verified with a title error), unless a DOI, PMID
        or arXiv id, or volume and first page, agree. The reference is
        unverified, the source's answer is negative, and a note names the
        record. A Semantic Scholar record found by its DOI is compared by
        title as well. In a list, a reference without a DOI whose title,
        authors, journal, year, volume and first page all agree with PubMed's
        record is verified by it, and the other sources are skipped.
   19 - A DOI or PMID whose record has neither the cited title nor a cited
        author is no match. The work is searched for by its text, and the
        identifier is reported as belonging to a different work. A record
        found by PMID is compared by title as well.
   20 - For that rule authors are compared by name and initials: one common
        surname no longer keeps the record. A title of up to three content
        words is no match when the authors are other persons and the journal
        is another one.
"""

VERIFICATION_LOGIC_VERSION = 20

__all__ = ["VERIFICATION_LOGIC_VERSION"]
