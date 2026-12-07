#!/usr/bin/env python3
"""
LaTeX -> plain Unicode text conversion for bibliography entries.

``strip_latex_commands`` in ``text_utils`` predates this module and drops
accents / unknown commands; the deterministic bibliography parsers need a
converter that keeps the text faithful (``Doll{\\'a}r`` -> ``Dollár``,
``Ho\\v{r}ava`` -> ``Hořava``, ``10\\%`` -> ``10%``) so titles and author names
survive intact.
"""

import re
import unicodedata

_ACCENT_COMBINING = {
    "'": '\u0301', '`': '\u0300', '^': '\u0302', '"': '\u0308', '~': '\u0303', '=': '\u0304',
    '.': '\u0307', 'u': '\u0306', 'v': '\u030c', 'H': '\u030b', 'c': '\u0327', 'k': '\u0328',
    'r': '\u030a', 'd': '\u0323', 'b': '\u0331', 't': '\u0361',
}

_SYMBOLS = {
    'ss': '\u00df', 'o': '\u00f8', 'O': '\u00d8', 'l': '\u0142', 'L': '\u0141', 'aa': '\u00e5', 'AA': '\u00c5',
    'ae': '\u00e6', 'AE': '\u00c6', 'oe': '\u0153', 'OE': '\u0152', 'i': 'i', 'j': 'j', 'dh': '\u00f0',
    'DH': '\u00d0', 'th': '\u00fe', 'TH': '\u00de', 'dj': '\u0111', 'DJ': '\u0110', 'ng': '\u014b',
    'textendash': '\u2013', 'textemdash': '\u2014', 'ldots': '...', 'dots': '...', 'textellipsis': '...',
    'textquoteright': '\u2019', 'textquoteleft': '\u2018', 'textquotedblleft': '\u201c',
    'textquotedblright': '\u201d', 'textasciitilde': '~', 'textbackslash': '\\', 'textunderscore': '_',
    'copyright': '\u00a9', 'textregistered': '\u00ae', 'texttrademark': '\u2122', 'S': '\u00a7',
    'P': '\u00b6', 'pounds': '\u00a3', 'euro': '\u20ac', 'textdegree': '\u00b0', 'degree': '\u00b0',
    'LaTeX': 'LaTeX', 'TeX': 'TeX', 'BibTeX': 'BibTeX',
}

_GREEK = {
    'alpha': '\u03b1', 'beta': '\u03b2', 'gamma': '\u03b3', 'delta': '\u03b4', 'epsilon': '\u03b5',
    'varepsilon': '\u03b5', 'zeta': '\u03b6', 'eta': '\u03b7', 'theta': '\u03b8', 'iota': '\u03b9',
    'kappa': '\u03ba', 'lambda': '\u03bb', 'mu': '\u03bc', 'nu': '\u03bd', 'xi': '\u03be', 'pi': '\u03c0',
    'rho': '\u03c1', 'sigma': '\u03c3', 'tau': '\u03c4', 'upsilon': '\u03c5', 'phi': '\u03c6',
    'varphi': '\u03c6', 'chi': '\u03c7', 'psi': '\u03c8', 'omega': '\u03c9', 'Gamma': '\u0393',
    'Delta': '\u0394', 'Theta': '\u0398', 'Lambda': '\u039b', 'Xi': '\u039e', 'Pi': '\u03a0',
    'Sigma': '\u03a3', 'Phi': '\u03a6', 'Psi': '\u03a8', 'Omega': '\u03a9', 'ell': '\u2113',
    'infty': '\u221e', 'times': '\u00d7', 'cdot': '\u00b7', 'pm': '\u00b1', 'leq': '\u2264', 'geq': '\u2265',
    'neq': '\u2260', 'approx': '\u2248', 'rightarrow': '\u2192', 'to': '\u2192', 'leftarrow': '\u2190',
    'sim': '~', 'ast': '*', 'star': '*', 'circ': '\u00b0', 'nabla': '\u2207', 'partial': '\u2202',
}

# commands whose braced argument is simply kept
_KEEP_ARG_COMMANDS = (
    'emph', 'textit', 'textbf', 'textsc', 'texttt', 'textrm', 'textsf', 'textsl', 'textup', 'textmd',
    'textnormal', 'mbox', 'hbox', 'text', 'mathrm', 'mathit', 'mathbf', 'mathcal', 'mathbb', 'mathsf',
    'mathtt', 'underline', 'uppercase', 'lowercase', 'MakeUppercase', 'MakeLowercase', 'enquote',
    'natexlab', 'url', 'path', 'nolinkurl', 'bibinfo', 'BibitemOpen', 'bibnamefont', 'bibfnamefont',
    'citenamefont', 'bibsc', 'textsuperscript', 'textsubscript', 'ensuremath', 'protect', 'relax',
    'noopsort', 'switchargs', 'sc', 'em', 'it', 'bf', 'tt', 'rm', 'sf', 'sl',
)

_FONT_SWITCHES = r'(?:em|it|bf|sc|tt|rm|sf|sl|itshape|bfseries|scshape|ttfamily|rmfamily|sffamily|slshape|upshape|normalfont|small|footnotesize|scriptsize|tiny|large|Large)'


def strip_latex_comments(text: str) -> str:
    """Remove ``%`` comments while keeping escaped ``\\%`` and URL-encoded ``%20``."""
    return re.sub(r'(?<!\\)%(?![0-9A-Fa-f]{2}).*', '', text or '')


def _apply_accent(accent: str, letter: str) -> str:
    combining = _ACCENT_COMBINING.get(accent)
    if not combining or not letter:
        return letter
    letter = {'\\i': 'i', '\\j': 'j', '\u0131': 'i', '\u0237': 'j'}.get(letter, letter)
    return unicodedata.normalize('NFC', letter[0] + combining) + letter[1:]


def _convert_accents(text: str) -> str:
    # \'{e}  \'e  \'\i  {\'e}  and letter accents \v{c} \v c \c{c}
    symbol_accents = r"['`^\"~=.]"
    letter_accents = r'[uvHckrdbt]'

    def repl_symbol(match):
        return _apply_accent(match.group(1), match.group(2) or match.group(3) or match.group(4))

    text = re.sub(r'\\(' + symbol_accents + r')\s*(?:\{\s*(\\[ij]|[A-Za-z])\s*\}|(\\[ij])(?![A-Za-z])|([A-Za-z]))', repl_symbol, text)

    def repl_letter(match):
        return _apply_accent(match.group(1), match.group(2) or match.group(3) or match.group(4))

    text = re.sub(r'\\(' + letter_accents + r')(?:\s*\{\s*(\\[ij]|[A-Za-z])\s*\}|\s+(\\[ij])(?![A-Za-z])|\s+([A-Za-z])(?![A-Za-z]))', repl_letter, text)
    return text


def _convert_symbols(text: str) -> str:
    def repl(match):
        name = match.group(1)
        if name in _SYMBOLS:
            return _SYMBOLS[name]
        return match.group(0)

    # {\ss}, \ss{}, "\ss " (the command swallows following whitespace)
    text = re.sub(r'\{\\([A-Za-z]+)\}', lambda m: _SYMBOLS[m.group(1)] if m.group(1) in _SYMBOLS else m.group(0), text)
    text = re.sub(r'\\([A-Za-z]+)\{\}', repl, text)
    names = '|'.join(sorted((re.escape(n) for n in _SYMBOLS), key=len, reverse=True))
    text = re.sub(r'\\(' + names + r')(?![A-Za-z])[ \t]*', lambda m: _SYMBOLS[m.group(1)], text)
    return text


def _convert_math(text: str) -> str:
    def repl(match):
        content = match.group(1)
        content = re.sub(r'\\([A-Za-z]+)', lambda m: _GREEK.get(m.group(1), ''), content)
        content = re.sub(r'[{}]', '', content)
        content = re.sub(r'\^|_', '', content)
        return content.strip()

    text = re.sub(r'\$\$(.+?)\$\$', repl, text, flags=re.S)
    text = re.sub(r'(?<!\\)\$([^$]*?)(?<!\\)\$', repl, text)
    text = re.sub(r'\\\((.+?)\\\)', repl, text)
    return text


def latex_to_text(text: str) -> str:
    """Convert a LaTeX fragment (bibliography entry field) to plain Unicode text."""
    if not text:
        return ''
    text = strip_latex_comments(text)
    text = text.replace('\\newblock', ' ')
    # line continuation / spacing commands
    text = re.sub(r'\\(?:penalty|hskip|kern|vskip)\s*-?\d*(?:\.\d+)?\s*(?:pt|em|ex|mu)?(?:\s*(?:plus|minus)\s*-?\d*(?:\.\d+)?\s*(?:pt|em|ex|mu)?)*', ' ', text)
    text = re.sub(r'\\(?:allowbreak|nobreak|relax|protect|noindent|sloppy|unskip|ignorespaces|EOS)(?![A-Za-z])', '', text)
    text = re.sub(r'\\(?:linebreak|newline|space)(?![A-Za-z])', ' ', text)
    text = re.sub(r'\\[/\-@!]', '', text)
    text = re.sub(r'\\[,;:]', ' ', text)
    text = re.sub(r'\\\\(?:\[[^\]]*\])?', ' ', text)
    text = re.sub(r'\\ ', ' ', text)

    # links
    text = re.sub(r'\\href\s*\{[^{}]*\}\s*\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}', r'\1', text)
    text = re.sub(r'\\doi\s*\{([^{}]*)\}', r'doi:\1', text)
    text = re.sub(r'\\(?:url|path|nolinkurl)\s*\{([^{}]*)\}', r'\1', text)

    text = _convert_math(text)
    text = _convert_accents(text)
    text = _convert_symbols(text)

    # escaped characters
    text = re.sub(r'\\([&%$#_{}])', r'\1', text)
    text = text.replace('\\textasciicircum', '^')

    # quotes and dashes
    text = text.replace("``", '\u201c').replace("''", '\u201d')
    text = text.replace('---', '\u2014').replace('--', '\u2013')
    text = text.replace('~', ' ')

    # {\em text} style font switches, then \cmd{arg}
    text = re.sub(r'\{\s*\\' + _FONT_SWITCHES + r'\b\s*', '{', text)
    text = re.sub(r'\\' + _FONT_SWITCHES + r'\b\s*', '', text)
    for _ in range(4):
        new = re.sub(r'\\(?:' + '|'.join(_KEEP_ARG_COMMANDS) + r')\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})*)\}', r'\1', text)
        if new == text:
            break
        text = new
    # unknown commands: drop the command name, keep any argument text
    text = re.sub(r'\\[A-Za-z@]+\*?(?:\[[^\]]*\])?', ' ', text)
    text = re.sub(r'\\.', ' ', text)
    text = text.replace('{', '').replace('}', '')
    text = re.sub(r'\s+([,.;:!?])', r'\1', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text
