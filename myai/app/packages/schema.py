"""The input and output of an add-on command: bounded JSON, described by a small part of JSON Schema.

MyAI checks both itself, before the command runs and before its result is kept; the add-on's own checks do
not count. The same description goes to the chat model as the command's parameters, so only what every model
interface understands is allowed:

- ``type``: one of object, array, string, integer, number, boolean (one name, no lists).
- object: ``properties`` (up to 32), ``required``; no other keys are accepted in a value.
- array: ``items`` and ``maxItems`` (required, at most 1000), ``minItems``.
- string: ``maxLength`` (at most 4096, default 4096), ``minLength``, ``enum`` (up to 64 texts).
- integer and number: ``minimum``, ``maximum``.
- every level: ``description`` (up to 500 characters).

A value is at most 16 KB as JSON and at most 8 levels deep.
"""

import json
import math

MAX_VALUE_BYTES = 16 * 1024
MAX_DEPTH = 8
_MAX_TEXT = 4096
_MAX_ITEMS = 1000
_KEYWORDS = {
    'object': {'properties', 'required'},
    'array': {'items', 'maxItems', 'minItems'},
    'string': {'maxLength', 'minLength', 'enum'},
    'integer': {'minimum', 'maximum'},
    'number': {'minimum', 'maximum'},
    'boolean': set(),
}
_NUMBER_LIMIT = 2**53 - 1


class SchemaError(ValueError):
    """A description that MyAI does not accept."""


def _count(value, minimum=0, maximum=_MAX_ITEMS):
    return type(value) is int and minimum <= value <= maximum


def _limit(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) <= _NUMBER_LIMIT


def checked(schema, depth=0):
    """A copy of ``schema`` in the form MyAI uses (closed objects, explicit limits); raises SchemaError."""
    if depth >= MAX_DEPTH or type(schema) is not dict:
        raise SchemaError('schema')
    kind = schema.get('type')
    if type(kind) is not str or kind not in _KEYWORDS or not schema.keys() <= {'type', 'description'} | _KEYWORDS[kind]:
        raise SchemaError('schema')
    result = {'type': kind}
    if 'description' in schema:
        if type(schema['description']) is not str or not 0 < len(schema['description']) <= 500:
            raise SchemaError('description')
        result['description'] = schema['description']
    if kind == 'object':
        properties = schema.get('properties', {})
        if type(properties) is not dict or len(properties) > 32:
            raise SchemaError('properties')
        required = schema.get('required', [])
        if (
            type(required) is not list
            or len(set(required)) != len(required)
            or not all(type(key) is str and key in properties for key in required)
        ):
            raise SchemaError('required')
        result['properties'] = {}
        for key, inner in properties.items():
            if type(key) is not str or not 0 < len(key) <= 64:
                raise SchemaError('properties')
            result['properties'][key] = checked(inner, depth + 1)
        result['required'] = list(required)
        result['additionalProperties'] = False
    elif kind == 'array':
        if 'items' not in schema or not _count(schema.get('maxItems'), 1):
            raise SchemaError('items')
        result['items'] = checked(schema['items'], depth + 1)
        result['minItems'] = schema.get('minItems', 0)
        result['maxItems'] = schema['maxItems']
        if not _count(result['minItems'], 0, result['maxItems']):
            raise SchemaError('minItems')
    elif kind == 'string':
        result['minLength'] = schema.get('minLength', 0)
        result['maxLength'] = schema.get('maxLength', _MAX_TEXT)
        if not _count(result['maxLength'], 1, _MAX_TEXT) or not _count(result['minLength'], 0, result['maxLength']):
            raise SchemaError('length')
        if 'enum' in schema:
            enum = schema['enum']
            if (
                type(enum) is not list
                or not 0 < len(enum) <= 64
                or len(set(enum)) != len(enum)
                or not all(type(item) is str and len(item) <= result['maxLength'] for item in enum)
            ):
                raise SchemaError('enum')
            result['enum'] = list(enum)
    elif kind in ('integer', 'number'):
        for key in ('minimum', 'maximum'):
            if key in schema:
                if not _limit(schema[key]) or (kind == 'integer' and type(schema[key]) is not int):
                    raise SchemaError(key)
                result[key] = schema[key]
        if result.get('minimum', -math.inf) > result.get('maximum', math.inf):
            raise SchemaError('minimum')
    return result


def _fits(schema, value, depth):
    if depth >= MAX_DEPTH:
        return False
    kind = schema['type']
    if kind == 'object':
        properties = schema['properties']
        return (
            type(value) is dict
            and value.keys() <= properties.keys()
            and all(key in value for key in schema['required'])
            and all(_fits(properties[key], inner, depth + 1) for key, inner in value.items())
        )
    if kind == 'array':
        return (
            type(value) is list
            and schema['minItems'] <= len(value) <= schema['maxItems']
            and all(_fits(schema['items'], inner, depth + 1) for inner in value)
        )
    if kind == 'string':
        return (
            type(value) is str
            and schema['minLength'] <= len(value) <= schema['maxLength']
            and ('enum' not in schema or value in schema['enum'])
        )
    if kind == 'boolean':
        return type(value) is bool
    if kind == 'integer':
        number = type(value) is int and abs(value) <= _NUMBER_LIMIT
    else:
        number = type(value) in (int, float) and math.isfinite(value) and abs(value) <= _NUMBER_LIMIT
    return number and schema.get('minimum', value) <= value <= schema.get('maximum', value)


def fits(schema, value):
    """Whether ``value`` matches a schema from ``checked`` and stays within the size limit."""
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        return False
    return len(text.encode()) <= MAX_VALUE_BYTES and _fits(schema, value, 0)


def misfit(schema, value, path=''):
    """Which part of ``value`` does not match the schema, in one short German sentence part (never the value itself): the
    name of the entry and what is wrong (missing, unknown, too long, not allowed, wrong kind). Only called after ``fits``
    said no."""
    kind = schema['type']
    here = path or 'Eingabe'
    if kind == 'object':
        if type(value) is not dict:
            return f'„{here}“ muss ein Objekt sein.'
        for key in schema['required']:
            if key not in value:
                return f'Es fehlt die Angabe „{(path + "." if path else "") + key}“.'
        for key in value:
            if key not in schema['properties']:
                return f'Die Angabe „{(path + "." if path else "") + str(key)[:40]}“ gibt es bei diesem Befehl nicht.'
        for key, inner in value.items():
            if not _fits(schema['properties'][key], inner, 1):
                return misfit(schema['properties'][key], inner, (path + '.' if path else '') + key)
        return 'Die Eingabe ist zu groß.'
    if kind == 'array':
        if type(value) is not list:
            return f'„{here}“ muss eine Liste sein.'
        if len(value) > schema['maxItems']:
            return f'„{here}“ hat zu viele Einträge (höchstens {schema["maxItems"]}).'
        if len(value) < schema['minItems']:
            return f'„{here}“ hat zu wenige Einträge (mindestens {schema["minItems"]}).'
        for index, inner in enumerate(value):
            if not _fits(schema['items'], inner, 1):
                return misfit(schema['items'], inner, f'{here}[{index + 1}]')
        return 'Die Eingabe ist zu groß.'
    if kind == 'string':
        if type(value) is not str:
            return f'„{here}“ muss ein Text sein.'
        if len(value) > schema['maxLength']:
            return f'„{here}“ ist zu lang (höchstens {schema["maxLength"]} Zeichen).'
        if len(value) < schema['minLength']:
            return f'„{here}“ ist zu kurz.'
        erlaubt = schema.get('enum', [])
        return f'„{here}“ hat einen Wert, der hier nicht erlaubt ist' + (
            f' (erlaubt: {", ".join(erlaubt)}).' if 0 < len(erlaubt) <= 20 else '.'
        )
    if kind == 'boolean':
        return f'„{here}“ muss wahr oder falsch sein.'
    return f'„{here}“ hat keine passende Zahl.'
