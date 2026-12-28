"""The table definition: fields, types, units and allowed values.

A schema proposed by a model is a draft. Extraction starts only from a schema
whose ``confirmed`` flag the user has set (the web form, or by passing the
file to the command line).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from refchecker.curation.units import parse_unit

SCHEMA_FORMAT = 1
TYPES = ('number', 'integer', 'text', 'category', 'boolean', 'date')
NUMERIC = ('number', 'integer')
MAX_FIELDS = 40
MAX_ALLOWED_VALUES = 200
_NAME = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
#: Column names the exports add themselves.
_RESERVED = frozenset({'paper', 'paper_id', 'row', 'row_id', 'schema_version', 'excluded_cells', 'source_note'})


class SchemaError(ValueError):
    """The schema cannot be used. ``errors`` lists ``{'field', 'input', 'message'}``."""

    def __init__(self, errors: List[Dict[str, Any]]) -> None:
        super().__init__('; '.join(item['message'] for item in errors))
        self.errors = errors


@dataclass
class Field:
    name: str
    type: str = 'text'
    unit: str = ''
    description: str = ''
    allowed_values: List[Dict[str, Any]] = field(default_factory=list)
    is_key: bool = False
    origin: str = 'user'            # user | proposed


@dataclass
class Schema:
    title: str = ''
    row_definition: str = 'one row per paper'
    fields: List[Field] = field(default_factory=list)
    notes: str = ''
    confirmed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {'schema_format': SCHEMA_FORMAT, **asdict(self)}

    def field(self, name: str) -> Optional[Field]:
        return next((item for item in self.fields if item.name == name), None)

    def keys(self) -> List[Field]:
        return [item for item in self.fields if item.is_key]

    @property
    def one_row_per_paper(self) -> bool:
        return bool(re.fullmatch(r'\s*(?:one row )?per (?:paper|article|study)\s*|\s*(?:a |one )?(?:paper|article|study)\s*',
                                 self.row_definition, re.IGNORECASE))

    def digest(self) -> str:
        """Hash of what the model and the checks see; the version id of the schema."""
        content = {'row': self.row_definition.strip(), 'notes': self.notes.strip(), 'fields': [
            {key: value for key, value in asdict(item).items() if key != 'origin'} for item in self.fields]}
        return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()

    def unknown_units(self) -> List[str]:
        """Units kept only when the paper prints them the same way."""
        return [item.unit for item in self.fields if item.unit and parse_unit(item.unit) is None]


def slug(name: str) -> str:
    """A column name from free text: ``Dose (mg)`` becomes ``dose_mg``."""
    text = re.sub(r'[^a-z0-9]+', '_', (name or '').lower()).strip('_')
    return (f'f_{text}' if text and not text[0].isalpha() else text)[:64].rstrip('_')


def _allowed(values: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for item in values if isinstance(values, list) else []:
        if isinstance(item, dict):
            value, synonyms = item.get('value'), item.get('synonyms') or []
        else:
            value, synonyms = item, []
        text = str(value if value is not None else '').strip()
        if text:
            result.append({'value': text, 'synonyms': [str(s).strip() for s in synonyms if str(s).strip()]
                           if isinstance(synonyms, list) else []})
    return result


def load_schema(data: Any, *, origin: Optional[str] = None) -> Schema:
    """Validate a schema given as a dict. Raises :class:`SchemaError` with every problem found."""
    errors: List[Dict[str, Any]] = []

    def problem(message: str, index: Optional[int] = None, name: str = '') -> None:
        errors.append({'field': index, 'input': name, 'message': message})

    if not isinstance(data, dict):
        raise SchemaError([{'field': None, 'input': '', 'message': 'The schema must be a JSON object.'}])
    raw_fields = data.get('fields')
    if not isinstance(raw_fields, list) or not raw_fields:
        raise SchemaError([{'field': None, 'input': 'fields', 'message': 'Add at least one field.'}])
    if len(raw_fields) > MAX_FIELDS:
        problem(f'A table can have at most {MAX_FIELDS} fields.')
    schema = Schema(title=str(data.get('title') or '').strip()[:200],
                    row_definition=str(data.get('row_definition') or '').strip()[:500],
                    notes=str(data.get('notes') or '').strip()[:2000], confirmed=bool(data.get('confirmed')))
    if not schema.row_definition:
        problem('Say what one row stands for, such as a paper or a treatment arm.', None, 'row_definition')
    seen: Dict[str, int] = {}
    for index, raw in enumerate(raw_fields[:MAX_FIELDS]):
        if not isinstance(raw, dict):
            problem('A field must be an object.', index)
            continue
        item = Field(
            name=str(raw.get('name') or '').strip(), type=str(raw.get('type') or 'text').strip().lower(),
            unit=str(raw.get('unit') or '').strip()[:40], description=str(raw.get('description') or '').strip()[:1000],
            allowed_values=_allowed(raw.get('allowed_values')), is_key=bool(raw.get('is_key')),
            origin=origin or ('proposed' if raw.get('origin') == 'proposed' else 'user'))
        schema.fields.append(item)
        if not item.name:
            problem('Give this field a name.', index, 'name')
        elif not _NAME.match(item.name):
            problem(f'"{item.name}" is not a valid name: use lower-case letters, digits and underscores, starting with a letter.',
                    index, 'name')
        elif item.name in _RESERVED or item.name.endswith(('__unit', '__spread', '__status')):
            problem(f'"{item.name}" is used by the export. Choose another name.', index, 'name')
        elif item.name in seen:
            problem(f'Another field is already called "{item.name}".', index, 'name')
        seen.setdefault(item.name, index)
        if item.type not in TYPES:
            problem(f'"{item.type}" is not a field type. Use one of: {", ".join(TYPES)}.', index, 'type')
        if item.unit and item.type not in NUMERIC:
            problem('Only number and integer fields can have a unit.', index, 'unit')
        if item.type == 'category' and len(item.allowed_values) < 2:
            problem('List at least two allowed values.', index, 'allowed_values')
        elif item.type not in ('category', 'boolean') and item.allowed_values:
            problem('Allowed values are only for choice and yes/no fields.', index, 'allowed_values')
        elif item.type == 'boolean' and {v['value'].lower() for v in item.allowed_values} - {'yes', 'no'}:
            problem('A yes/no field can only list words for "yes" and "no".', index, 'allowed_values')
        if len(item.allowed_values) > MAX_ALLOWED_VALUES:
            problem(f'List at most {MAX_ALLOWED_VALUES} allowed values.', index, 'allowed_values')
        words = [w.lower() for v in item.allowed_values for w in {v['value'].lower(), *(s.lower() for s in v['synonyms'])}]
        repeated = next((word for word in words if words.count(word) > 1), None)
        if repeated:
            problem(f'"{repeated}" is listed for more than one allowed value.', index, 'allowed_values')
    if schema.row_definition and not schema.keys() and not schema.one_row_per_paper:
        problem('Mark at least one field as identifying the row, or use one row per paper.', None, 'is_key')
    if errors:
        raise SchemaError(errors)
    return schema


def for_prompt(schema: Schema) -> Dict[str, Any]:
    """The part of the schema the model sees."""
    fields = []
    for item in schema.fields:
        entry: Dict[str, Any] = {'name': item.name, 'type': item.type}
        if item.description:
            entry['description'] = item.description
        if item.unit:
            entry['unit_wanted'] = item.unit
        if item.allowed_values:
            entry['allowed_values'] = item.allowed_values
        elif item.type == 'boolean':
            entry['allowed_values'] = [{'value': 'yes', 'synonyms': []}, {'value': 'no', 'synonyms': []}]
        if item.is_key:
            entry['identifies_row'] = True
        fields.append(entry)
    return {'row': schema.row_definition, 'fields': fields, **({'notes': schema.notes} if schema.notes else {})}
