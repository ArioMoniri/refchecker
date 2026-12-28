"""Read reference lists, LaTeX and BibTeX files in the encodings people save them in.

Every path (CLI, bulk, WebUI) reads local text through :func:`read_text_file`,
so the same file gives the same references everywhere.
"""

import codecs

_BOMS = (
    (codecs.BOM_UTF8, 'utf-8-sig'),
    (codecs.BOM_UTF32_LE, 'utf-32'),  # before UTF-16: its BOM starts with the same bytes
    (codecs.BOM_UTF32_BE, 'utf-32'),
    (codecs.BOM_UTF16_LE, 'utf-16'),
    (codecs.BOM_UTF16_BE, 'utf-16'),
)


def decode_text(data: bytes) -> str:
    """Decode *data*: a byte order mark, then UTF-8, then Windows-1252 / Latin-1.

    Raises ``ValueError`` for binary content.
    """
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            text = data.decode(encoding, errors='replace')
            break
    else:
        head = data[:4096]
        if b'\x00' in head:
            # UTF-16 without a byte order mark has a zero in every other byte.
            even, odd = head[0::2].count(0), head[1::2].count(0)
            if min(even, odd) * 10 < max(even, odd) and max(even, odd) * 3 > len(head) // 2:
                text = data.decode('utf-16-le' if odd > even else 'utf-16-be', errors='replace')
            else:
                raise ValueError('the file is not a text file')
        else:
            text = _decode_single_byte(data)
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _decode_single_byte(data: bytes) -> str:
    for encoding in ('utf-8', 'cp1252'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode('latin-1')


def read_text_file(path: str) -> str:
    """Return the text of *path*, whatever its encoding. See :func:`decode_text`."""
    with open(path, 'rb') as handle:
        return decode_text(handle.read())
