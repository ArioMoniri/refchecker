"""Deterministic (no-LLM) plain-text reference list parsing.

Small inline fixtures, one per reference-list style the heuristic parser
supports.  No network access.
"""

import unicodedata

import pytest

from refchecker.utils.plaintext_reference_parser import (
    EXTRACTION_METHOD,
    dehyphenate_line_breaks,
    looks_like_author_list,
    normalize_pdf_text,
    parse_plaintext_references,
    parse_reference_text,
    plaintext_quality,
    split_author_names,
    split_reference_entries,
)


# --------------------------------------------------------------------------
# single-reference layouts
# --------------------------------------------------------------------------

def test_plain_numbered_sentence_layout():
    ref = parse_reference_text(
        '[12] Kaiming He, Xiangyu Zhang, Shaoqing Ren, and Jian Sun. Deep residual learning for '
        'image recognition. In Proceedings of the IEEE Conference on Computer Vision and Pattern '
        'Recognition, pages 770-778, 2016.'
    )
    assert ref['label'] == '12'
    assert ref['authors'] == ['Kaiming He', 'Xiangyu Zhang', 'Shaoqing Ren', 'Jian Sun']
    assert ref['title'] == 'Deep residual learning for image recognition'
    assert ref['year'] == 2016
    assert 'Computer Vision and Pattern Recognition' in ref['venue']


def test_initials_inside_given_first_author_list_do_not_end_the_list():
    ref = parse_reference_text(
        'Eric H. Huang, R. Socher, C. D. Manning and Andrew Y. Ng. Improving Word Representations '
        'via Global Context and Multiple Word Prototypes. In: Proc. Association for Computational '
        'Linguistics, 2012.'
    )
    assert ref['authors'] == ['Eric H. Huang', 'R. Socher', 'C. D. Manning', 'Andrew Y. Ng']
    assert ref['title'] == 'Improving Word Representations via Global Context and Multiple Word Prototypes'
    assert ref['year'] == 2012


def test_dotted_multi_initials_stay_with_their_surname():
    ref = parse_reference_text(
        'G. Zweig, C.J.C. Burges. The Microsoft Research Sentence Completion Challenge, '
        'Microsoft Research Technical Report MSR-TR-2011-129, 2011.'
    )
    assert ref['authors'] == ['G. Zweig', 'C.J.C. Burges']
    assert ref['title'].startswith('The Microsoft Research Sentence Completion Challenge')


def test_acl_year_after_authors_layout():
    ref = parse_reference_text(
        'Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. 2019. BERT: Pre-training '
        'of deep bidirectional transformers for language understanding. In Proceedings of NAACL-HLT, '
        'pages 4171-4186.'
    )
    assert ref['layout'] == 'year-after-authors'
    assert ref['authors'][0] == 'Jacob Devlin'
    assert len(ref['authors']) == 4
    assert ref['title'] == 'BERT: Pre-training of deep bidirectional transformers for language understanding'
    assert ref['year'] == 2019
    assert 'NAACL' in ref['venue']


def test_surname_first_initials_layout_with_year_suffix():
    ref = parse_reference_text(
        'Radford, A., Kim, J. W., and Sutskever, I. Learning transferable visual models from natural '
        'language supervision. arXiv preprint arXiv:2103.00020, 2021a.'
    )
    assert ref['authors'] == ['A. Radford', 'J. W. Kim', 'I. Sutskever']
    assert ref['title'] == 'Learning transferable visual models from natural language supervision'
    assert ref['year'] == 2021
    assert ref['arxiv_id'] == '2103.00020'


def test_ieee_quoted_title_layout():
    ref = parse_reference_text(
        '[2] R. Girshick, “Fast R-CNN,” in IEEE International Conference on Computer '
        'Vision (ICCV), 2015.'
    )
    assert ref['layout'] == 'quoted-title'
    assert ref['authors'] == ['R. Girshick']
    assert ref['title'] == 'Fast R-CNN'
    assert ref['year'] == 2015
    assert 'ICCV' in ref['venue']


def test_physics_comma_layout():
    ref = parse_reference_text(
        'D. Wecker, M. B. Hastings, N. Wiebe, B. K. Clark, C. Nayak, and M. Troyer, Solving strongly '
        'correlated electron models on a quantum computer, Phys. Rev. A 92, 062310 (2015), '
        'arXiv:1506.05135.'
    )
    assert ref['layout'] == 'comma'
    assert ref['authors'] == [
        'D. Wecker', 'M. B. Hastings', 'N. Wiebe', 'B. K. Clark', 'C. Nayak', 'M. Troyer',
    ]
    assert ref['title'] == 'Solving strongly correlated electron models on a quantum computer'
    assert ref['year'] == 2015
    assert ref['arxiv_id'] == '1506.05135'


def test_title_venue_split_on_in_colon():
    ref = parse_reference_text(
        'T. Mikolov, A. Deoras, S. Kombrink, L. Burget, J. Cernocky. Empirical Evaluation and '
        'Combination of Advanced Language Modeling Techniques, In: Proceedings of Interspeech, 2011.'
    )
    assert ref['title'] == 'Empirical Evaluation and Combination of Advanced Language Modeling Techniques'
    assert ref['venue'] == 'Proceedings of Interspeech'


def test_et_al_and_doi_and_url_identifiers():
    ref = parse_reference_text(
        'John Jumper et al. Highly accurate protein structure prediction with AlphaFold. Nature, '
        '596:583-589, 2021. doi:10.1038/s41586-021-03819-2.'
    )
    assert ref['authors'] == ['John Jumper', 'et al']
    assert ref['title'] == 'Highly accurate protein structure prediction with AlphaFold'
    assert ref['doi'] == '10.1038/s41586-021-03819-2'
    assert ref['year'] == 2021


def test_every_reference_is_marked_low_confidence():
    ref = parse_reference_text('A. Author. Some title of a paper. Some Venue, 2020.')
    assert ref['extraction_confidence'] == 'low'
    assert ref['extraction_method'] == EXTRACTION_METHOD == 'plaintext-heuristic'


# --------------------------------------------------------------------------
# text normalisation
# --------------------------------------------------------------------------

def test_dehyphenation_joins_line_broken_words_but_keeps_compounds():
    assert dehyphenate_line_breaks('convolu-\ntional networks') == 'convolutional networks'
    assert 'self-attention' in dehyphenate_line_breaks('self-\nattention layers')


def test_pdf_ligatures_and_spacing_accents_are_normalised():
    assert normalize_pdf_text('eﬃcient ﬁne-tuning') == 'efficient fine-tuning'
    # pdf text extraction emits the accent before the letter it belongs to
    assert unicodedata.normalize('NFC', normalize_pdf_text('Sch¨olkopf')) == 'Schölkopf'


@pytest.mark.parametrize('text,expected', [
    ('Y. LeCun, Y. Bengio, and G. Hinton', ['Y. LeCun', 'Y. Bengio', 'G. Hinton']),
    ('Vaswani, A., Shazeer, N., and Parmar, N.', ['A. Vaswani', 'N. Shazeer', 'N. Parmar']),
    ('Smith, John; Doe, Jane', ['John Smith', 'Jane Doe']),
    ('Aäron van den Oord and Oriol Vinyals', ['Aäron van den Oord', 'Oriol Vinyals']),
])
def test_split_author_names(text, expected):
    assert split_author_names(text) == expected


def test_looks_like_author_list_rejects_titles():
    assert looks_like_author_list('Ashish Vaswani, Noam Shazeer, and Niki Parmar')
    assert not looks_like_author_list('Attention is all you need')
    assert not looks_like_author_list('Deep residual learning for image recognition')


# --------------------------------------------------------------------------
# reference-list splitting
# --------------------------------------------------------------------------

NUMBERED_LIST = """References
[1] Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton. Layer normalization. arXiv preprint
arXiv:1607.06450, 2016.
[2] Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio. Neural machine translation by jointly
learning to align and translate. CoRR, abs/1409.0473, 2014.
[3] Denny Britz, Anna Goldie, Minh-Thang Luong, and Quoc V. Le. Massive exploration of neural
machine translation architectures. CoRR, abs/1703.03906, 2017.
"""

ALPHA_LABEL_LIST = """[Bro+16] G. Brockman, V. Cheung, L. Pettersson, J. Schneider, J. Schulman, J. Tang, and W. Zaremba.
“OpenAI Gym”. In: arXiv preprint arXiv:1606.01540 (2016).
[KB14] D. Kingma and J. Ba. “Adam: A method for stochastic optimization”. In: arXiv preprint
arXiv:1412.6980 (2014).
[Sch+15a] J. Schulman, S. Levine, P. Moritz, M. I. Jordan, and P. Abbeel. “Trust region policy
optimization”. In: CoRR, abs/1502.05477 (2015).
"""

AUTHOR_YEAR_LIST = """References
Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E. Hinton. 2016. Layer normalization. arXiv preprint
arXiv:1607.06450.
Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. 2019. BERT: Pre-training of deep
bidirectional transformers for language understanding. In Proceedings of NAACL-HLT.
Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Lukasz
Kaiser, and Illia Polosukhin. 2017. Attention is all you need. In Advances in Neural Information
Processing Systems, pages 6000-6010.
"""

DOT_NUMBERED_LIST = """1. LeCun, Y., Bengio, Y., and Hinton, G. Deep learning. Nature, 521:436-444, 2015.
2. Krizhevsky, A., Sutskever, I., and Hinton, G. E. ImageNet classification with deep convolutional
neural networks. In Advances in Neural Information Processing Systems, 2012.
3. Kingma, D. P. and Ba, J. Adam: A method for stochastic optimization. arXiv preprint
arXiv:1412.6980, 2014.
"""


def test_numbered_bracket_list():
    entries, style = split_reference_entries(NUMBERED_LIST)
    assert style == 'numeric-bracket'
    assert len(entries) == 3
    refs = parse_plaintext_references(NUMBERED_LIST)
    assert [r['title'] for r in refs] == [
        'Layer normalization',
        'Neural machine translation by jointly learning to align and translate',
        'Massive exploration of neural machine translation architectures',
    ]
    assert [r['year'] for r in refs] == [2016, 2014, 2017]
    assert refs[0]['arxiv_id'] == '1607.06450'
    assert refs[2]['authors'][-1] == 'Quoc V. Le'
    assert all(r['extraction_confidence'] == 'low' for r in refs)
    assert all(r['list_style'] == 'numeric-bracket' for r in refs)


def test_alpha_label_list_with_quoted_titles():
    entries, style = split_reference_entries(ALPHA_LABEL_LIST)
    assert style == 'alpha-bracket'
    assert len(entries) == 3
    refs = parse_plaintext_references(ALPHA_LABEL_LIST)
    assert [r['title'] for r in refs] == [
        'OpenAI Gym',
        'Adam: A method for stochastic optimization',
        'Trust region policy optimization',
    ]
    assert refs[1]['authors'] == ['D. Kingma', 'J. Ba']
    assert refs[2]['year'] == 2015


def test_author_year_list_without_labels():
    entries, style = split_reference_entries(AUTHOR_YEAR_LIST)
    assert style == 'author-year'
    assert len(entries) == 3
    refs = parse_plaintext_references(AUTHOR_YEAR_LIST)
    assert [r['title'] for r in refs] == [
        'Layer normalization',
        'BERT: Pre-training of deep bidirectional transformers for language understanding',
        'Attention is all you need',
    ]
    assert len(refs[2]['authors']) == 8
    assert refs[2]['authors'][-1] == 'Illia Polosukhin'


def test_dot_numbered_list():
    entries, style = split_reference_entries(DOT_NUMBERED_LIST)
    assert style == 'numeric-dot'
    refs = parse_plaintext_references(DOT_NUMBERED_LIST)
    assert [r['title'] for r in refs] == [
        'Deep learning',
        'ImageNet classification with deep convolutional neural networks',
        'Adam: A method for stochastic optimization',
    ]
    assert refs[0]['authors'] == ['Y. LeCun', 'Y. Bengio', 'G. Hinton']


def test_prose_is_not_mistaken_for_references():
    prose = (
        'This file has prose only.\n'
        'Nothing here resembles a reference list at all, just words.\n'
    )
    assert parse_plaintext_references(prose) == []


def test_quality_score_reflects_usable_title_and_authors():
    refs = parse_plaintext_references(NUMBERED_LIST)
    assert plaintext_quality(refs) == 1.0
    assert plaintext_quality([]) == 0.0
    broken = [dict(refs[0], title='', authors=[])] + refs[1:]
    assert plaintext_quality(broken) < 1.0


_ENTRY_A = 'Alder B. Outcomes of imaginary shunts in a cohort. J Example Radiol. 2015;10(2):100-5.'
_ENTRY_B = 'Roe J. Imaginary shunts revisited. J Example Stud. 2014;1:2.'
_ENTRY_C = 'Doe J. More imaginary shunts. J Example Stud. 2013;3:4.'


@pytest.mark.parametrize('text,count', [
    (f'1. {_ENTRY_A}\n2. {_ENTRY_B}', 2), (f'1) {_ENTRY_A}\n2) {_ENTRY_B}', 2), (f'(1) {_ENTRY_A}\n(2) {_ENTRY_B}', 2),
    (f'7. {_ENTRY_A}\n8. {_ENTRY_B}', 2), (f'7) {_ENTRY_A}\n8) {_ENTRY_B}\n9) {_ENTRY_C}', 3),
    (f'1) {_ENTRY_A}\n2) {_ENTRY_B}\n3) {_ENTRY_C}', 3),
    ('1. Data on file, Example Medical.\n2. Example Agency guideline.', 2),
    # one citation with a wrapped line that starts with a number
    ('1. Alder B, Birch C. Outcomes of imaginary shunts, phase\n2. A trial in a fictional cohort. J Example Radiol. 2015;10:1.', 1),
    ('12. Alder B, Birch C. Outcomes of imaginary shunts, phase\n13. A trial in a cohort. J Example Radiol. 2015;10:1.', 1),
    (f'7. {_ENTRY_A}\n2. Imaginary data', 1),
])
def test_short_numbered_lists(text, count):
    entries, _style = split_reference_entries(text)
    assert len(entries) == count
    assert len(parse_plaintext_references(text)) <= count


def test_labels_with_a_bracket_are_not_part_of_the_reference():
    refs = parse_plaintext_references(f'1) {_ENTRY_A}\n2) {_ENTRY_B}')
    assert [ref['title'] for ref in refs] == ['Outcomes of imaginary shunts in a cohort', 'Imaginary shunts revisited']
    assert [ref['bibitem_label'] for ref in refs] == ['1', '2']
