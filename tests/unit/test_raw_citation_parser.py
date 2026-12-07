"""No-LLM parsing of single raw citation strings (CSV datasets, JATS/Crossref
unstructured citations, pasted text).

Every path - ``parse_citation_string`` itself, ``checker.parse_references``
(CLI / WebUI / bulk all call it), ``checker._parse_references_regex``, the bulk
deterministic helper and ``bibliography_utils.parse_references`` - must give
the same fields for the same string.  No network access.
"""
import pytest

from refchecker.utils.plaintext_reference_parser import parse_citation_string, parse_citation_strings


@pytest.fixture(scope='module')
def checker():
    from refchecker.core.refchecker import ArxivReferenceChecker
    return ArxivReferenceChecker(enable_parallel=False)


def _fields(ref):
    return {k: ref.get(k) for k in ('title', 'authors', 'year', 'venue')}


def _all_paths(checker, text):
    """Parse ``text`` through every entry point and return one result per path."""
    from refchecker.core.bulk_pipeline import _parse_references_deterministic
    from refchecker.utils.bibliography_utils import parse_references as utils_parse_references

    results = {'shared': [parse_citation_string(text)]}
    checker.fatal_error = False
    results['parse_references'] = checker.parse_references(text)
    assert checker.fatal_error is False
    results['regex'] = checker._parse_references_regex(text)
    results['bulk'] = _parse_references_deterministic(checker, text)
    results['bibliography_utils'] = utils_parse_references(text)
    return results


# ---------------------------------------------------------------------------
# reported failures (CiteAudit / benchmark false positives)
# ---------------------------------------------------------------------------

def test_venue_is_not_taken_as_title_on_every_path(checker):
    text = 'Stephen Boyd and Lieven Vandenberghe. Convex optimization. Cambridge university press, 2004.'
    for path, refs in _all_paths(checker, text).items():
        assert len(refs) == 1, path
        assert _fields(refs[0]) == {
            'title': 'Convex optimization',
            'authors': ['Stephen Boyd', 'Lieven Vandenberghe'],
            'year': 2004,
            'venue': 'Cambridge university press',
        }, path
        assert refs[0]['extraction_confidence'] == 'low', path


def test_given_surname_authors_are_not_merged_into_swapped_pairs(checker):
    text = ('Shen Gao, Yuntao Wen, Minghang Zhu, Jianing Wei, Yuhan Cheng, Qunzi Zhang, and Shuo Shang. '
            'Simple yet effective: An information-theoretic approach to multi-llm uncertainty quantification. '
            'arXiv preprint arXiv:2507.07236, 2025.')
    expected = ['Shen Gao', 'Yuntao Wen', 'Minghang Zhu', 'Jianing Wei', 'Yuhan Cheng', 'Qunzi Zhang', 'Shuo Shang']
    for path, refs in _all_paths(checker, text).items():
        assert refs[0]['authors'] == expected, path
        assert refs[0]['arxiv_id'] == '2507.07236', path


def test_volume_and_pages_stay_out_of_the_title(checker):
    text = ('Keith Beven and Jim Freer. Equifinality, data assimilation, and uncertainty estimation in '
            'mechanistic modelling of complex environmental systems. Journal of Hydrology, 384(3-4):177–186, 2010.')
    for path, refs in _all_paths(checker, text).items():
        ref = refs[0]
        assert ref['title'].startswith('Equifinality, data assimilation'), path
        assert ref['title'].endswith('complex environmental systems'), path
        assert ref['venue'] == 'Journal of Hydrology', path
        assert ref['year'] == 2010, path


def test_url_reference_keeps_its_author_and_title(checker):
    text = 'OpenAI. GPT-4 technical report. https://cdn.openai.com/papers/gpt-4.pdf, 2023.'
    for path, refs in _all_paths(checker, text).items():
        ref = refs[0]
        assert ref['authors'] == ['OpenAI'], path
        assert ref['title'] == 'GPT-4 technical report', path
        assert ref['url'] == 'https://cdn.openai.com/papers/gpt-4.pdf', path
        assert 'URL Reference' not in ref['authors']


def test_organisation_author_with_url_and_no_placeholders():
    ref = parse_citation_string(
        'The Guardian. Anthropic agrees to pay 1.5 billion to settle author class action over AI training. '
        'https://www.theguardian.com/technology/2025/sep/05/anthropic-settlement-ai-book-lawsuit, 2025.')
    assert ref['authors'] == ['The Guardian']
    assert ref['title'] == 'Anthropic agrees to pay 1.5 billion to settle author class action over AI training'
    assert ref['year'] == 2025


def test_title_glued_to_a_url_is_cut_at_the_url():
    ref = parse_citation_string(
        'Agrawal, L. A., Tan, S., & Khattab, O. (2025). GEPA: Reflective Prompt Evolution Can Outperform '
        'Reinforcement Learning https://arxiv.org/abs/2507.19457')
    assert ref['title'] == 'GEPA: Reflective Prompt Evolution Can Outperform Reinforcement Learning'
    assert ref['arxiv_id'] == '2507.19457'


def test_in_arxiv_preprint_is_not_the_title(checker):
    text = ('Yuntao Bai, Saurav Kadavath, Sandipan Kundu, and et al. Constitutional ai: Harmlessness from ai '
            'feedback. In arXiv preprint arXiv:2212.08073, 2022.')
    for path, refs in _all_paths(checker, text).items():
        ref = refs[0]
        assert ref['title'] == 'Constitutional ai: Harmlessness from ai feedback', path
        assert ref['authors'] == ['Yuntao Bai', 'Saurav Kadavath', 'Sandipan Kundu', 'et al'], path


def test_unnumbered_title_only_string_is_parsed_without_fatal_error(checker):
    text = 'Chain-of-thought prompting elicits reasoning in large language models. arXiv preprint arXiv:2201.11903, 2022.'
    checker.fatal_error = False
    refs = checker.parse_references(text)
    assert checker.fatal_error is False
    assert len(refs) == 1
    assert refs[0]['title'] == 'Chain-of-thought prompting elicits reasoning in large language models'
    assert refs[0]['authors'] == []  # never invented
    assert refs[0]['year'] == 2022


def test_prose_is_still_not_a_reference():
    assert parse_citation_string('Just a paragraph of prose. No reference list here.') is None


def test_bibliography_utils_regex_strategy_imports_and_parses():
    from refchecker.utils.bibliography_utils import _parse_references_regex
    refs = _parse_references_regex(
        '[1] Stephen Boyd and Lieven Vandenberghe. Convex optimization. Cambridge university press, 2004.\n'
        '[2] Jason Wei and Xuezhi Wang. Chain of thought prompting. In NeurIPS, 2022.')
    assert [r['label'] for r in refs] == ['[1]', '[2]']
    assert [r['title'] for r in refs] == ['Convex optimization', 'Chain of thought prompting']
    assert refs[1]['venue'] == 'NeurIPS'


def test_parse_authors_with_initials_drops_the_conjunction():
    from refchecker.utils.text_utils import parse_authors_with_initials
    assert parse_authors_with_initials('A. Smith, B. Jones, and C. Brown') == ['A. Smith', 'B. Jones', 'C. Brown']
    assert parse_authors_with_initials('Smith, J., Jones, K. and Brown, L.') == ['Smith, J.', 'Jones, K.', 'Brown, L.']
    assert parse_authors_with_initials('Smith, J. & Brown, L.') == ['Smith, J.', 'Brown, L.']
    # full given names, surname first: still merged
    assert parse_authors_with_initials('Deng, Li, Li, Jinyu, Huang, Jui-Ting') == ['Li Deng', 'Jinyu Li', 'Jui-Ting Huang']
    # complete names: never swapped into pairs
    assert parse_authors_with_initials(
        'Shen Gao, Yuntao Wen, Minghang Zhu, Jianing Wei, Yuhan Cheng, Qunzi Zhang'
    ) == ['Shen Gao', 'Yuntao Wen', 'Minghang Zhu', 'Jianing Wei', 'Yuhan Cheng', 'Qunzi Zhang']


def test_surname_given_detection_rejects_two_full_names(checker):
    from refchecker.utils.bibliography_utils import _is_bibtex_surname_given_format
    assert checker._is_bibtex_surname_given_format('Shen Gao', 'Yuntao Wen') is False
    assert _is_bibtex_surname_given_format('Shen Gao', 'Yuntao Wen') is False
    assert checker._is_bibtex_surname_given_format('Gao', 'Shen') is True
    assert checker._clean_llm_author_text('Shen Gao, Yuntao Wen*Minghang Zhu') == ['Shen Gao', 'Yuntao Wen', 'Minghang Zhu']


# ---------------------------------------------------------------------------
# citation styles
# ---------------------------------------------------------------------------

STYLE_CASES = [
    # ACM / NeurIPS
    ('Ashish Vaswani, Noam Shazeer, and Niki Parmar. Attention is all you need. In Advances in Neural '
     'Information Processing Systems, 2017.',
     'Attention is all you need', 'vaswani', 2017, 'Advances in Neural Information Processing Systems'),
    # ACL / ACM author-year
    ('Tianqi Chen and Carlos Guestrin. 2016. XGBoost: A Scalable Tree Boosting System. In KDD. 785--794.',
     'XGBoost: A Scalable Tree Boosting System', 'chen', 2016, 'KDD'),
    # IEEE
    ('K. He, X. Zhang, S. Ren, and J. Sun, "Deep residual learning for image recognition," in Proc. CVPR, 2016, '
     'pp. 770-778.',
     'Deep residual learning for image recognition', 'he', 2016, 'Proc. CVPR'),
    # APA
    ('Smith, J. A., Jones, B., & Brown, C. (2019). Learning to rank with deep networks. Journal of Machine '
     'Learning Research, 20(3), 1-25.',
     'Learning to rank with deep networks', 'smith', 2019, 'Journal of Machine Learning Research'),
    # APA with a month in the date
    ('Di Giambattista, C., & Heibi, I. (2025, October). OpenCitations: an open infrastructure enabling Open '
     'Research Information. https://doi.org/10.5281/zenodo.17199853',
     'OpenCitations: an open infrastructure enabling Open Research Information', 'giambattista', 2025, ''),
    # Vancouver / PubMed
    ('Wang Y, Cheng C, Li X. Deep learning for radiology report generation. Eur Radiol. 2014;24(8):1777-84.',
     'Deep learning for radiology report generation', 'wang', 2014, 'Eur Radiol'),
    # Chicago author-date
    ('Smith, John, and Jane Doe. 2019. "Neural networks for protein folding." Nature Methods.',
     'Neural networks for protein folding', 'smith', 2019, 'Nature Methods'),
    # MLA
    ('Smith, John, et al. "Neural networks for protein folding." Nature Methods, 2019.',
     'Neural networks for protein folding', 'smith', 2019, 'Nature Methods'),
    # BibTeX-rendered "Surname, Given and Surname, Given"
    ('An, Yang and Gao, Rui. Generalization Bounds for (Wasserstein) Robust Optimization. NeurIPS, 2021.',
     'Generalization Bounds for (Wasserstein) Robust Optimization', 'an', 2021, 'NeurIPS'),
    # arXiv preprint string
    ('Albert Q Jiang, Alexandre Sablayrolles, and Arthur Mensch, et al. Mixtral of experts. arXiv preprint '
     'arXiv:2401.04088, 2024.',
     'Mixtral of experts', 'jiang', 2024, 'arXiv preprint arXiv:2401.04088'),
    # DOI-bearing journal string
    ('Petr Knoth et al. "CORE: A Global Aggregation Service for Open Access Papers". In: Scientific Data 10.1 '
     '(2023). doi: 10.1038/s41597-023-02208-w.',
     'CORE: A Global Aggregation Service for Open Access Papers', 'knoth', 2023, None),
    # lowercase venue after the title
    ('Jin Su, Chenchen Han, and Fajie Yuan. Saprot: Protein language modeling with structure-aware '
     'vocabulary. bioRxiv, pages 2023-10, 2023.',
     'Saprot: Protein language modeling with structure-aware vocabulary', 'su', 2023, 'bioRxiv'),
    # title starting in lowercase
    ('Linting Xue, Noah Constant, and Colin Raffel. mT5: A massively multilingual pre-trained text-to-text '
     'transformer. In NAACL, 2021.',
     'mT5: A massively multilingual pre-trained text-to-text transformer', 'xue', 2021, 'NAACL'),
]


def _surname(name):
    if ',' in name:
        return name.split(',')[0].strip().lower()
    tokens = name.split()
    if len(tokens) == 2 and tokens[1].isupper() and len(tokens[1]) <= 3:  # Vancouver "Wang Y"
        return tokens[0].lower()
    return tokens[-1].lower()


@pytest.mark.parametrize('text,title,first_surname,year,venue', STYLE_CASES)
def test_citation_styles(checker, text, title, first_surname, year, venue):
    ref = parse_citation_string(text)
    assert ref['title'] == title
    assert _surname(ref['authors'][0]) == first_surname
    assert ref['year'] == year
    if venue is not None:
        assert ref['venue'] == venue
    assert ref['extraction_confidence'] == 'low'
    # the checker path returns exactly the same fields
    checker.fatal_error = False
    via_checker = checker.parse_references(text)
    assert [_fields(r) for r in via_checker] == [_fields(ref)]


def test_doi_is_extracted():
    ref = parse_citation_string(
        'Petr Knoth et al. "CORE: A Global Aggregation Service for Open Access Papers". In: Scientific Data 10.1 '
        '(2023). doi: 10.1038/s41597-023-02208-w.')
    assert ref['doi'] == '10.1038/s41597-023-02208-w'
    assert ref['type'] == 'non-arxiv'


# ---------------------------------------------------------------------------
# Crossref ACM deposits without commas between author names
# ---------------------------------------------------------------------------

def test_commaless_acm_author_list_takes_title_after_year_and_splits_names(checker):
    text = ('James Bergstra Rémi Bardenet Yoshua Bengio and Balázs Kégl. 2011. '
            'Algorithms for Hyper-parameter Optimization. In NIPS. 2546--2554.')
    for path, refs in _all_paths(checker, text).items():
        ref = refs[0]
        assert ref['title'] == 'Algorithms for Hyper-parameter Optimization', path
        assert ref['authors'] == ['James Bergstra', 'Rémi Bardenet', 'Yoshua Bengio', 'Balázs Kégl'], path
        assert ref['year'] == 2011, path
        assert ref['venue'] == 'NIPS', path


def test_commaless_list_with_middle_initials_is_split():
    ref = parse_citation_string('Diederik P Kingma Jimmy Ba and Max Welling. 2015. Adam: A Method. In ICLR.')
    assert ref['authors'] == ['Diederik P Kingma', 'Jimmy Ba', 'Max Welling']


def test_ambiguous_commaless_list_keeps_the_title_but_does_not_guess_names():
    ref = parse_citation_string('Mary Ann Smith John Doe and Bob Lee. 2016. Some Title Here. In KDD.')
    assert ref['title'] == 'Some Title Here'
    # an odd number of tokens cannot be split reliably: kept as written
    assert ref['authors'] == ['Mary Ann Smith John Doe', 'Bob Lee']


def test_commaless_list_already_split_correctly_is_unchanged():
    ref = parse_citation_string('Kevin Jamieson and Ameet Talwalkar. 2016. Non-stochastic best arm '
                                'identification. In AISTATS. 240--248.')
    assert ref['title'] == 'Non-stochastic best arm identification'
    assert ref['authors'] == ['Kevin Jamieson', 'Ameet Talwalkar']
    assert ref['venue'] == 'AISTATS'


# ---------------------------------------------------------------------------
# layout quirks seen in the labelled datasets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,title,authors', [
    ('Yuchen Fan and et al. Shape-aware representation learning for thin topological structures. NeurIPS, 2024.',
     'Shape-aware representation learning for thin topological structures', ['Yuchen Fan', 'et al']),
    ('Ishita et al. Bardhan. Icu length-of-stay prediction with interaction-based explanations. Journal of '
     'Biomedical Informatics, 144:104490, 2024.',
     'Icu length-of-stay prediction with interaction-based explanations', ['Ishita Bardhan', 'et al']),
    ('*Jian Liu and Yiming Wang. Moderated score-based generative model. arXiv preprint arXiv:2401.07299, 2024.',
     'Moderated score-based generative model', ['Jian Liu', 'Yiming Wang']),
    ('"I. H. Kalyoncuoglu, M. O. Sevin, and A. Ince. Critical buckling load prediction of corrugated steel plate '
     'girders using machine learning. Structural Engineering and Mechanics, 2024.',
     'Critical buckling load prediction of corrugated steel plate girders using machine learning',
     ['I. H. Kalyoncuoglu', 'M. O. Sevin', 'A. Ince']),
    ('Richard Socher, Eric H. Huang, and Andrew Y. Ng.Dynamic pooling and unfolding recursive autoencoders for '
     'paraphrase detection. In NeurIPS, 2011.',
     'Dynamic pooling and unfolding recursive autoencoders for paraphrase detection',
     ['Richard Socher', 'Eric H. Huang', 'Andrew Y. Ng']),
    ('Davide Loconte, Xingyu Lin, Claudia d’Amato, and Antonio Vergari. How to turn your knowledge graph '
     'embeddings into generative models. In NeurIPS, 2023.',
     'How to turn your knowledge graph embeddings into generative models',
     ['Davide Loconte', 'Xingyu Lin', 'Claudia d’Amato', 'Antonio Vergari']),
    ('Yi-Hsuan Tsai, Ki hyuk Sohn, and Manmohan Chandraker. Learning to adapt structured output space. '
     'In CVPR, 2018.',
     'Learning to adapt structured output space', ['Yi-Hsuan Tsai', 'Ki hyuk Sohn', 'Manmohan Chandraker']),
    ('An Yang, Baosong Yang, and Binyuan Hui. Qwen2. 5 technical report. arXiv preprint arXiv:2412.15115, 2024.',
     'Qwen2.5 technical report', ['An Yang', 'Baosong Yang', 'Binyuan Hui']),
    ('Anthropic. Introducing the next generation of claude, May 2024.',
     'Introducing the next generation of claude', ['Anthropic']),
])
def test_layout_quirks(text, title, authors):
    ref = parse_citation_string(text)
    assert ref['title'] == title
    assert ref['authors'] == authors


def test_publisher_after_short_title_is_not_an_organisation_author():
    ref = parse_citation_string('Deep Learning. MIT Press, 2016.')
    assert ref['title'] == 'Deep Learning'
    assert ref['authors'] == []


def test_parse_citation_strings_splits_lists_and_keeps_single_strings_whole():
    single = parse_citation_strings('Stephen Boyd and Lieven Vandenberghe. Convex optimization. '
                                    'Cambridge university press, 2004.')
    assert [r['title'] for r in single] == ['Convex optimization']
    numbered = parse_citation_strings('[1] Stephen Boyd and Lieven Vandenberghe. Convex optimization. '
                                      'Cambridge university press, 2004.\n'
                                      '[2] Jason Wei and Xuezhi Wang. Chain of thought prompting. In NeurIPS, 2022.')
    assert [r['title'] for r in numbered] == ['Convex optimization', 'Chain of thought prompting']
    assert [r['bibitem_label'] for r in numbered] == ['1', '2']
