"""Build one compact subject history per committee for the static explorer."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict


def subject_id(key):
    """Stable across changes in committee rank. Never use a name as a path."""
    if re.fullmatch(r"fec:C[0-9]{8}", key):
        return key[4:]
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def words(subject):
    text = unicodedata.normalize("NFKC", subject).casefold()
    # Keep contractions together and don't turn an emoji-only line into
    # a match for every other subject without words.
    text = re.sub(r"(?<=\w)['’‘](?=\w)", "", text)
    return tuple(re.findall(r"[^\W_]+", text)) or (subject,)


def near_matches(ordered):
    """Map each phrase to its highest-ranked direct match and describe the edit.

    Index only family heads, so A ~ B ~ C cannot chain into A ~ C. Two
    equal-length phrases must match after dropping the SAME position.
    """
    heads = {}
    longer = {}
    substitutions = {}
    for rank, phrase in enumerate(ordered):
        # Avoid broad matches on short slogans and quadratic work on outliers.
        if not 4 <= len(phrase) <= 80:
            yield phrase, None
            continue
        candidates = []
        if phrase in longer:
            parent, pos = longer[phrase]
            candidates.append((parent, "− " + ordered[parent][pos]))
        cuts = [phrase[:i] + phrase[i + 1:] for i in range(len(phrase))]
        for i, cut in enumerate(cuts):
            if cut in heads:
                candidates.append((heads[cut], "+ " + phrase[i]))
            if (i, cut) in substitutions:
                parent = substitutions[i, cut]
                candidates.append((parent, ordered[parent][i] + " → " + phrase[i]))
        if candidates:
            parent, change = min(candidates)
            yield ordered[parent], change
        else:
            heads[phrase] = rank
            for i, cut in enumerate(cuts):
                longer.setdefault(cut, (rank, i))
                substitutions.setdefault((i, cut), rank)
            yield phrase, None


def build_history(records):
    """Store each original string and its dated Datasette IDs just once.

    normalized and near point to the representative row for each level.
    Prefer frequency, then earliest appearance, then lexical order.
    """
    exact = defaultdict(list)
    for subject, day, uid in records:
        exact[subject].append((day, uid))
    groups = defaultdict(list)
    for subject, uses in exact.items():
        uses.sort()
        groups[words(subject)].append(subject)
    for variants in groups.values():
        variants.sort(key=lambda s: (-len(exact[s]), exact[s][0][0], s))

    def priority(phrase):
        variants = groups[phrase]
        return (-sum(len(exact[s]) for s in variants),
                min(exact[s][0][0] for s in variants), phrase)

    ordered = sorted(groups, key=priority)
    index = {}
    rows = []
    for phrase, (head, change) in zip(ordered, near_matches(ordered)):
        index[phrase] = len(rows)
        for subject in groups[phrase]:
            row = dict(subject=subject, normalized=index[phrase], near=index[head],
                       uses=exact[subject])
            if change:
                row["change"] = change
            rows.append(row)
    return rows


def write_histories(directory, histories):
    directory.mkdir(parents=True, exist_ok=True)
    for key, records in histories.items():
        path = directory / f"{subject_id(key)}.json"
        path.write_text(json.dumps(build_history(records), ensure_ascii=False,
                                   separators=(",", ":")), encoding="utf-8")
