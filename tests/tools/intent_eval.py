#!/usr/bin/env python3
"""Does embedding similarity add anything to the rules? Usage: tests/tools/intent_eval.py [embedding socket]

Prints accuracy on tests/fixtures/intent/paraphrases.json for rules alone and, when a llama.cpp embedding
socket is given, for rules followed by the embedding fallback across thresholds. A wrong answer on a
"none" question is a false positive: wi would have run a read the user did not ask for.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wi import intent, registry, semantic  # noqa: E402

cases = json.loads((Path(__file__).resolve().parents[1] / "fixtures/intent/paraphrases.json").read_text())
ops = registry.load()
pairs = [(text, None if name == "none" else name) for name, texts in cases.items() for text in texts]


def rules(text):
    found, _ = intent.match(intent.normalize(text), ops)
    return found.op.name if found else None


def score(answers):
    positives = [(t, e) for t, e in pairs if e]
    right = sum(answers[t] == e for t, e in positives)
    wrong = sum(answers[t] not in (None, e) for t, e in positives)
    false = sum(answers[t] is not None for t, e in pairs if not e)
    return f"{right}/{len(positives)} right, {wrong} wrong operation, {false}/{len(pairs) - len(positives)} false positives"


by_rules = {t: rules(t) for t, _ in pairs}
print("rules only            ", score(by_rules))
for text, expected in pairs:
    if by_rules[text] != expected:
        print(f"    rules miss: {text!r} -> {by_rules[text]} (want {expected})")
if len(sys.argv) > 1:
    path = sys.argv[1]
    examples = semantic.eligible(ops)
    vectors = {name: [semantic.embed(path, t) for t in texts] for name, texts in examples.items()}
    ranked = {t: semantic.rank(semantic.embed(path, intent.normalize(t)), vectors) for t, _ in pairs if not by_rules[t]}
    for threshold in (0.70, 0.75, 0.80, 0.85, 0.90):
        for margin in (0.0, 0.03, 0.06):
            answers = dict(by_rules)
            for text, order in ranked.items():
                if order[0][1] >= threshold and order[0][1] - order[1][1] >= margin:
                    answers[text] = order[0][0]
            print(f"rules + embedding {threshold:.2f}/{margin:.2f}", score(answers))
    for text, order in ranked.items():
        print(f"    {order[0][1]:.3f} {order[0][0]:<18} (next {order[1][1]:.3f})  {text}")
