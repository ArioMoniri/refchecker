"""Synthetic papers and a stand-in provider for the citation check tests.

Nothing here is a real work: authors are Roe, Doe and Poe, DOIs use 10.5555.
"""

import json
import re

TITLES = (
    'Synthetic trial of alpha treatment in adults',
    'Synthetic cohort of beta exposure and sleep',
    'Synthetic review of gamma screening programmes',
    'Synthetic laboratory study of delta cells',
)
AUTHORS = (['Jane Roe', 'Max Doe', 'Ann Poe'], ['Max Doe'], ['Ann Poe', 'Jane Roe'], ['Kim Poe'])
YEARS = (2020, 2021, 2019, 2018)


def references(count=4, **changes):
    rows = []
    for index in range(count):
        row = {
            'index': index + 1, 'title': TITLES[index], 'authors': list(AUTHORS[index]), 'year': YEARS[index],
            'venue': 'J Example Stud', 'doi': f'10.5555/example.{index + 1}', 'status': 'verified', 'errors': [],
            'warnings': [], 'suggestions': [], 'enrichment': {}, 'matched_database': 'Crossref',
        }
        row.update(changes.get(f'r{index + 1}', {}))
        rows.append(row)
    return rows


FILLER = ('This synthetic paragraph describes procedures in general terms and exists so that the text is long enough to be '
          'read as a full paper. Participants attended visits as planned and staff recorded the outcomes on paper forms. ')


def source_text(index, *findings):
    """Full text of synthetic reference number *index* (1-based)."""
    return (f'{TITLES[index - 1]}\n{", ".join(AUTHORS[index - 1])}\nJ Example Stud. doi:10.5555/example.{index}\n\n'
            f'Abstract\nWe describe a synthetic study.\n\nIntroduction\n{FILLER * 6}\n\nResults\n' + ' '.join(findings) +
            f'\n\nDiscussion\n{FILLER * 6}\n\nReferences\n[1] Doe M. Another synthetic work. J Example Stud. 2001.\n'
            '[2] Roe J. A second synthetic work. J Example Stud. 2002.\n[3] Poe A. A third synthetic work. J Example Stud. 2003.\n')


SOURCES = {
    1: source_text(1, 'Mortality at 30 days was 12% with alpha and 18% with placebo.',
                   'Alpha lowered 30-day mortality in adults with sepsis.'),
    2: source_text(2, 'Beta exposure was associated with shorter sleep in shift workers.'),
    3: source_text(3, 'Gamma screening did not reduce hospital admissions in any age group.'),
    4: source_text(4, 'Delta cells grew faster in warm medium than in cold medium.'),
}


def fetcher(sources=None, calls=None):
    sources = SOURCES if sources is None else sources

    def fetch(reference):
        number = int(re.search(r'(\d+)$', reference['doi']).group(1))
        if calls is not None:
            calls.append(number)
        value = sources.get(number)
        if isinstance(value, dict):
            return value
        return {'text': value, 'label': 'pdf' if value else 'tldr'}

    return fetch


MANUSCRIPT = """A synthetic manuscript
Jane Roe

Introduction
Alpha lowered 30-day mortality in adults with sepsis [1]. Beta exposure causes shorter sleep [2].
Gamma screening reduced hospital admissions [3]. Delta cells were first described long ago [4].

References
[1] Roe J, Doe M, Poe A. Synthetic trial of alpha treatment in adults. J Example Stud. 2020.
[2] Doe M. Synthetic cohort of beta exposure and sleep. J Example Stud. 2021.
[3] Poe A, Roe J. Synthetic review of gamma screening programmes. J Example Stud. 2019.
[4] Poe K. Synthetic laboratory study of delta cells. J Example Stud. 2018.
"""


def part(prompt, name):
    match = re.search(r'<document id="[^"]*" part="%s">\n(.*?)\n</document>' % re.escape(name), prompt, re.S)
    return match.group(1) if match else ''


def judgement(verdict, quote=None, role='supports', not_covered='', passage='P1', note='Synthetic note.'):
    evidence = [{'passage': passage, 'quote': quote, 'role': role}] if quote else []
    return json.dumps({'evidence': evidence, 'not_covered': not_covered, 'verdict': verdict, 'note': note})


def scripted_judge(prompt):
    """Fixed answers for the synthetic manuscript."""
    claim = part(prompt, 'claim')
    if claim.startswith('Alpha'):
        return judgement('supported', 'Alpha lowered 30-day mortality in adults with sepsis.')
    if claim.startswith('Beta'):
        return judgement('partly_supported', 'Beta exposure was associated with shorter sleep in shift workers.', 'qualifies',
                         'a causal effect')
    if claim.startswith('Gamma'):
        return judgement('contradicted', 'Gamma screening did not reduce hospital admissions in any age group.', 'contradicts')
    return judgement('inconclusive')


class FakeProvider:
    """Stands in for a provider: records prompts and reports usage like one."""

    def __init__(self, config, judge=scripted_judge, split=None, tokens=(100, 20)):
        self.config = config
        self.model = config.get('model')
        self.is_split = 'split one sentence' in config['system_prompt']
        self.answer = split if self.is_split else judge
        self.tokens = tokens
        self.prompts = []

    def is_available(self):
        return True

    def _call_llm(self, prompt):
        from refchecker.llm import usage_tracker

        self.prompts.append(prompt)
        if self.tokens:
            usage_tracker.record(model=self.model, input_tokens=self.tokens[0], output_tokens=self.tokens[1],
                                 flow=usage_tracker.get_current_flow())
        if self.answer is None:
            raise AssertionError('no split call was expected')
        result = self.answer(prompt)
        if isinstance(result, BaseException):
            raise result
        return result


def claim_model(judge=scripted_judge, split=None, provider='openai', model='gpt-4o', tokens=(100, 20), **kwargs):
    """``(ClaimModel, {'split': FakeProvider, 'judge': FakeProvider})``."""
    from refchecker.claims.model import ClaimModel

    made = {}

    def factory(_name, config):
        fake = FakeProvider(config, judge, split, tokens)
        made['split' if fake.is_split else 'judge'] = fake
        return fake

    return ClaimModel(provider, model, factory=factory, retry_wait=0, **kwargs), made


def make_pdf(pages, size=11):
    """A PDF from pages of lines; ``^12^`` prints a raised small number."""
    import pymupdf

    document = pymupdf.open()
    for lines in pages:
        page = document.new_page()
        y = 90
        for line in lines:
            x = 72
            for index, piece in enumerate(re.split(r'\^([\d,\u2013-]+)\^', line)):
                if not piece:
                    continue
                raised = index % 2 == 1
                font = size * 0.6 if raised else size
                page.insert_text((x, y - (size * 0.4 if raised else 0)), piece, fontsize=font)
                x += pymupdf.get_text_length(piece, fontsize=font)
            y += 16
    data = document.tobytes()
    document.close()
    return data
