"""Deterministic parsing of compiled LaTeX bibliographies (.bbl content).

One small inline fixture per bibliography style that used to yield zero or
title-less references without an LLM.  No network access.
"""

from refchecker.utils.bbl_parser import (
    count_bibitems,
    is_biblatex_datalist,
    is_compiled_latex_bibliography,
    parse_biblatex_datalist,
    split_bibitems,
)
from refchecker.utils.latex_text import latex_to_text, strip_latex_comments
from refchecker.utils.text_utils import detect_latex_bibliography_format, extract_latex_references


# --------------------------------------------------------------------------
# latex_to_text
# --------------------------------------------------------------------------

def test_latex_to_text_accents_and_letters():
    assert latex_to_text(r"Sch{\"o}lkopf and Bj\"orn") == 'Schölkopf and Björn'
    assert latex_to_text(r"{\L}ukasz Kaiser") == 'Łukasz Kaiser'
    assert latex_to_text(r"\L ukasz") == 'Łukasz'
    assert latex_to_text(r"Ho\v{r}ava and Erd\H{o}s") == 'Hořava and Erdős'
    assert latex_to_text(r"S{\o}ren \AA{}ngstr\"om") == 'Søren Ångström'


def test_latex_to_text_markup_and_symbols():
    assert latex_to_text(r"{\em Neural {GPU}s} learn \textbf{algorithms}") == 'Neural GPUs learn algorithms'
    assert latex_to_text(r"50\% of A \& B, pages 1--10") == '50% of A & B, pages 1–10'
    assert latex_to_text(r"\href{https://example.org/x}{a link}") == 'a link'
    assert latex_to_text(r"Author~Name") == 'Author Name'


def test_strip_latex_comments_keeps_escaped_percent():
    assert strip_latex_comments('text % a comment') == 'text '
    assert strip_latex_comments(r'50\% of cases % comment') == r'50\% of cases '


# --------------------------------------------------------------------------
# \bibitem splitting
# --------------------------------------------------------------------------

NESTED_LABEL_BBL = r"""\begin{thebibliography}{2}
\bibitem[{Devlin et~al.(2019)Devlin, Chang, Lee, and Toutanova}]{devlin2019bert}
Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. 2019.
\newblock {BERT}: Pre-training of deep bidirectional transformers for language understanding.
\newblock In \emph{Proceedings of NAACL-HLT}, pages 4171--4186.

\bibitem [{\citenamefont {Carleo}\ and\ \citenamefont {Troyer}(2017)}]{Carleo2017}
G. Carleo and M. Troyer, Solving the quantum many-body problem with artificial neural networks,
Science 355, 602 (2017).
\end{thebibliography}
"""


def test_split_bibitems_handles_nested_labels_and_spacing():
    items = split_bibitems(NESTED_LABEL_BBL)
    assert [key for _, key, _ in items] == ['devlin2019bert', 'Carleo2017']
    assert items[0][0].startswith('{Devlin et~al.(2019)')
    assert items[0][2].lstrip().startswith('Jacob Devlin')
    assert '\\end{thebibliography}' not in items[1][2]
    assert count_bibitems(NESTED_LABEL_BBL) == 2


def test_detect_format_with_spaced_bibitem_labels():
    text = (
        '\\bibitem [{\\citenamefont {Carleo}(2017)}]{Carleo2017}\n'
        'G. Carleo, Some title, Science 355, 602 (2017).\n'
    )
    info = detect_latex_bibliography_format(text)
    assert info['is_latex'] is True
    assert info['format_type'] == 'thebibliography'


def test_is_compiled_latex_bibliography():
    assert is_compiled_latex_bibliography(NESTED_LABEL_BBL)
    assert is_compiled_latex_bibliography(BIBLATEX_BBL)
    assert not is_compiled_latex_bibliography('@article{a, title={T}, author={A}, year={2020}}')
    assert not is_compiled_latex_bibliography('[1] A. Author. A title. Venue, 2020.')
    assert not is_compiled_latex_bibliography('')


# --------------------------------------------------------------------------
# biblatex / biber datalists
# --------------------------------------------------------------------------

BIBLATEX_BBL = r"""% $ biblatex auxiliary file $
\begingroup
\makeatletter
\refsection{0}
  \datalist[entry]{nty/global//global/global}
    \entry{gu2023mamba}{article}{}
      \name{author}{2}{}{%
        {{hash=aaa}{%
           family={Gu},
           familyi={G\bibinitperiod},
           given={Albert},
           giveni={A\bibinitperiod}}}%
        {{hash=bbb}{%
           family={Dao},
           familyi={D\bibinitperiod},
           given={Tri},
           giveni={T\bibinitperiod}}}%
      }
      \strng{namehash}{ccc}
      \field{labeltitlesource}{title}
      \field{journaltitle}{arXiv preprint arXiv:2312.00752}
      \field{title}{Mamba: Linear-Time Sequence Modeling with Selective State Spaces}
      \field{year}{2023}
      \verb{eprint}
      \verb 2312.00752
      \endverb
    \endentry
    \entry{vaswani2017attention}{inproceedings}{}
      \name{author}{2}{}{%
        {{hash=ddd}{%
           family={Vaswani},
           familyi={V\bibinitperiod},
           given={Ashish},
           giveni={A\bibinitperiod}}}%
        {{hash=eee}{%
           family={Polosukhin},
           familyi={P\bibinitperiod},
           given={Illia},
           giveni={I\bibinitperiod}}}%
      }
      \field{booktitle}{Advances in Neural Information Processing Systems}
      \field{title}{Attention is All you Need}
      \field{year}{2017}
      \verb{doi}
      \verb 10.5555/3295222.3295349
      \endverb
    \endentry
  \enddatalist
\endrefsection
\endgroup
"""


def test_biblatex_datalist_is_parsed_from_structured_fields():
    assert is_biblatex_datalist(BIBLATEX_BBL)
    refs = parse_biblatex_datalist(BIBLATEX_BBL)
    assert len(refs) == 2
    first, second = refs
    assert first['title'] == 'Mamba: Linear-Time Sequence Modeling with Selective State Spaces'
    assert first['authors'] == ['Albert Gu', 'Tri Dao']
    assert first['year'] == 2023
    assert second['title'] == 'Attention is All you Need'
    assert second['authors'] == ['Ashish Vaswani', 'Illia Polosukhin']
    assert second['venue'] == 'Advances in Neural Information Processing Systems'
    assert second['doi'] == '10.5555/3295222.3295349'


def test_extract_latex_references_routes_biblatex_datalists():
    refs = extract_latex_references(BIBLATEX_BBL, None)
    assert [r['title'] for r in refs] == [
        'Mamba: Linear-Time Sequence Modeling with Selective State Spaces',
        'Attention is All you Need',
    ]


# --------------------------------------------------------------------------
# REVTeX (apsrev4-x)
# --------------------------------------------------------------------------

REVTEX_BBL = r"""\begin{thebibliography}{2}%
\makeatletter
\bibitem [{\citenamefont {Carleo}\ and\ \citenamefont {Troyer}(2017)}]{Carleo2017}%
  \BibitemOpen
  \bibfield  {author} {\bibinfo {author} {\bibfnamefont {Giuseppe}\ \bibnamefont
  {Carleo}}\ and\ \bibinfo {author} {\bibfnamefont {Matthias}\ \bibnamefont
  {Troyer}},\ }\bibfield  {title} {\enquote {\bibinfo {title} {Solving the
  quantum many-body problem with artificial neural networks},}\ }\href
  {\doibase 10.1126/science.aag2302} {\bibfield  {journal} {\bibinfo  {journal}
  {Science}\ }\textbf {\bibinfo {volume} {355}},\ \bibinfo {pages} {602--606}
  (\bibinfo {year} {2017})}\BibitemShut {NoStop}%
\bibitem [{\citenamefont {Bengio}(2012)}]{bengio2012practical}%
  \BibitemOpen
  \bibfield  {author} {\bibinfo {author} {\bibfnamefont {Yoshua}\ \bibnamefont
  {Bengio}},\ }\bibfield  {title} {\enquote {\bibinfo {title} {Practical
  recommendations for gradient-based training of deep architectures},}\ }in\
  \href@noop {} {\emph {\bibinfo {booktitle} {Neural networks: Tricks of the
  trade}}}\ (\bibinfo  {publisher} {Springer},\ \bibinfo {year} {2012})\ pp.\
  \bibinfo {pages} {437--478}\BibitemShut {NoStop}%
\end{thebibliography}%
"""


def test_revtex_bibinfo_entries():
    refs = extract_latex_references(REVTEX_BBL, None)
    assert len(refs) == 2
    first, second = refs
    assert first['authors'] == ['Giuseppe Carleo', 'Matthias Troyer']
    assert first['title'] == 'Solving the quantum many-body problem with artificial neural networks'
    assert first['year'] == 2017
    assert first['venue'] == 'Science'
    assert first['doi'] == '10.1126/science.aag2302'
    assert second['authors'] == ['Yoshua Bengio']
    assert second['title'] == 'Practical recommendations for gradient-based training of deep architectures'
    assert second['venue'] == 'Neural networks: Tricks of the trade'
    assert second['year'] == 2012


# --------------------------------------------------------------------------
# imsart (\bauthor / \btitle)
# --------------------------------------------------------------------------

IMSART_BBL = r"""\begin{thebibliography}{2}
\bibitem[\protect\citeauthoryear{Betancourt et~al.}{2014}]{BetancourtEtAl:2014}
\begin{barticle}[author]
\bauthor{\bsnm{Betancourt},~\bfnm{Michael}\binits{M.}},
\bauthor{\bsnm{Byrne},~\bfnm{Simon}\binits{S.}}
\AND \bauthor{\bsnm{Girolami},~\bfnm{Mark}\binits{M.}}
(\byear{2014}).
\btitle{The Geometric Foundations of {H}amiltonian {M}onte {C}arlo}.
\bjournal{ArXiv e-prints}
\bvolume{1410.5110}.
\end{barticle}
\endbibitem

\bibitem[\protect\citeauthoryear{Bishop}{2006}]{Bishop:2006}
\begin{bbook}[author]
\bauthor{\bsnm{Bishop},~\bfnm{Christopher~M.}\binits{C.~M.}}
(\byear{2006}).
\btitle{Pattern Recognition and Machine Learning}.
\bpublisher{Springer},
\baddress{New York}.
\end{bbook}
\endbibitem
\end{thebibliography}
"""


def test_imsart_structured_entries():
    refs = extract_latex_references(IMSART_BBL, None)
    assert len(refs) == 2
    first, second = refs
    assert first['authors'] == ['Michael Betancourt', 'Simon Byrne', 'Mark Girolami']
    assert first['title'] == 'The Geometric Foundations of Hamiltonian Monte Carlo'
    assert first['year'] == 2014
    assert first['venue'] == 'ArXiv e-prints'
    assert second['authors'] == ['Christopher M. Bishop']
    assert second['title'] == 'Pattern Recognition and Machine Learning'
    assert second['year'] == 2006


# --------------------------------------------------------------------------
# IEEEtran (quoted titles) and title-less journal styles
# --------------------------------------------------------------------------

IEEETRAN_BBL = r"""\begin{thebibliography}{10}
\providecommand{\url}[1]{#1}

\bibitem{girshick2015fast}
R.~Girshick, ``Fast {R-CNN},'' in \emph{IEEE International Conference on
  Computer Vision (ICCV)}, 2015.

\bibitem{uijlings2013selective}
J.~R. Uijlings, K.~E. van~de Sande, T.~Gevers, and A.~W. Smeulders, ``Selective
  search for object recognition,'' \emph{International Journal of Computer
  Vision (IJCV)}, 2013.
\end{thebibliography}
"""


def test_ieeetran_quoted_titles():
    refs = extract_latex_references(IEEETRAN_BBL, None)
    assert len(refs) == 2
    first, second = refs
    assert first['title'] == 'Fast R-CNN'
    assert first['authors'] == ['R. Girshick']
    assert first['year'] == 2015
    assert 'ICCV' in first['venue']
    assert second['title'] == 'Selective search for object recognition'
    assert second['authors'] == ['J. R. Uijlings', 'K. E. van de Sande', 'T. Gevers', 'A. W. Smeulders']
    assert 'International Journal of Computer Vision' in second['venue']


SCIENCE_BBL = r"""\begin{thebibliography}{10}

\bibitem{Jacobs:91}
R.~A. Jacobs, M.~I. Jordan, S.~J. Nowlan, G.~E. Hinton, {\it Neural
  Computation\/} {\bf 3}, 79 (1991).

\bibitem{Hinton:06}
G.~E. Hinton, R.~Salakhutdinov, {\it Science\/} {\bf 313}, 504 (2006).
\end{thebibliography}
"""


def test_title_less_journal_style_keeps_authors_venue_and_year():
    refs = extract_latex_references(SCIENCE_BBL, None)
    assert len(refs) == 2
    first, second = refs
    assert first['authors'] == ['R. A. Jacobs', 'M. I. Jordan', 'S. J. Nowlan', 'G. E. Hinton']
    assert first['year'] == 1991
    assert 'Neural Computation' in first['venue']
    # the style prints no titles: nothing may be invented from authors or venue
    assert first['title'] == ''
    assert second['authors'] == ['G. E. Hinton', 'R. Salakhutdinov']
    assert second['year'] == 2006
    assert second['title'] == ''


# --------------------------------------------------------------------------
# duplicated bibliographies
# --------------------------------------------------------------------------

def test_identical_bibitems_are_only_kept_once():
    doubled = IEEETRAN_BBL + '\n' + IEEETRAN_BBL
    refs = extract_latex_references(doubled, None)
    assert [r['title'] for r in refs] == ['Fast R-CNN', 'Selective search for object recognition']
