"""Decode release JSON without silently accepting ambiguous object keys."""

import json

from release_validation import ReleaseError


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ReleaseError("Release JSON contains duplicate keys.")
    return result


def decode_json(data):
    return json.loads(data, object_pairs_hook=_unique_object)
