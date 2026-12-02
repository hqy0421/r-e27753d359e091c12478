#!/usr/bin/env python3
"""Seed the worked ClaimTether scenario and print the correction impact list.

The script builds a temporary SQLite workspace with the two example reviews
from the README (adult claim signed as *refuted* on stonewalk/journal/adult
0.8°C; school claim signed *supported* on stonewalk/journal/school 3.1°C),
then runs the correction impact analysis against
``fixtures/correction/studies_corrected.json`` + ``corrections.json``.

Usage:
    python scripts/demo_correction.py [--db PATH] [--out PATH]
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claimtether.correction import build_impact_report, load_corrections  # noqa: E402
from claimtether.corpus import Corpus  # noqa: E402
from claimtether.discovery import LocalAdapter  # noqa: E402
from claimtether.review import Workspace  # noqa: E402

SOURCE = "成人步道的遮阴使午间路表至少降温 2°C。学校步道的遮阴使午间路表至少降温 2°C。"
ADULT_SCOPE = {"population": "adult", "intervention": "canopy", "comparator": "open",
               "outcome": "surface-cooling", "method": "paired-field", "unit": "c", "threshold": "2"}
SCHOOL_SCOPE = {**ADULT_SCOPE, "population": "school"}

LABELS = {
    "unchanged": "原文一致",
    "moved": "仅位置变动（仍可作依据）",
    "basis_changed": "效应值改写·依据改变（须重新核对）",
    "manual_location": "待人工定位（须重新核对）",
}


def seed_demo(db_path: Path):
    if db_path.exists():
        db_path.unlink()
    ws = Workspace(db_path, Corpus.load(ROOT / "fixtures" / "studies.json"), LocalAdapter())
    doc = ws.create(SOURCE)
    mid = doc["id"]

    doc = ws.configure(mid, "c1", doc["revision"], ADULT_SCOPE)
    doc = ws.check(mid, "c1", doc["revision"], {})
    adult_run = doc["claims"][0]["run"]
    adult_saved = ws.decide(mid, "c1", doc["revision"], {
        "run_id": adult_run["id"], "verdict": "refuted",
        "reason": "刊行版成人效应 0.8°C 低于 2°C 阈值，存在同范围反证",
        "citations": ["stonewalk/journal/adult"],
    })
    doc = adult_saved["manuscript"]

    doc = ws.configure(mid, "c2", doc["revision"], SCHOOL_SCOPE)
    doc = ws.check(mid, "c2", doc["revision"], {})
    school_run = doc["claims"][1]["run"]
    school_saved = ws.decide(mid, "c2", doc["revision"], {
        "run_id": school_run["id"], "verdict": "supported",
        "reason": "学校亚组 3.1°C 达到 2°C 阈值",
        "citations": ["stonewalk/journal/school"],
    })
    return ws, adult_saved["review_id"], school_saved["review_id"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the ClaimTether correction demo.")
    parser.add_argument("--db", type=Path, default=Path("/tmp/claimtether-demo.sqlite3"))
    parser.add_argument("--out", type=Path, default=Path("/tmp/claimtether-impact-report.json"))
    args = parser.parse_args(argv)

    ws, adult_rid, school_rid = seed_demo(args.db)
    corrected = Corpus.load(ROOT / "fixtures" / "correction" / "studies_corrected.json")
    notices = load_corrections(ROOT / "fixtures" / "correction" / "corrections.json")
    report = build_impact_report(ws.list_reviews(),
                                 contexts=[(notice, corrected) for notice in notices])
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("== 论文更正影响清单（示例场景：stonewalk 刊行版成人行 0.8°C → 2.1°C）==")
    for item in report["items"]:
        oc = item["original_citation"]
        print(f"\n● 审阅 {item['review_id']}（裁决：{item['verdict']}，导出：{item['review_export_url']}）")
        print(f"  声明 {item['claim']['key']}：{item['claim']['text']}")
        print(f"  更正行：{item['correction']['study']}/{item['correction']['edition']}/"
              f"{item['correction']['row']}，改写效应值 {item['correction']['old_effect']} → "
              f"{item['correction']['new_effect']} {item['correction'].get('unit') or ''}")
        print(f"  指向原审阅引文：{oc['key']} [{oc['start']}, {oc['end']}) {oc['quote']}")
        print(f"  判定：{item['disposition']} — {LABELS[item['disposition']]}")
        if item.get("effect_change"):
            print(f"  效应变化：{item['effect_change']['old_effect']} → "
                  f"{item['effect_change']['new_effect']}；"
                  f"阈值核验关系 {item['original_relation']} → {item['new_relation']}")
        if item.get("reanchored") and item["disposition"] == "moved":
            r = item["reanchored"]
            print(f"  新位置：{r['key']} [{r['start']}, {r['end']}) {r['quote']}（文字含义未变）")
    summary = report["summary"]
    print("\n== 结论 ==")
    print(f"需重新核对的已审声明：{[c['claim_key'] for c in summary['claims_to_recheck']]}")
    for review in summary["affected_reviews"]:
        print(f"  - 审阅 {review['review_id']}："
              + "、".join(f"{c['key']}={c['disposition']}" for c in review["blocking_citations"]))
    print(f"完整 JSON 报告：{args.out}")
    print(f"演示数据库：{args.db}（可用 `python -m claimtether --db {args.db} --corpus "
          f"fixtures/correction/studies_corrected.json --corrections fixtures/correction/corrections.json` 打开工作台）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
