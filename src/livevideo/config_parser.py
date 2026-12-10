"""Read TVBox JSON/JSONC as data, without evaluating upstream code."""
from __future__ import annotations

import json
import math


def parse_config_text(text: str) -> dict:
    text = text.lstrip('\ufeff')
    out = []
    quoted = escaped = False
    i = 0
    while i < len(text):
        char = text[i]
        if quoted:
            out.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
            out.append(char)
        elif text[i:i + 2] == '//':
            end = text.find('\n', i + 2)
            i = len(text) if end < 0 else end
            out.append(' ')
            continue
        elif text[i:i + 2] == '/*':
            end = text.find('*/', i + 2)
            if end < 0:
                raise ValueError('unterminated_config_comment')
            out.append(' ')
            i = end + 2
            continue
        else:
            if char == ',':
                end = i + 1
                while end < len(text) and (text[end].isspace() or text[end:end + 2] in {'//', '/*'}):
                    if text[end:end + 2] == '//':
                        after = text.find('\n', end + 2)
                        end = len(text) if after < 0 else after
                    elif text[end:end + 2] == '/*':
                        after = text.find('*/', end + 2)
                        if after < 0:
                            raise ValueError('unterminated_config_comment')
                        end = after + 2
                    else:
                        end += 1
                if end < len(text) and text[end] in ']}':
                    i += 1
                    continue
            out.append(char)
        i += 1
    def invalid_constant(value):
        raise ValueError('nonfinite_config_number: ' + value)
    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            invalid_constant(value)
        return number
    result = json.loads(''.join(out), parse_constant=invalid_constant, parse_float=finite_float)
    if not isinstance(result, dict):
        raise ValueError('config_top_level_must_be_object')
    return result
