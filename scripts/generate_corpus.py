"""Generate synthetic (fictional) policy documents for load and latency testing.

    python scripts/generate_corpus.py out_dir --docs 15 --sections 30
"""
from __future__ import annotations

import argparse
import random
from pathlib import Path

TOPICS = ["Procurement", "Travel", "Expenses", "Facilities", "Training", "Vendor Management", "Change Management",
          "Access Control", "Asset Management", "Business Continuity", "Records Management", "Health and Safety",
          "Code of Conduct", "Software Licensing", "Physical Security", "Network Security", "Privacy",
          "Quality Assurance", "Risk Management", "Customer Communication"]
SUBJECTS = ["Team leads", "All staff", "Contractors", "The service desk", "Department heads", "Project owners",
            "Approvers", "System owners", "The finance team", "Facilities staff"]
VERBS = ["must review", "must approve", "should document", "must record", "should escalate", "must archive",
         "must verify", "should schedule", "must report", "should update"]
OBJECTS = ["purchase requests", "supplier contracts", "change tickets", "access reviews", "training records",
           "asset registers", "risk assessments", "incident logs", "quality checks", "budget forecasts",
           "license renewals", "site inspections", "continuity plans", "vendor invoices"]
WHEN = ["within five business days", "every quarter", "before the end of each month", "once a year",
        "within 48 hours", "before work starts", "after every audit", "at least twice a year"]


def make_doc(rng: random.Random, title: str, sections: int, sentences: int = 8) -> str:
    out = [f"# {title} Policy", "", f"Version {rng.randint(1, 4)}.{rng.randint(0, 9)} · Fictional sample", ""]
    for s in range(1, sections + 1):
        out += [f"## {s}. {rng.choice(OBJECTS).title()}", ""]
        para = []
        for _ in range(sentences):
            para.append(f"{rng.choice(SUBJECTS)} {rng.choice(VERBS)} {rng.choice(OBJECTS)} {rng.choice(WHEN)}.")
        out += [" ".join(para), ""]
        if s % 7 == 0:
            out += ["| Item | Owner | Deadline |", "|---|---|---|"]
            out += [f"| {rng.choice(OBJECTS)} | {rng.choice(SUBJECTS)} | {rng.choice(WHEN)} |" for _ in range(5)]
            out.append("")
    return "\n".join(out)


def generate(out_dir: Path, docs: int, sections: int, seed: int = 7) -> list[Path]:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(docs):
        title = TOPICS[i % len(TOPICS)] + (f" {i // len(TOPICS) + 1}" if i >= len(TOPICS) else "")
        p = out_dir / f"{title.lower().replace(' ', '-')}-policy.md"
        p.write_text(make_doc(rng, title, sections), encoding="utf-8")
        paths.append(p)
    return paths


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--docs", type=int, default=15)
    ap.add_argument("--sections", type=int, default=30)
    a = ap.parse_args()
    for p in generate(a.out_dir, a.docs, a.sections):
        print(p)


if __name__ == "__main__":
    main()
