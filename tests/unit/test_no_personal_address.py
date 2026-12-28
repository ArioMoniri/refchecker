"""The program must not send a developer's e-mail address to the services it asks."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_ADDRESS = re.compile(r'(?:mailto:|email=|; ?)[\w.+-]+@[\w-]+\.[a-z]{2,}', re.IGNORECASE)


def test_no_address_is_written_into_a_request():
    found = [
        f'{path.relative_to(ROOT)}:{number}'
        for folder in ('src/refchecker', 'backend')
        for path in (ROOT / folder).rglob('*.py')
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1)
        if _ADDRESS.search(line)
    ]
    assert found == []
